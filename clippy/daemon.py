"""The long-running Clippy daemon.

One process hosts: the clipboard watcher (wl-paste --watch), the IPC server,
the tray icon, the overlay panel, and the settings window. Launch with
``clippy daemon`` (typically from autostart). A second launch detects the
running one and exits.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from typing import Optional

from . import (clipboard, config, debuglog, ipc, keeper, notify, settings, setup,
               sound, theme, x11clip)
from .capture import capture_current

_RETENTION_INTERVAL_SECONDS = 1800  # re-check every 30 min
_UPDATE_TICK_SECONDS = 6 * 3600     # wake every 6h; act only if 24h elapsed
_UPDATE_MIN_INTERVAL = 24 * 3600    # at most one network check per day


def _install_icon() -> None:
    try:
        config.ensure_dirs()
        if not config.ICON_PATH.exists() and config.BUNDLED_ICON.exists():
            shutil.copyfile(config.BUNDLED_ICON, config.ICON_PATH)
    except OSError:
        pass
    # Populate the hicolor theme so the tray host resolves 'clippy' by name.
    try:
        setup.install_icons()
    except Exception:
        pass


def _start_watcher() -> Optional[subprocess.Popen]:
    env = os.environ.copy()
    root = str(config.PROJECT_ROOT)
    existing = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = root + (os.pathsep + existing if existing else "")
    # wl-paste reports the clip already on the clipboard as soon as it starts;
    # keep that first report silent (see capture.QUIET_ENV).
    import time
    from .capture import QUIET_ENV
    env[QUIET_ENV] = str(time.time() + 5)
    try:
        return subprocess.Popen(
            ["wl-paste", "--watch", sys.executable, "-m", "clippy", "_store"],
            env=env,
        )
    except OSError as exc:
        print(f"clippy: failed to start clipboard watcher: {exc}", file=sys.stderr)
        return None


# Left by the old daemon just before an update restarts it, so the new one can
# open the panel once: a visible sign that Clippy is back. Only a fresh marker
# counts, so a failed restart doesn't pop the panel open at some later login.
_UPDATED_MARKER = config.DATA_DIR / ".just_updated"
_UPDATED_MARKER_MAX_AGE = 120   # seconds


def _mark_updated() -> None:
    try:
        config.DATA_DIR.mkdir(parents=True, exist_ok=True)
        _UPDATED_MARKER.write_text("")
    except OSError:
        pass


def _take_updated_marker() -> bool:
    """True once after an in-app update restart; removes the marker."""
    import time
    try:
        age = time.time() - _UPDATED_MARKER.stat().st_mtime
    except OSError:
        return False
    try:
        _UPDATED_MARKER.unlink()
    except OSError:
        pass
    return 0 <= age < _UPDATED_MARKER_MAX_AGE


# A start within this long of the desktop session's own start is the login
# autostart: Clippy stays quiet then. Any later start (a launch by hand, a
# restart, an update) opens the panel once, as a sign that Clippy is running.
_LOGIN_WINDOW = 120   # seconds


def _session_age() -> Optional[float]:
    """Seconds since the graphical session started (systemd), or None."""
    import time
    try:
        out = subprocess.run(
            ["systemctl", "--user", "show", "graphical-session.target",
             "-p", "ActiveState", "-p", "ActiveEnterTimestampMonotonic"],
            capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    info = dict(line.split("=", 1) for line in out.splitlines() if "=" in line)
    try:
        started = int(info["ActiveEnterTimestampMonotonic"]) / 1e6
    except (KeyError, ValueError):
        return None
    if info.get("ActiveState") != "active" or started <= 0:
        return None
    return time.clock_gettime(time.CLOCK_MONOTONIC) - started


def _started_at_login(age: Optional[float], first_in_session: bool) -> bool:
    """Is this start the login autostart? ``age`` is _session_age(); without
    it, the first start since the login (see _first_start_in_session) counts."""
    if age is not None:
        return age < _LOGIN_WINDOW
    return first_in_session


def _first_start_in_session() -> bool:
    """True once per login: a marker in the runtime directory, which the
    system empties at logout. Used where the session's age can't be read."""
    base = os.environ.get("XDG_RUNTIME_DIR")
    if not base:
        return False
    marker = os.path.join(base, "clippy-started")
    if os.path.exists(marker):
        return False
    try:
        open(marker, "w").close()
    except OSError:
        pass
    return True


_WATCHER_CHECK_SECONDS = 10
_WATCHER_MIN_RESPAWN = 5     # don't relaunch faster than this after a death


class _WatcherKeeper:
    """Keeps ``wl-paste --watch`` alive for the life of the daemon.

    Capture on Linux happens entirely inside that subprocess, so if it exits —
    a compositor restart, an OOM kill, wl-clipboard crashing on a malformed
    offer — Clippy stops recording the clipboard and says nothing. Everything
    still *looks* fine: the panel opens, history is there, the tray is up. The
    only symptom is that nothing new ever appears again until the daemon is
    restarted, which reads as "Clippy randomly stopped working".

    Relaunching is safe and self-healing: wl-paste fires its hook once at
    startup for whatever is already on the clipboard, so a respawn re-captures
    the current clip rather than starting blind."""

    def __init__(self) -> None:
        self.proc = _start_watcher()
        self._last_spawn = __import__("time").time()

    def check(self) -> bool:
        import time
        if self.proc is not None and self.proc.poll() is None:
            return True
        code = self.proc.returncode if self.proc is not None else None
        if self.proc is not None:
            debuglog.log("watcher.died", code=code)
            print(f"clippy: clipboard watcher exited ({code}); restarting.",
                  file=sys.stderr)
        # Back off rather than spin: without a compositor to talk to, wl-paste
        # exits immediately and a tight respawn loop would burn a core.
        if time.time() - self._last_spawn < _WATCHER_MIN_RESPAWN:
            return True
        self.proc = _start_watcher()
        self._last_spawn = time.time()
        debuglog.log("watcher.respawn", ok=self.proc is not None)
        return True

    def stop(self) -> None:
        if self.proc is None:
            return
        self.proc.terminate()
        try:
            self.proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.proc.kill()


class AppController:
    """Owns the GTK objects and routes IPC commands to them."""

    def __init__(self, engine=None):
        self.sync = engine  # SyncEngine or None; used by the settings Sync UI
        self.bridge = None  # iphone.Bridge or None; used by the settings iPhone UI
        self._progress = None
        from gi.repository import Gdk, Gtk

        self._gtk = Gtk
        self._css = Gtk.CssProvider()

        # Build the panel first: creating its window initializes GTK so a real
        # GdkScreen exists. Attaching the provider before that silently no-ops
        # (Gdk.Screen.get_default() is None pre-init), leaving us unstyled.
        from .panel import Panel
        self.panel = Panel(self)

        screen = self.panel.window.get_screen() or Gdk.Screen.get_default()
        Gtk.StyleContext.add_provider_for_screen(
            screen, self._css, Gtk.STYLE_PROVIDER_PRIORITY_USER
        )
        self.refresh_theme()
        self._theme_monitors = []
        self._theme_timer = 0
        self._watch_theme()

        from . import tray
        self.tray = tray.create(self)
        if self.tray is None:
            print("clippy: tray unavailable (no AppIndicator); use the shortcut "
                  "and the panel's ⚙ for settings.", file=sys.stderr)

        self._settings_window = None
        self._sync_autostart()

    # -- services the UI calls back into ----------------------------------
    def refresh_theme(self) -> None:
        dark = theme.resolve_dark()
        # Flip the default GTK theme (menus, combos, dialogs) to match.
        gsettings = self._gtk.Settings.get_default()
        if gsettings is not None:
            gsettings.set_property("gtk-application-prefer-dark-theme", dark)
        self._css.load_from_data(theme.build_css(dark).encode("utf-8"))

    def _watch_theme(self) -> None:
        """Re-style live when the desktop theme changes (`omarchy theme set`,
        COSMIC's light/dark toggle). Best-effort: without a monitor the theme
        is still correct at startup and after any settings change."""
        from gi.repository import Gio

        for path in theme.theme_paths():
            try:
                monitor = Gio.File.new_for_path(str(path)).monitor(
                    Gio.FileMonitorFlags.WATCH_MOVES, None
                )
            except Exception:
                continue
            monitor.connect("changed", self._on_theme_file_changed)
            self._theme_monitors.append(monitor)

    def _on_theme_file_changed(self, *_args) -> None:
        # A theme switch rewrites several files at once; coalesce the burst into
        # one restyle rather than rebuilding the CSS for each event.
        from gi.repository import GLib

        if self._theme_timer:
            GLib.source_remove(self._theme_timer)
        self._theme_timer = GLib.timeout_add(250, self._theme_settled)

    def _theme_settled(self) -> bool:
        from gi.repository import GLib

        self._theme_timer = 0
        self.refresh_theme()
        if self.panel._visible:
            self.panel.reload()
        return GLib.SOURCE_REMOVE

    def open_panel(self) -> None:
        self.panel.show()

    def open_settings(self) -> None:
        if self._settings_window is None:
            from .settings_window import SettingsWindow
            self._settings_window = SettingsWindow(self)
        self._settings_window.show()

    def settings_changed(self) -> None:
        debuglog.refresh()   # a toggled debug_log takes effect without a restart
        self.refresh_theme()
        self._sync_autostart()
        if self.panel._visible:
            self.panel.reload()

    def progress_update(self, name, sent, total, done) -> bool:
        """Sender-side transfer progress (called via GLib.idle_add)."""
        if self._progress is None:
            from .progress import ProgressManager
            self._progress = ProgressManager()
        self._progress.update(name, sent, total, done)
        return False

    def quit(self) -> None:
        self._gtk.main_quit()

    def restart_for_update(self) -> None:
        """After a new package is installed, relaunch the daemon so the new
        code takes over, then quit this (old) process. The replacement waits
        for this process to exit, so the IPC socket is free when it binds."""
        from gi.repository import GLib

        _mark_updated()
        exe = shutil.which("clippy") or "/usr/bin/clippy"
        # Start once this process is really gone: a fixed delay was too short
        # when shutting down took longer, and the replacement then found the
        # old daemon still running and gave up. Wait up to 30 s, then start
        # anyway.
        relaunch = ["sh", "-c",
                    f"i=0; while kill -0 {os.getpid()} 2>/dev/null && [ $i -lt 150 ]; "
                    f"do sleep 0.2; i=$((i+1)); done; exec '{exe}' daemon"]
        # Under a systemd user unit (the XDG autostart service, or a launcher's
        # app-*.service), a child stays in that unit's cgroup, and systemd
        # kills it the moment this process exits and the unit stops: the new
        # daemon started and died in the same second. A unit of its own,
        # through systemd-run, outlives this one.
        if os.environ.get("INVOCATION_ID") and shutil.which("systemd-run"):
            relaunch = ["systemd-run", "--user", "--quiet", "--collect",
                        "--description=Clippy", "--"] + relaunch
        try:
            subprocess.Popen(
                relaunch,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        except OSError:
            pass
        GLib.timeout_add(400, lambda: (self.quit(), False)[1])

    # -- helpers ----------------------------------------------------------
    def _sync_autostart(self) -> None:
        want = bool(settings.get("open_at_login"))
        if want and not setup.autostart_installed():
            setup.install_autostart()
        elif not want and setup.autostart_installed():
            setup.remove_autostart()

    # -- IPC --------------------------------------------------------------
    def handle_command(self, command: str) -> bool:
        if command in ("toggle", "show", "hide", "refresh"):
            self.panel.handle_command(command)
        elif command == "open-settings":
            self.open_settings()
        elif command == "reload-settings":
            self.settings_changed()
        elif command == "quit":
            self.quit()
        return False


def _make_engine():
    """Create + start the sync engine if available and enabled, else None."""
    from . import sync
    if not sync.sync_available() or not settings.get("sync_enabled"):
        return None
    try:
        engine = sync.SyncEngine()
        engine.start()
        print("clippy: clipboard sync enabled.")
        # A firewall dropping inbound connections leaves sync looking healthy
        # from here — our copies land, the peer pings green — while every clip
        # the peer copies is dropped at the door. Record it where the next
        # diagnosis will look, and on the console for whoever is watching.
        from . import firewall
        note = firewall.hint()
        if note:
            sync._log("firewall: " + note.replace("\n", " ").replace("    ", ""))
            print(f"clippy: {note}", file=sys.stderr)
        return engine
    except Exception as exc:
        print(f"clippy: sync disabled ({exc})", file=sys.stderr)
        return None


_MIRROR_MAX = 6        # publishes allowed per window before we stop mirroring
_MIRROR_WINDOW = 15    # seconds
_MIRROR_TIMES: list = []


def _mirror_allowed() -> bool:
    """Rate-cap the capture->publish path as a backstop.

    Publishing changes the selection, which fires ``wl-paste --watch`` again. The
    echo is normally recognised by content hash, but a clip whose bytes did not
    survive the round trip byte-for-byte would hash differently every pass and
    republish forever. A cap turns that into a few wasted publishes instead of a
    runaway; tripping it leaves the clip alone."""
    import time
    now = time.time()
    recent = [t for t in _MIRROR_TIMES if now - t < _MIRROR_WINDOW]
    _MIRROR_TIMES[:] = recent
    if len(recent) >= _MIRROR_MAX:
        return False
    _MIRROR_TIMES.append(now)
    return True


_RESTORE_MAX_AGE = 120   # seconds; only re-place a clip we plausibly just destroyed


def _restore_lost_clip() -> None:
    """Put the last clip back when we find the clipboard empty at startup.

    Mirroring makes us the selection owner, which means *we* are what the clipboard
    depends on: quitting takes the helper with it and the clip disappears — nothing
    else was serving it. The in-app updater restarts the daemon, so an update would
    silently empty your clipboard.

    Only for a clip recent enough that we plausibly destroyed it ourselves. A clip
    from hours ago means the session started empty for ordinary reasons, and
    resurrecting it would be us inventing a clipboard the user never set."""
    import time

    from . import storage
    try:
        # list_entries orders pinned-first, so pick the genuinely newest by time.
        entries = storage.list_entries(limit=25)
    except OSError:
        return
    if not entries:
        return
    entry = max(entries, key=lambda e: e.created_at or 0)
    if time.time() - (entry.created_at or 0) > _RESTORE_MAX_AGE:
        return
    # A real republish, through the panel-recover path. _current_clipboard only
    # keeps the X11 side in step — with default settings it publishes nothing —
    # so on its own it never actually put the clip back.
    keeper.restore(entry)


def _current_clipboard(entry_id: str) -> None:
    """Keep the X11 selection in step with the clip that is current right now.

    Xwayland exports *text* selections to X11 but not image ones: after any app
    copies an image on Wayland, the X11 side is left holding whatever text clip it
    had, so XWayland apps (Claude Desktop and friends) can never paste it. Measured
    on cosmic-comp — text crosses with a full target set, images never appear.

    So for an image we mirror it onto the persistent X11 owner, and for anything
    else we hand the selection back (text already crosses on its own, and holding
    it would shadow the live clip). Keyed on the entry's content hash: for images
    that is the same sha256 the owner recorded when publishing, so our own publish
    echoing back as a capture is recognised as ours rather than mirrored again.

    Runs on the IPC server thread (x11clip is lock-guarded); best-effort."""
    from pathlib import Path

    from . import storage
    entry = None
    try:
        entry = storage.get(int(entry_id))
    except (TypeError, ValueError, OSError):
        pass
    digest = entry.hash if entry is not None else None

    # MIRRORING ON CAPTURE IS OFF BY DEFAULT — see `x11_image_takeover`.
    #
    # Shipped in 1.4.21, reverted in 1.4.22: taking the X11 selection got bounced
    # back — cosmic-comp copies our X11 offer into the Wayland selection, then
    # Xwayland re-takes X11 ~35s later to proxy that Wayland offer, and Xwayland
    # cannot serve image data, so both channels ended up advertising an offer
    # nothing backs. Measured then: our helper holds it with is_local=True for
    # ~35s, then is_local=False and every flavor reads 0 bytes on both channels.
    #
    # What that reasoning missed, measured since with the GTK consumer probe: the
    # *panel recover* path publishes through this same helper and does NOT decay —
    # 22211 bytes fetched in 0.0s at t+8s, t+46s and t+85s, decoding fine. So
    # owning X11 is not what breaks; the difference is that a recover displaces
    # the previous owner, while a capture-time grab races an app that still holds
    # the Wayland selection. Two authorities for one selection is the failure
    # class, which is the same conclusion the CosmicShot side reached.
    #
    # That contention theory was then TESTED, on a real CosmicShot copy with the
    # switch on, and it is WRONG: still empty images in Claude Desktop. Displacing
    # the previous owner is not what makes a recover work. Three mechanisms have
    # now been tried — the 1.4.21 fire-and-forget xclip mirror, a bounded
    # re-assert in the helper, and this persistent-owner publish — and all three
    # fail at capture time while all three work on recover.
    #
    # So the switch stays, default off, as the record of the attempt rather than
    # an invitation: turning it on reproduces the failure, it does not fix it. A
    # fourth attempt needs a genuinely new model of why Xwayland treats a
    # selection it has already seen change differently from one it has not —
    # not another way to take the same selection at the same moment.
    #
    # The working answer is the panel recover: click the tile, then paste.
    _MIRROR_ON_CAPTURE = bool(settings.get("x11_image_takeover"))

    if entry is not None and x11clip.is_published(digest):
        return                      # already the live X11 selection — our own echo
    if _MIRROR_ON_CAPTURE and entry is not None and _mirror_allowed():
        try:
            if entry.is_image and entry.image_path:
                # copy_image publishes X11-only when the owner accepts, so this
                # never re-sets the Wayland selection (which would echo forever).
                clipboard.copy_image(Path(entry.image_path).read_bytes(),
                                     entry.mime or "image/png")
                return
            if entry.text:
                # Text does cross to X11 on its own — but only if Xwayland owns
                # the selection at the moment it changes. Once we've taken it for
                # an image, releasing later is too late: Xwayland won't re-export
                # a change it already missed, leaving X11 with no owner at all. So
                # once we're in the loop we stay in it, and mirror every flavor.
                if x11clip.publish(entry.text.encode("utf-8")):
                    x11clip.note_published(digest)
                    return
        except OSError:
            pass
    try:
        x11clip.release_unless_ours(digest)
    except OSError:
        pass


def _make_bridge(engine):
    """The iPhone bridge. Created always (so `clippy iphone add` works), but
    it only listens once an iPhone has been added."""
    try:
        from . import iphone
        bridge = iphone.Bridge(
            on_stored=(engine.broadcast_id if engine is not None else None),
            machine_name=(engine.device_name if engine is not None else None))
    except Exception as exc:
        print(f"clippy: iPhone bridge unavailable ({exc})", file=sys.stderr)
        return None
    try:
        from . import push
        bridge.push = push.Pusher(bridge)
    except Exception as exc:
        print(f"clippy: iPhone push unavailable ({exc})", file=sys.stderr)
    # Decided at every start, not only when Settings opens: a new install
    # (no iPhone linked yet) must never get the "shortcuts changed" notice,
    # however the first iPhone is linked later.
    try:
        from . import settings as _settings
        _show, _store = iphone.shortcuts_notice(
            _settings.get("shortcuts_rev_seen"), bridge.has_phones())
        if _store is not None:
            _settings.set_value("shortcuts_rev_seen", _store)
    except Exception:
        pass
    bridge.bluetooth = None
    if sys.platform.startswith("linux"):
        # Keeps a Bluetooth link to the paired iPhone while its setting is on
        # (clippy/btlink.py). Linux only, by decision: the Mac app stays simple.
        try:
            from . import btlink
            bridge.bluetooth = btlink.Holder()
            bridge.bluetooth.start()
        except Exception as exc:
            print(f"clippy: iPhone Bluetooth link unavailable ({exc})", file=sys.stderr)
    try:
        bridge.ensure_running()
    except OSError as exc:
        # Port taken: keep the bridge object so `clippy iphone list` can say so.
        print(f"clippy: iPhone bridge cannot listen on port {bridge.port} ({exc})",
              file=sys.stderr)
    return bridge


def _iphone_query(bridge, cmd, arg):
    """IPC commands for the iPhone bridge; None if ``cmd`` isn't one."""
    import json
    if not cmd.startswith("iphone-"):
        return None
    if bridge is None:
        return "err the iPhone bridge is unavailable (see the daemon's output)"
    if cmd == "iphone-add":
        rec = bridge.add_phone(arg.strip())
        try:
            bridge.start()
        except OSError as exc:
            bridge.remove_phone(rec["id"])
            return f"err cannot listen on port {bridge.port}: {exc}"
        return json.dumps(rec)
    if cmd == "iphone-list":
        return json.dumps(bridge.status())
    if cmd.startswith("iphone-bluetooth"):
        holder = getattr(bridge, "bluetooth", None)
        if holder is None:
            return "err the Bluetooth link is not available on this computer"
        if cmd == "iphone-bluetooth-set":
            st = holder.status()
            holder.configure(enabled=arg.strip() == "on", address=st["address"],
                             name=st["name"])
        return json.dumps(holder.status())
    if cmd.startswith("iphone-push") or cmd == "iphone-announce":
        return _push_query(bridge.push, cmd, arg)
    if cmd == "iphone-link":
        try:
            return json.dumps({"link": bridge.link_text(arg.strip())})
        except KeyError:
            return "err no such iPhone"
    if cmd == "iphone-remove":
        name = bridge.remove_phone(arg.strip())
        if name is None:
            return "err no such iPhone"
        if not bridge.has_phones():
            bridge.stop()
        return json.dumps({"removed": name})
    return "err"


def _push_query(pusher, cmd, arg):
    """IPC commands for the computer → iPhone ping (clippy/push.py)."""
    import json
    if pusher is None:
        return "err iPhone push is unavailable (see the daemon's output)"
    if cmd == "iphone-announce":
        return "ok" if pusher.announce(arg.strip()) else "ok skipped"
    if cmd == "iphone-push-status":
        return json.dumps(pusher.status())
    if cmd == "iphone-push-set":
        try:
            req = json.loads(arg or "{}")
            cur = pusher.settings()
            pusher.configure(req.get("url", cur["url"]),
                             req["token"] if "token" in req else cur["token"],
                             bool(req.get("enabled", True)), req.get("mode"))
        except (ValueError, TypeError) as exc:
            return f"err {exc}"
        return json.dumps(pusher.status())
    if cmd == "iphone-push-test":
        ok, msg = pusher.send(test=True)
        return ("ok " if ok else "err ") + msg
    return "err unknown command"


def _sync_query(engine, bridge=None, focus=None):
    """IPC query handler for sync commands (runs on the IPC server thread)."""
    import json

    def query(cmd, arg):
        if cmd == "_focus":
            # The app of the focused window, for the capture hook (sources.py).
            return focus.query() if focus is not None else "none"
        reply = _iphone_query(bridge, cmd, arg)
        if reply is not None:
            return reply
        # _current is handled before the sync check: it has nothing to do with
        # sync and must work when sync is disabled.
        if cmd == "_current":
            keeper.note_current(arg.strip())
            _current_clipboard(arg.strip())
            return "ok"
        if cmd == "_forget":
            keeper.forget(arg.strip())
            return "ok"
        if cmd == "_lost":
            # Off the IPC thread: a republish can take seconds (wl-copy, the X11
            # owner's ack), and the watcher hook is waiting on this reply.
            threading.Thread(target=keeper.on_lost, args=(arg.strip(),),
                             daemon=True).start()
            return "ok"
        if engine is None:
            return "err sync is disabled"
        if cmd == "_broadcast":
            if arg.strip():
                engine.broadcast_id(arg.strip())
            else:
                engine.broadcast_latest()
            return "ok"
        if cmd in ("peers", "sync-status"):
            return json.dumps(engine.status())
        if cmd == "pair":
            if arg:
                parts = arg.split()
                code = parts[0]
                host = parts[1] if len(parts) > 1 else None
                return json.dumps(engine.join_pairing(code, host))
            return json.dumps({"code": engine.enter_pairing()})
        return "err"

    return query


def _run_headless(engine, bridge=None) -> int:
    """macOS path: no GTK. Poll the pasteboard, capture, broadcast; serve IPC."""
    import signal
    import threading
    from . import clipboard
    from .capture import capture_current

    server = ipc.Server(handler=lambda cmd: None, query=_sync_query(engine, bridge))
    server.start()

    def on_change():
        try:
            eid = capture_current()
            if eid and engine is not None:
                engine.broadcast_id(eid)
            if eid and bridge is not None and bridge.push is not None:
                bridge.push.announce(eid)
        except Exception:
            pass

    capture_current()           # snapshot whatever's already there
    clipboard.start_watch(on_change)
    print("clippy: daemon started (headless).")

    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(sig, lambda *_: stop.set())
        except ValueError:
            pass

    # Same mDNS refresh the GTK path runs on a GLib timer: keep our record alive
    # and republish it when this machine's address changes, so peers don't keep
    # sending to the address we happened to have at launch.
    def _readvertise_loop():
        while not stop.wait(180):
            for svc in (engine, bridge):
                if svc is not None:
                    try:
                        svc.readvertise()
                    except Exception:
                        pass
    threading.Thread(target=_readvertise_loop, daemon=True).start()

    try:
        stop.wait()
    finally:
        server.stop()
        if bridge is not None:
            bridge.stop()
        if engine is not None:
            engine.stop()
    return 0


def _recover_capture() -> None:
    try:
        from .desktops import get_desktop
        getattr(get_desktop(), "recover_capture", lambda: None)()
    except Exception:
        pass


def _quit_on_sigterm() -> None:
    """Leave the GTK main loop on SIGTERM, so the cleanup after it runs.

    A plain SIGTERM (kill, or a service manager stopping only this process)
    would end Python before that cleanup, leaving the wl-paste watcher behind;
    the next daemon then adds a second one and every copy is stored twice.

    Not at PRIORITY_HIGH. That runs the handler before GDK's Wayland source has
    finished its turn, leaving a read on the display open. Gtk.main() then ends
    with a round trip to the compositor that waits for that read forever: no
    cleanup ran, and systemd killed Clippy after its stop timeout. Not
    signal.signal() either: it loses a SIGTERM that comes before the loop runs.
    """
    import signal

    from gi.repository import GLib, Gtk

    def on_sigterm() -> bool:
        Gtk.main_quit()
        return True

    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, on_sigterm)


def run_daemon() -> int:
    try:
        clipboard.require_tools()
    except clipboard.ClipboardError as exc:
        print(f"clippy: {exc}", file=sys.stderr)
        return 1

    config.ensure_dirs()
    # Two guards, in this order. The lock is what actually serializes two
    # daemons starting at once; the ping is kept because a daemon from a
    # version that predates the lock holds nothing to contend for, which is
    # exactly the situation during an upgrade.
    if not ipc.acquire_single_instance():
        print("clippy: daemon already running.")
        return 0
    if ipc.daemon_running():
        ipc.release_single_instance()
        print("clippy: daemon already running.")
        return 0

    engine = _make_engine()
    bridge = _make_bridge(engine)

    if sys.platform == "darwin":
        return _run_headless(engine, bridge)

    _install_icon()
    sound.ensure()

    import gi
    gi.require_version("Gtk", "3.0")
    from gi.repository import GLib, Gtk  # noqa: E402

    controller = AppController(engine)
    controller.bridge = bridge

    # Sender-side transfer progress (big media): hop onto the GTK thread.
    if engine is not None:
        engine._on_progress = (
            lambda name, sent, total, done:
            GLib.idle_add(controller.progress_update, name, sent, total, done))
    # Keep our mDNS names fresh, or peers lose us and the iPhone's shortcut hangs
    # on a stale clippy-<id>.local. The iPhone first: nothing retries there.
    from . import netwatch
    netwatch.NetWatch(s.readvertise for s in (bridge, engine) if s is not None).start()

    # Which window has focus, so a copy can be traced to its app (KDE only;
    # see sources.FocusTracker). Excluded apps rely on it for ordinary apps.
    from .sources import FocusTracker
    focus = FocusTracker()
    try:
        focus.start()
    except Exception as exc:   # noqa: BLE001 - optional: helper detection still works
        debuglog.log("focus.start_failed", error=str(exc))

    server = ipc.Server(
        handler=lambda cmd: GLib.idle_add(controller.handle_command, cmd),
        query=_sync_query(engine, bridge, focus),
    )
    server.start()

    # The clipboard watcher *is* capture on Linux; keep it alive (see
    # _WatcherKeeper) rather than assume one spawn lasts the session.
    watcher = _WatcherKeeper()
    GLib.timeout_add_seconds(_WATCHER_CHECK_SECONDS, lambda: watcher.check())

    # Persistent X11 (XWayland) clipboard owner: serves recovered clips to X11
    # apps (Claude Desktop, etc.) directly and keeps Xwayland from cycling. Start
    # it now and re-check on a slow tick so it's respawned if it ever dies.
    x11clip.start()
    GLib.timeout_add_seconds(30, lambda: (x11clip.start(), True)[1])

    # Capture whatever is already on the clipboard, then enforce retention.
    def _startup_work():
        eid = capture_current(quiet=True)   # already on the clipboard: no copy sound
        # Mirror it too, don't just record it. A restart leaves the X11 selection
        # with no owner (the previous helper died with the old process), and
        # `wl-paste --watch` only reports *changes* — so without this the clip
        # already on the clipboard would stay unpasteable in XWayland apps until
        # something else was copied. The in-app updater restarts the daemon, so
        # every update opened exactly that window.
        if eid:
            # No keeper.note_current here: the watcher reports the clip that is
            # on the clipboard when it starts, with its CLIPBOARD_STATE, and only
            # that path knows whether it is sensitive. Marking it from this
            # thread could race that hook and re-arm a withdrawn password.
            _current_clipboard(str(eid))
        else:
            _restore_lost_clip()
        storage_apply_retention_safe()
    threading.Thread(target=_startup_work, daemon=True).start()

    # A start opens the panel once, as a visible sign that Clippy is running:
    # a launch by hand, a restart, an update. Not the autostart at login
    # (decided 2026-12-20; before, only an in-app update opened it).
    updated = _take_updated_marker()
    first = _first_start_in_session()
    if updated or not _started_at_login(_session_age(), first):
        GLib.timeout_add_seconds(2, lambda: (controller.open_panel(), False)[1])

    # Periodic retention sweep.
    GLib.timeout_add_seconds(
        _RETENTION_INTERVAL_SECONDS, lambda: (storage_apply_retention_safe(), True)[1]
    )

    # Automatic update check: once shortly after startup, then on a slow tick.
    # Each tick only hits the network if enabled and >24h since the last check.
    GLib.timeout_add_seconds(45, lambda: (auto_update_check(controller), False)[1])
    GLib.timeout_add_seconds(
        _UPDATE_TICK_SECONDS, lambda: (auto_update_check(controller), True)[1]
    )

    # A shortcut capture cut short by a quit or crash can leave the desktop's
    # global shortcuts suspended (Plasma); lift that on the way in and out.
    _recover_capture()
    _quit_on_sigterm()
    print("clippy: daemon started.")
    try:
        Gtk.main()
    except KeyboardInterrupt:
        pass
    finally:
        _recover_capture()
        server.stop()
        x11clip.stop()
        if bridge is not None:
            bridge.stop()
        if engine is not None:
            engine.stop()
        watcher.stop()
    return 0


_retention_failures = 0
_RETENTION_WARN_AFTER = 3


def storage_apply_retention_safe() -> None:
    """Run the retention sweep, surviving any failure — but not silently.

    The catch has to be broad, because this runs on a repeating timer and an
    exception would end it. Swallowing it entirely was the problem: a corrupt or
    unwritable database meant retention never ran again, history and the blob
    directory grew without bound, and nothing anywhere said so. Now every
    failure is logged, and a run of them earns one notification."""
    global _retention_failures
    from . import storage
    try:
        storage.apply_retention()
        _retention_failures = 0
    except Exception as exc:
        _retention_failures += 1
        debuglog.log("retention.failed", error=exc, run=_retention_failures)
        if _retention_failures == _RETENTION_WARN_AFTER:
            notify.send(
                "Clippy can't tidy its history — old clips aren't being removed.",
                "Clippy",
            )


def _simple_note(body: str) -> None:
    """Fire-and-forget desktop note for update progress (best-effort)."""
    notify.send(body)


def _do_update(controller, result) -> None:
    """Handle the notification's 'Update now': download the .deb or Arch
    package, install it via pkexec (which shows its own password dialog), then
    relaunch. Runs on the notification worker thread; progress is reported with
    follow-up notes."""
    import os

    from . import updates
    url = updates.install_url(result)
    if not url:
        return
    _simple_note(f"Downloading Clippy {result.latest}…")
    try:
        path = updates.download_update(url)
    except Exception:
        _simple_note("Update download failed. Try Settings → Check for updates.")
        return
    _simple_note("Installing update — enter your password if prompted.")
    ok, msg = updates.install_update(path)
    try:
        os.remove(path)
    except OSError:
        pass
    if ok:
        _simple_note("Clippy updated — restarting.")
        if controller is not None:
            from gi.repository import GLib
            GLib.idle_add(controller.restart_for_update)
    else:
        _simple_note(f"Update failed: {msg}")


def auto_update_check(controller=None) -> None:
    """If enabled and >24h since the last check, query GitHub on a background
    thread and notify if a newer release exists. Never blocks the main loop.
    The notification offers a one-click 'Update now' when a controller is
    available (so it can relaunch after installing)."""
    def worker():
        from . import telemetry, updates
        telemetry.maybe_report()
        result = updates.auto_check()
        if result and result.update_available and result.latest:
            on_update = (
                (lambda r: _do_update(controller, r))
                if controller is not None else None
            )
            updates.notify(result, on_update=on_update)

    threading.Thread(target=worker, daemon=True).start()
