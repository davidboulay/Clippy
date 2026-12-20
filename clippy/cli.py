"""Command-line entry point for Clippy.

  daemon            run the background service (watcher + tray + panel + IPC)
  toggle|show|hide  control the panel of a running daemon
  settings          open the settings window
  status            report whether the daemon is up and history size
  types             show what the clipboard is offering right now (diagnostic)
  clear [--all]     wipe history (``--all`` includes pinned items)
  _store            internal: invoked by ``wl-paste --watch`` on each change
  setup-shortcut    print how to bind a global shortcut
  install-autostart write an XDG autostart entry for the daemon
"""
from __future__ import annotations

import argparse
import sys
import time

_SEND_COMMANDS = {
    "toggle": "toggle",
    "show": "show",
    "hide": "hide",
    "quit": "quit",
    "settings": "open-settings",
}
# Commands that should transparently start the daemon if it isn't running, so a
# fresh install "just works" when launched from the app menu / a shortcut.
_AUTOSTART_COMMANDS = {"toggle", "show", "settings"}


def _ensure_daemon() -> bool:
    """Start the background daemon detached and wait for it to come up."""
    import subprocess
    import time

    from . import ipc

    try:
        subprocess.Popen(
            [sys.executable, "-m", "clippy", "daemon"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,  # survive this short-lived process
        )
    except OSError:
        return False
    for _ in range(60):  # up to ~6s for the IPC socket to appear
        if ipc.daemon_running():
            return True
        time.sleep(0.1)
    return False


def _cmd_send(command: str) -> int:
    from . import ipc

    if not ipc.daemon_running():
        if command in _AUTOSTART_COMMANDS:
            if not _ensure_daemon():
                print("clippy: could not start the daemon.", file=sys.stderr)
                return 1
        else:
            print("clippy: daemon is not running.", file=sys.stderr)
            return 1
    ipc.send(_SEND_COMMANDS[command])
    return 0


def _cmd_store() -> int:
    """Internal hook for wl-paste --watch."""
    import os
    try:
        sys.stdin.buffer.read()  # drain so wl-paste never blocks
    except (OSError, ValueError):
        pass
    from . import ipc

    # wl-paste says why it ran (CLIPBOARD_STATE, wl-clipboard >= 2.2; unset on
    # older versions, which behave as before). nil = the clipboard went empty
    # because its owner went away — the app you copied from closed; clear =
    # someone emptied it on purpose (not every compositor reports it: KWin sends
    # nil for both). Neither has anything to capture: the daemon decides whether
    # to put the last clip back (see keeper.py).
    state = os.environ.get("CLIPBOARD_STATE", "data")
    if state in ("nil", "clear"):
        ipc.send(f"_lost {state}")
        return 0

    from . import debuglog, exclusions, settings, sources, storage
    from .capture import capture_current, peek_text

    if state == "sensitive" and settings.get("skip_secret_copies"):
        # A password manager marked this clip as secret: not kept, not synced,
        # and (like any clip we didn't store) never put back.
        debuglog.log("store.secret_skipped")
        ipc.send("_forget sensitive")
        return 0

    # Which app the clip came from, and whether it is excluded (exclusions.py).
    app = rule = None
    text = None
    try:
        # The text only matters when something is excluded (it picks out a
        # put-back); reading it costs a second clipboard read on every copy.
        text = peek_text() if exclusions.load() else None
        found = sources.detect(text)
        app = found["id"] if found else None
    except Exception as exc:   # noqa: BLE001 - detection must never block a capture
        debuglog.log("store.source_failed", error=str(exc))
    if sources.is_self(app):
        app = None      # Clippy's own paste or a synced clip: keep the entry's marks
    rule = exclusions.rule_for(app)
    if rule:
        import hashlib
        existing = (storage.find_by_hash(hashlib.sha256(text.encode("utf-8")).hexdigest(),
                                         "text") if text else None)
        if existing is not None:
            # An excluded app put back a clip that is already in history: what
            # a dictation tool does after it pastes. Leave the entry as it is.
            debuglog.log("store.excluded_putback", app=app, id=existing)
            _send_current(existing)
            return 0
        if rule == "ignore":
            debuglog.log("store.excluded_ignored", app=app)
            ipc.send("_forget uncaptured")
            return 0

    entry_id = capture_current()
    from . import capture as _capture
    if entry_id and entry_id == _capture.last_twin:
        # The same picture as an image already in history, re-encoded (Handy
        # puts a saved image back this way after a dictation). That entry was
        # moved to the front; it keeps its app and isn't synced again.
        debuglog.log("store.pixel_twin", id=entry_id, app=app)
        _send_current(entry_id)
        ipc.send("refresh")
        return 0
    if entry_id and app:
        try:
            storage.set_source(entry_id, app, local_only=(rule == "local"))
        except OSError:
            pass
    if entry_id and rule == "local":
        debuglog.log("store.excluded_local", app=app, id=entry_id)
    if not entry_id:
        # The clipboard holds something we didn't store. If its owner goes away
        # the previous entry is not what was lost, so don't put that back.
        ipc.send("_forget uncaptured")
    else:
        # Every clipboard change has to reach the daemon so it can keep the X11
        # selection in step: mirror an image there (Xwayland never exports image
        # selections, so XWayland apps otherwise can't paste it) and hand the
        # selection back for anything else.
        #
        # _current is the one that matters for correctness — a dropped one
        # leaves the X11 owner serving a clip the user has already replaced —
        # and the daemon's IPC server is single-threaded, so a long-running
        # query (pairing waits up to two minutes) can make the first attempt
        # time out. Retry it once; the others are cosmetic and can be missed.
        if not _send_current(entry_id):
            debuglog.log("store.current_undelivered", id=entry_id)
        if state == "sensitive":
            # A password manager flagged this clip: never put it back once its
            # owner withdraws it. After _current (which marks the entry as the
            # live one), and safe there: wl-paste runs hooks one at a time, so
            # no nil can arrive in between.
            ipc.send("_forget sensitive")
        ipc.send("refresh")
        if rule == "local":
            return 0    # kept on this computer only: no sync, no iPhone ping
        ipc.send(f"_broadcast {entry_id}")   # broadcast exactly this item
        if state != "sensitive":
            # Tell a linked iPhone (ntfy ping, clippy/push.py). Never for a
            # password: the ping would make the phone fetch it.
            ipc.send(f"iphone-announce {entry_id}")
    return 0


def _send_current(entry_id: int) -> bool:
    import time
    from . import ipc
    for attempt in (1, 2):
        reply = ipc.send(f"_current {entry_id}")
        if reply is not None and not reply.startswith("err"):
            return True
        if attempt == 1:
            time.sleep(0.5)
    return False


def _cmd_pair(code: str, host: str = "") -> int:
    import json
    from . import ipc
    if not ipc.daemon_running():
        print("clippy: daemon is not running.", file=sys.stderr)
        return 1
    reply = ipc.send(f"pair {code} {host}".strip(), timeout=130)
    if reply is None:
        print("clippy: no response from daemon.", file=sys.stderr)
        return 1
    if reply.startswith("err"):
        print(f"clippy: {reply}", file=sys.stderr)
        return 1
    try:
        data = json.loads(reply)
    except ValueError:
        print(reply)
        return 0
    if "code" in data:
        print(f"Pairing code: {data['code']}")
        print("On the other device run:  clippy pair " + data["code"])
        print("(valid for 2 minutes)")
        # Showing a code means the other device is about to connect *to us*.
        # A firewall dropping that fails the pairing on the other side with
        # nothing printed here, so say it now, before the code is typed.
        from . import firewall
        note = firewall.hint()
        if note:
            print(f"\nPairing will fail until this is fixed: {note}")
        return 0
    if data.get("ok"):
        print(f"Paired with {data.get('name', 'device')}.")
        # Pairing is the moment this bites: from here on the other device
        # *connects to us* on every copy, and a closed port drops all of it
        # while everything on this side still looks paired and healthy.
        from . import firewall
        note = firewall.hint()
        if note:
            print(f"\nNote: {note}")
        return 0
    print(f"clippy: pairing failed — {data.get('error', 'unknown error')}", file=sys.stderr)
    return 1


def _cmd_peers() -> int:
    import json
    from . import ipc
    reply = ipc.send("peers")
    if reply is None or reply.startswith("err"):
        print(f"clippy: {reply or 'daemon not running'}", file=sys.stderr)
        return 1
    data = json.loads(reply)
    print(f"This device: {data['device']}  ({data['fingerprint']})")
    peers = data.get("peers", [])
    if not peers:
        print("No paired devices. Run 'clippy pair' to add one.")
    for p in peers:
        print(f"  {'●' if p['online'] else '○'} {p['name']}")
    return 0


def _ago(ts) -> str:
    if not ts:
        return "never"
    secs = max(0, int(time.time() - ts))
    if secs < 90:
        return f"{secs} s ago"
    if secs < 5400:
        return f"{secs // 60} min ago"
    if secs < 172800:
        return f"{secs // 3600} h ago"
    return f"{secs // 86400} days ago"


def _show_link(link: str) -> None:
    from . import iphone
    print("Scan this with the iPhone's Camera (or inside Clippy Link):\n")
    if not iphone.print_qr(iphone.link_url(link)):
        print("  (install 'qrencode' to see it as a QR code here)")
    print(f"\nLink text (what the QR code holds; it contains the key, keep it private):\n  {link}")


def _cmd_iphone_push(args) -> int:
    """clippy iphone push [status|set URL|on|off|test]: the ntfy ping."""
    import json
    from . import ipc
    if not ipc.daemon_running():
        print("clippy: daemon is not running.", file=sys.stderr)
        return 1
    what = args.push_action or "status"
    if what == "test":
        reply = ipc.send("iphone-push-test", timeout=15.0)
    elif what == "status":
        reply = ipc.send("iphone-push-status")
    else:
        req = {"enabled": what != "off"}
        if what == "builtin":
            req["mode"] = "builtin"
        if what == "set":
            req["mode"] = "server"
            req["url"] = args.url
            if args.token == "-":
                req["token"] = sys.stdin.readline().strip()
            elif args.token is not None:
                req["token"] = args.token
        reply = ipc.send("iphone-push-set " + json.dumps(req))
    if reply is None or reply.startswith("err"):
        print(f"clippy: {(reply or 'err no response from daemon')[4:]}", file=sys.stderr)
        return 1
    if what == "test":
        print(reply[3:])
        return 0
    data = json.loads(reply)
    state = "on" if data.get("enabled") else "off"
    if data.get("mode") == "builtin":
        print(f"iPhone push: {state}, built-in ntfy server")
        if data.get("enabled"):
            print(f"  in the ntfy app: server {data['server']}, topic {data['topic']}")
        else:
            print("  'clippy iphone push builtin' turns it on.")
    else:
        token = "with a token" if data.get("token_set") else "no token"
        print(f"iPhone push: {state}, {data['url']} ({token})")
    if data.get("last_error"):
        print(f"  last problem: {data['last_error']}")
    elif data.get("last_ok"):
        print(f"  last ping: {_ago(data['last_ok'])}")
    return 0


_BLUETOOTH_STATES = {
    "unavailable": "No Bluetooth on this computer.",
    "no_adapter": "No Bluetooth on this computer.",
    "off": "Bluetooth is off.",
    "unpaired": "No iPhone is paired. Pair one in Settings → iOS sync.",
    "paired": "{name} is paired; the link is off ('clippy iphone bluetooth on').",
    "searching": "On. Looking for {name}…",
    "connected": "On. Connected to {name}.",
}


def _cmd_iphone_bluetooth(action: str) -> int:
    """clippy iphone bluetooth [status|on|off]: the link Clippy keeps (Linux)."""
    import json
    from . import ipc
    if not ipc.daemon_running():
        print("clippy: daemon is not running.", file=sys.stderr)
        return 1
    reply = ipc.send("iphone-bluetooth-status" if action == "status"
                     else f"iphone-bluetooth-set {action}")
    if reply is None or reply.startswith("err"):
        print(f"clippy: {reply or 'no response from daemon'}", file=sys.stderr)
        return 1
    st = json.loads(reply)
    print(_BLUETOOTH_STATES[st["state"]].format(name=st["name"] or "the iPhone"))
    return 0


def _cmd_iphone(action: str, arg: str) -> int:
    import json
    from . import ipc
    if not ipc.daemon_running():
        print("clippy: daemon is not running.", file=sys.stderr)
        return 1
    cmd = {"add": "iphone-add", "list": "iphone-list", "link": "iphone-link",
           "remove": "iphone-remove"}[action]
    reply = ipc.send(f"{cmd} {arg}".strip())
    if reply is None or reply.startswith("err"):
        print(f"clippy: {reply or 'no response from daemon'}", file=sys.stderr)
        return 1
    data = json.loads(reply)
    if action == "add":
        print(f"Added {data['name']}.")
        _show_link(data["link"])
        from . import firewall
        block = firewall.iphone_block()
        if block:
            print(f"\nThe iPhone can't connect until this is fixed "
                  f"(or use Settings → iOS sync → Allow on my network): {block.note()}")
        return 0
    if action == "link":
        _show_link(data["link"])
        return 0
    if action == "remove":
        print(f"Removed {data['removed']}. Its shortcut can no longer connect.")
        return 0
    state = "listening" if data.get("running") else "not listening"
    print(f"iPhone bridge: {state} on {data['host']} ({data['ip']}), port {data['port']}")
    phones = data.get("phones", [])
    if not phones:
        print("No iPhones. Run 'clippy iphone add' to link one.")
    for p in phones:
        bulb = "●" if p.get("linked") else "○"
        line = f"  {bulb} {p['name']}  [{p['id']}]  "
        if p.get("last_contact"):
            line += f"last: {p.get('last_action') or 'contact'}, {_ago(p['last_contact'])}"
        else:
            line += "not linked yet: run the shortcut and scan the code"
        print(line)
        if p.get("last_problem") and (p.get("last_problem_at") or 0) >= (p.get("last_contact") or 0):
            print(f"      problem {_ago(p['last_problem_at'])}: {p['last_problem']}")
    return 0


def _cmd_types() -> int:
    """Dump what the clipboard is offering right now, on both channels.

    The question behind most clipboard bugs is "what did that app actually put
    there?", and answering it otherwise means a debugger or a guess. Read-only:
    it never sets or clears a selection."""
    import os
    import subprocess

    from . import capture, clipboard

    types = clipboard.list_types()
    if not types:
        print("Wayland selection: (empty)")
    else:
        print("Wayland selection offers:")
        for t in types:
            print(f"  {t}")
        print()
        img = clipboard.pick_image_type(types)
        txt = clipboard.pick_text_type(types)
        html = clipboard.pick_html_type(types)
        files = clipboard.read_file_paths(types)
        print(f"picked image: {img or '-'}")
        print(f"picked text:  {txt or '-'}")
        print(f"picked html:  {html or '-'}")
        print(f"file paths:   {', '.join(files) if files else '-'}")
        if img:
            preview = clipboard.read_bytes(img)
            sniffed = capture.sniff_image_mime(preview) if preview else None
            print(f"image bytes:  {len(preview)} (looks like {sniffed or 'unknown'})")
            if not files:
                verdict = ("text (a render of richer content)"
                           if capture._image_is_a_preview(types) else "image")
                print(f"would capture as: {verdict}")
        elif txt:
            body = clipboard.read_text(txt if "/" in txt else None)
            print(f"text ({len(body)} chars): {body[:200]!r}")

    # The X11 side is what XWayland apps (Electron, Claude Desktop) actually
    # read, and it can be dead while the Wayland side looks perfectly healthy.
    print()
    if not os.environ.get("DISPLAY"):
        print("X11: no DISPLAY")
        return 0
    owner = _x11_owner()
    print(f"X11 CLIPBOARD owner: {owner or 'unknown'}")
    try:
        out = subprocess.run(
            ["xclip", "-selection", "clipboard", "-o", "-t", "TARGETS"],
            capture_output=True, text=True, timeout=3,
        )
        targets = out.stdout.strip()
        print("X11 selection targets:" if targets else "X11 selection: (none served)")
        for line in targets.splitlines():
            print(f"  {line.strip()}")
    except (subprocess.SubprocessError, OSError):
        print("X11: xclip unavailable")
    # Read this section carefully, because it lies by omission. cosmic-comp
    # exports a Wayland selection to X11 only while an X11 window holds
    # keyboard focus, and gates reads of a proxied selection the same way — so
    # an owner of 0x0 and "none served" is the *normal* state whenever the
    # focused app is a Wayland one, which includes the terminal this just ran
    # in. It means "not exported yet", not "broken". The way to see the real
    # X11 state is to read it from a focused X11 window.
    print("  (note: X11 export happens on focus into an X11 window — an empty\n"
          "   result here is expected while a Wayland app has focus)")
    return 0


def _x11_owner():
    """The X11 CLIPBOARD owner window id, via libX11 — ``xdotool`` can't query
    selection owners and ``xlsclients`` only sees clients that own a window."""
    import ctypes
    import ctypes.util
    try:
        lib = ctypes.CDLL(ctypes.util.find_library("X11"))
        lib.XOpenDisplay.restype = ctypes.c_void_p
        display = lib.XOpenDisplay(None)
        if not display:
            return None
        atom = lib.XInternAtom(ctypes.c_void_p(display), b"CLIPBOARD", 0)
        return hex(lib.XGetSelectionOwner(ctypes.c_void_p(display), atom))
    except Exception:
        return None


def _cmd_status() -> int:
    from . import ipc, storage

    running = ipc.daemon_running()
    entries = storage.list_entries()
    pinned = sum(1 for e in entries if e.pinned)
    print(f"daemon:  {'running' if running else 'stopped'}")
    print(f"history: {len(entries)} items ({pinned} pinned)")

    from . import setup
    desktop = setup.shortcut_backend()
    combo = setup.read_shortcut()
    # A binding the user wrote by hand works exactly as well as one we wrote;
    # reporting "not set" for it sent people to setup-shortcut to redo a job
    # already done, and on through the picker to a second bind on the same key.
    unmanaged = setup.read_unmanaged_shortcut() if not combo else None
    if combo or unmanaged:
        mods, key = combo or unmanaged
        shown = "+".join(mods + [key.upper() if len(key) == 1 else key])
        if unmanaged:
            shown += "  (set by hand; Clippy's settings won't change it)"
    elif desktop.can_bind():
        shown = "not set (run `clippy setup-shortcut`)"
    else:
        shown = "set it in your desktop (run `clippy setup-shortcut`)"
    print(f"desktop: {desktop.label}")
    print(f"shortcut: {shown}")

    from . import firewall
    note = firewall.hint()
    if note:
        print(f"\nsync:    {note}")
    return 0


def _cmd_clear(include_pinned: bool) -> int:
    from . import ipc, storage

    storage.clear(include_pinned=include_pinned)
    if ipc.daemon_running():
        ipc.send("refresh")
    print("clippy: history cleared" + (" (including pinned)" if include_pinned else ""))
    return 0


def _cmd_stats(action: str) -> int:
    import json

    from . import settings, telemetry
    if action == "on":
        telemetry.set_enabled(True)
    elif action == "off":
        telemetry.set_enabled(False)
    if action == "show":
        print(json.dumps(telemetry.build_payload(make_id=False), indent=2))
        return 0
    on = bool(settings.get("usage_stats"))
    print(f"Anonymous usage stats: {'on' if on else 'off'}")
    if telemetry.env_opt_out():
        print("  (off for this session: CLIPPY_NO_TELEMETRY or DO_NOT_TRACK is set)")
    elif not telemetry.configured():
        print("  (this build has no analytics property set, so nothing is sent)")
    print("  See exactly what is sent with:  clippy stats show")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="clippy", description="Clipboard history panel for Wayland and macOS."
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("daemon", help="run the background service")
    sub.add_parser("toggle", help="show/hide the panel")
    sub.add_parser("show", help="show the panel")
    sub.add_parser("hide", help="hide the panel")
    sub.add_parser("settings", help="open the settings window")
    sub.add_parser("quit", help="stop the running daemon")
    sub.add_parser("status", help="report daemon and history status")
    sub.add_parser("types", help="show what the clipboard is offering right now")
    sub.add_parser("_store")  # internal: wl-paste --watch hook
    sub.add_parser("_x11clip")  # internal: persistent X11 (XWayland) clipboard owner
    sub.add_parser("setup-shortcut", help="how to bind a global shortcut")
    sub.add_parser("install-autostart", help="autostart the daemon on login")
    sub.add_parser("install-icons", help="install the tray/app icon into the theme")
    sub.add_parser("install-desktop", help="add Clippy to the application list")

    pair_p = sub.add_parser("pair", help="pair this device with another for clipboard sync")
    pair_p.add_argument("code", nargs="?", default="",
                        help="the code shown on the other device (omit to show one here)")
    pair_p.add_argument("host", nargs="?", default="",
                        help="other device's IP address (use if mDNS discovery fails)")
    sub.add_parser("peers", help="list paired sync devices")

    ip_p = sub.add_parser("iphone", help="link an iPhone through a Shortcut (iPhone bridge)")
    ip_sub = ip_p.add_subparsers(dest="iphone_action")
    add_p = ip_sub.add_parser("add", help="link a new iPhone (shows the QR code)")
    add_p.add_argument("name", nargs="*", help="a name for it (default: iPhone)")
    ip_sub.add_parser("list", help="linked iPhones and their last contact")
    link_p = ip_sub.add_parser("link", help="show an iPhone's QR code again")
    link_p.add_argument("id")
    rm_p = ip_sub.add_parser("remove", help="unlink an iPhone (by id or name)")
    rm_p.add_argument("ref", nargs="+")
    push_p = ip_sub.add_parser(
        "push", help="tell the iPhone about each copy through ntfy "
                       "(status, builtin, set, on, off, test)")
    push_sub = push_p.add_subparsers(dest="push_action")
    push_sub.add_parser("status", help="show the ntfy topic and the last ping")
    push_sub.add_parser("builtin", help="this computer is the ntfy server (no other device)")
    set_p = push_sub.add_parser("set", help="use this ntfy topic, e.g. https://ntfy.sh/<topic>")
    set_p.add_argument("url")
    set_p.add_argument("--token", default=None,
                       help="ntfy access token; '-' reads it from standard input")
    push_sub.add_parser("on", help="turn the ping on")
    push_sub.add_parser("off", help="turn the ping off (keeps the topic)")
    push_sub.add_parser("test", help="send a test ping now")

    bt_p = ip_sub.add_parser(
        "bluetooth", help="keep a Bluetooth link to the paired iPhone "
                          "(status, on, off; Linux)")
    bt_p.add_argument("bluetooth_action", nargs="?", default="status",
                      choices=("status", "on", "off"))

    clear_p = sub.add_parser("clear", help="wipe clipboard history")
    clear_p.add_argument("--all", action="store_true", help="also remove pinned items")

    stats_p = sub.add_parser("stats", help="anonymous usage stats: status, show, on, off")
    stats_p.add_argument("action", nargs="?", default="status",
                         choices=["status", "show", "on", "off"])

    args = parser.parse_args(argv)

    if args.command == "daemon":
        from .daemon import run_daemon
        return run_daemon()
    if args.command in _SEND_COMMANDS:
        return _cmd_send(args.command)
    if args.command == "_store":
        return _cmd_store()
    if args.command == "_x11clip":
        from .x11clip import run
        return run()
    if args.command == "status":
        return _cmd_status()
    if args.command == "types":
        return _cmd_types()
    if args.command == "pair":
        return _cmd_pair(args.code, args.host)
    if args.command == "peers":
        return _cmd_peers()
    if args.command == "iphone":
        action = args.iphone_action or "list"
        if action == "push":
            return _cmd_iphone_push(args)
        if action == "bluetooth":
            return _cmd_iphone_bluetooth(args.bluetooth_action)
        arg = {"add": " ".join(getattr(args, "name", []) or []),
               "link": getattr(args, "id", ""),
               "remove": " ".join(getattr(args, "ref", []) or [])}.get(action, "")
        return _cmd_iphone(action, arg)
    if args.command == "clear":
        return _cmd_clear(args.all)
    if args.command == "stats":
        return _cmd_stats(args.action)
    if args.command == "setup-shortcut":
        from .setup import print_shortcut_instructions
        return print_shortcut_instructions()
    if args.command == "install-autostart":
        from .setup import install_autostart
        return install_autostart()
    if args.command == "install-icons":
        from .setup import install_icons
        ok = install_icons()
        print("clippy: icons installed" if ok else "clippy: could not install icons")
        return 0 if ok else 1
    if args.command == "install-desktop":
        from .setup import install_desktop_entry
        return install_desktop_entry()

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
