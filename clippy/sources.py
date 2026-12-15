"""Which app a clip was copied from (Linux).

Wayland never says who owns the clipboard, so Clippy works it out from two
clues, in this order:

1. **A helper holds the clip.** Tools such as Handy (dictation), scripts and
   screenshot tools don't own the clipboard themselves: they run ``wl-copy``
   (or ``xclip`` / ``xsel``), and that small process serves the clip until the
   next copy replaces it. It is a child of the app that started it, so it sits
   in that app's systemd unit (``handy.service``, ``app-bitwarden@….service``,
   ``app-com.google.Chrome-1234.scope``), and the unit names the app. This is
   the only clue that works for dictation tools: they paste into the window
   you are looking at, so the focused window is the wrong answer for them.
2. **Otherwise, the focused window.** An ordinary app copies on your command,
   in its own window. On KDE the daemon follows focus with a small KWin
   script (see ``FocusTracker``); on Hyprland ``hyprctl activewindow`` answers
   directly. Other desktops only get the helper clue.

An app is identified by its desktop-file id where one can be found
(``com.mitchellh.ghostty``, ``bitwarden``, ``handy``), so a rule set from either
clue matches the other. GTK-free: the capture hook imports this.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional

from . import config, debuglog

# Clippy itself, as it shows up as a source: its own wl-copy when you paste a
# clip from the panel or a synced clip lands, and its panel when it has focus.
SELF_IDS = {"clippy", "io.github.davidboulay.clippy"}

_HELPERS = ("wl-copy", "xclip", "xsel")
_INDEX_PATH = config.DATA_DIR / "app-index.json"


# -- app identity ---------------------------------------------------------------
def _app_dirs() -> List[Path]:
    home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share")
    dirs = [home] + [Path(d) for d in (os.environ.get("XDG_DATA_DIRS")
                                       or "/usr/local/share:/usr/share").split(":") if d]
    dirs += [home / "flatpak/exports/share", Path("/var/lib/flatpak/exports/share")]
    out, seen = [], set()
    for d in dirs:
        a = d / "applications"
        if a.is_dir() and str(a) not in seen:
            seen.add(str(a))
            out.append(a)
    return out


def _parse_desktop(path: Path) -> Optional[Dict[str, str]]:
    info: Dict[str, str] = {}
    in_main = False
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if line.startswith("["):
                    if in_main:
                        break
                    in_main = line == "[Desktop Entry]"
                    continue
                if not in_main or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                k = k.strip()
                if k in ("Name", "Icon", "StartupWMClass", "Exec", "NoDisplay", "Type"):
                    info.setdefault(k, v.strip())
    except OSError:
        return None
    if info.get("Type", "Application") != "Application" or "Name" not in info:
        return None
    return info


def _scan() -> Dict[str, Dict[str, str]]:
    apps: Dict[str, Dict[str, str]] = {}
    for d in _app_dirs():
        try:
            files = sorted(d.rglob("*.desktop"))
        except OSError:
            continue
        for f in files:
            app_id = str(f.relative_to(d))[:-len(".desktop")].replace("/", "-")
            if app_id in apps:          # first directory wins, as in XDG
                continue
            info = _parse_desktop(f)
            if info is None:
                continue
            exe = ""
            if info.get("Exec"):
                parts = [p for p in info["Exec"].split() if "=" not in p or p.startswith("/")]
                if parts and parts[0] in ("env", "flatpak"):
                    parts = [p for p in parts[1:] if not p.startswith("-")]
                exe = os.path.basename(parts[0]) if parts else ""
            apps[app_id] = {"name": info["Name"], "icon": info.get("Icon", ""),
                            "wmclass": info.get("StartupWMClass", ""), "exe": exe,
                            "hidden": info.get("NoDisplay", "") == "true"}
    return apps


_index_cache: Dict[str, object] = {"key": None, "apps": {}}
_index_lock = threading.Lock()


def _index() -> Dict[str, Dict[str, str]]:
    """Every installed app by desktop id, cached on disk until an applications
    directory changes (the capture hook is a new process on every copy)."""
    dirs = _app_dirs()
    key = [f"{d}:{d.stat().st_mtime_ns}" for d in dirs if d.exists()]
    with _index_lock:
        if _index_cache["key"] == key:
            return _index_cache["apps"]   # type: ignore[return-value]
        try:
            cached = json.loads(_INDEX_PATH.read_text())
            if cached.get("key") == key:
                _index_cache.update(key=key, apps=cached["apps"])
                return cached["apps"]
        except (OSError, ValueError, KeyError):
            pass
        apps = _scan()
        _index_cache.update(key=key, apps=apps)
        try:
            config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            tmp = _INDEX_PATH.with_suffix(".tmp")
            tmp.write_text(json.dumps({"key": key, "apps": apps}))
            tmp.replace(_INDEX_PATH)
        except OSError:
            pass
        return apps


def _lookup(name: str) -> Optional[str]:
    """The desktop id for a name taken from a unit, window class or desktop
    file name, or None."""
    if not name:
        return None
    apps = _index()
    low = name.lower().removesuffix(".desktop")
    for app_id in apps:
        if app_id.lower() == low:
            return app_id
    for field in ("wmclass", "exe"):
        for app_id, a in apps.items():
            if a.get(field, "").lower() == low:
                return app_id
    # "ghostty" for "com.mitchellh.ghostty"; visible apps first.
    hits = [i for i in apps if i.lower().rsplit(".", 1)[-1] == low]
    hits.sort(key=lambda i: apps[i].get("hidden", False))
    return hits[0] if hits else None


def canonical(raw: str) -> str:
    """A stable app id for ``raw``: its desktop id when one matches, trying
    shorter prefixes of a dashed name ("ghostty-surface-transient" is a
    terminal tab of Ghostty), else ``raw`` lower-cased."""
    raw = (raw or "").strip()
    if not raw:
        return ""
    parts = raw.split("-")
    for n in range(len(parts), 0, -1):
        hit = _lookup("-".join(parts[:n]))
        if hit:
            return hit
    return raw.lower()


def display(app_id: str) -> Dict[str, str]:
    """{"id", "name", "icon"} for showing an app to people."""
    a = _index().get(app_id) or {}
    name = a.get("name") or (app_id.rsplit(".", 1)[-1].replace("-", " ").title()
                             if app_id else "Unknown app")
    return {"id": app_id, "name": name, "icon": a.get("icon", "")}


def is_self(app_id: Optional[str]) -> bool:
    return bool(app_id) and app_id.lower() in SELF_IDS


# -- clue 1: the helper process that holds the clip ----------------------------
_UNIT_SUFFIX = re.compile(r"\.(service|scope|slice)$")
_RANDOM_TAIL = re.compile(r"-(\d+|[0-9a-f]{8,})$")
_LAUNCHERS = ("flatpak-", "snap-", "gnome-", "kde-", "plasma-")


def unit_app(unit: str) -> Optional[str]:
    """The app named by a systemd user unit, raw (not yet canonical).

    ``app-<launcher>-<id>@<random>.service`` and ``app-<launcher>-<id>-<random>.scope``
    are the XDG naming scheme every desktop uses to launch apps; a plain
    ``handy.service`` in app.slice is a user unit named after its program."""
    unit = unit.replace("\\x2d", "-")
    if not _UNIT_SUFFIX.search(unit) or unit.endswith(".slice"):
        return None
    name = _UNIT_SUFFIX.sub("", unit).split("@", 1)[0]
    if name.startswith("app-"):
        name = name[4:]
        if unit.endswith(".scope"):
            name = _RANDOM_TAIL.sub("", name)
        for launcher in _LAUNCHERS:
            if name.startswith(launcher):
                name = name[len(launcher):]
                break
        if name.startswith("dbus-"):
            return None
    return name or None


def _pid_unit(pid: int) -> Optional[str]:
    try:
        with open(f"/proc/{pid}/cgroup") as fh:
            line = fh.read().strip().splitlines()[-1]
    except (OSError, IndexError):
        return None
    path = line.split("::", 1)[-1] if "::" in line else line.split(":")[-1]
    leaf = path.rstrip("/").rsplit("/", 1)[-1]
    if "/app.slice/" not in path and not leaf.startswith("app-"):
        return None
    return leaf


def pid_app(pid: int) -> Optional[str]:
    unit = _pid_unit(pid)
    raw = unit_app(unit) if unit else None
    return canonical(raw) if raw else None


def _cmdline(pid: str) -> List[str]:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            return [a.decode("utf-8", "replace") for a in fh.read().split(b"\0") if a]
    except OSError:
        return []


def _start_ticks(pid: str) -> int:
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return int(fh.read().rsplit(")", 1)[1].split()[19])
    except (OSError, IndexError, ValueError):
        return 0


def _serves_clipboard(prog: str, args: List[str]) -> bool:
    """False for a helper that holds the *primary* selection (middle-click
    paste) rather than the clipboard, or that is reading, not serving."""
    if prog == "wl-copy":
        return not any(a in ("-p", "--primary") for a in args[1:])
    if prog == "xclip":
        if any(a in ("-o", "-out") for a in args[1:]):
            return False
        for i, a in enumerate(args[1:-1], 1):
            if a in ("-selection", "-sel", "-se"):
                return args[i + 1].lower().startswith("c")
        return False
    if prog == "xsel":
        return any(a in ("-b", "--clipboard") for a in args[1:]) and \
            not any(a in ("-o", "--output") for a in args[1:])
    return False


def helper_owner(text: Optional[str] = None) -> Optional[int]:
    """Pid of the wl-copy / xclip / xsel process serving the clipboard, or None.

    When several are alive (the one being replaced may not have exited yet),
    the one whose arguments are the clip's text wins (Handy passes it that way),
    else the newest."""
    best = None
    for pid in os.listdir("/proc"):
        if not pid.isdigit():
            continue
        try:
            with open(f"/proc/{pid}/comm") as fh:
                comm = fh.read().strip()
        except OSError:
            continue
        if comm not in _HELPERS:
            continue
        args = _cmdline(pid)
        if not args or not _serves_clipboard(comm, args):
            continue
        exact = bool(text) and args[-1] == text
        rank = (exact, _start_ticks(pid))
        if best is None or rank > best[0]:
            best = (rank, int(pid))
    return best[1] if best else None


# -- clue 2: the focused window ------------------------------------------------
def _hyprland_focus() -> Optional[str]:
    if not os.environ.get("HYPRLAND_INSTANCE_SIGNATURE") or not shutil.which("hyprctl"):
        return None
    try:
        out = subprocess.run(["hyprctl", "activewindow", "-j"], capture_output=True,
                             text=True, timeout=1).stdout
        win = json.loads(out or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    pid = win.get("pid")
    return (pid_app(pid) if isinstance(pid, int) and pid > 0 else None) \
        or (canonical(win.get("class", "")) or None)


def _daemon_focus() -> Optional[str]:
    from . import ipc
    reply = ipc.send("_focus", timeout=1.0)
    # "ok" is an older daemon that doesn't know the question.
    if not reply or reply.startswith("err") or reply in ("none", "ok"):
        return None
    return reply.strip() or None


def focused_app() -> Optional[str]:
    return _hyprland_focus() or _daemon_focus()


def detect(text: Optional[str] = None) -> Optional[Dict[str, str]]:
    """{"id", "via"} for the app the current clipboard came from, or None."""
    t0 = time.monotonic()
    pid = helper_owner(text)
    if pid is not None:
        # Clippy's own wl-copy (a paste from the panel, a clip from another
        # device) runs in Clippy's unit, which is also this hook's: the hook is
        # a child of the daemon's wl-paste. Compared by unit, not by name, so a
        # Clippy started from a terminal isn't taken for the terminal.
        unit = _pid_unit(pid)
        if unit is not None and unit == _pid_unit(os.getpid()):
            debuglog.log("source.self", pid=pid)
            return {"id": "clippy", "via": "self"}
        app = pid_app(pid)
        if app:
            debuglog.log("source.helper", app=app, pid=pid,
                         ms=int((time.monotonic() - t0) * 1000))
            return {"id": app, "via": "helper"}
    app = focused_app()
    debuglog.log("source.focus", app=app or "", ms=int((time.monotonic() - t0) * 1000))
    return {"id": app, "via": "focus"} if app else None


def running_apps() -> List[str]:
    """Apps with a process running now, as canonical ids (for the picker)."""
    root = Path(f"/sys/fs/cgroup/user.slice/user-{os.getuid()}.slice/"
                f"user@{os.getuid()}.service/app.slice")
    out: List[str] = []
    try:
        units = [p.name for p in root.iterdir() if p.is_dir()]
    except OSError:
        return out
    apps = _index()
    for unit in units:
        raw = unit_app(unit)
        if not raw:
            continue
        app = canonical(raw)
        if (app in apps and app not in out and not is_self(app)
                and not apps[app].get("hidden")):
            out.append(app)
    return out


# -- KDE: follow the focused window (runs in the daemon) -----------------------
_KWIN_SCRIPT = """
function report(w) {
    if (!w) return;
    callDBus("%(bus)s", "/io/github/clippy/Focus", "io.github.clippy.Focus",
             "Activated", String(w.desktopFileName || ""),
             String(w.resourceClass || ""), w.pid || 0);
}
workspace.windowActivated.connect(report);
report(workspace.activeWindow);
"""
_FOCUS_XML = """<node><interface name="io.github.clippy.Focus">
<method name="Activated"><arg type="s" direction="in"/><arg type="s" direction="in"/>
<arg type="i" direction="in"/></method></interface></node>"""


class FocusTracker:
    """Keeps the app of the focused window, on KDE Plasma (KWin 6).

    KWin tells nobody which window has focus, but it runs scripts, and a
    script can call D-Bus. So the daemon owns a bus name and loads a three-line
    script that calls it on every focus change. Loaded scripts live until KWin
    restarts, so a restarted daemon reloads it under the same plugin name."""

    BUS = "io.github.clippy.Focus"
    PLUGIN = "clippy-focus"

    def __init__(self) -> None:
        self.current: Optional[str] = None
        self._raw = ("", "", 0)
        self._owner = 0

    def start(self) -> bool:
        if "KDE" not in (os.environ.get("XDG_CURRENT_DESKTOP") or "").upper():
            return False
        try:
            from gi.repository import Gio
        except ImportError:
            return False
        node = Gio.DBusNodeInfo.new_for_xml(_FOCUS_XML)

        def on_call(_conn, _sender, _path, _iface, _method, params, inv):
            inv.return_value(None)
            desktop, cls, pid = params.unpack()
            self._raw = (desktop, cls, pid)
            self.current = None        # resolved lazily, off the main loop

        def on_bus(conn, _name):
            conn.register_object("/io/github/clippy/Focus", node.interfaces[0],
                                 on_call, None, None)
            threading.Thread(target=self._load_script, args=(conn,), daemon=True).start()

        self._owner = Gio.bus_own_name(Gio.BusType.SESSION, self.BUS,
                                       Gio.BusNameOwnerFlags.REPLACE, on_bus, None, None)
        return True

    def _load_script(self, conn) -> None:
        from gi.repository import Gio, GLib
        path = config.DATA_DIR / "kwin-focus.js"
        try:
            config.DATA_DIR.mkdir(parents=True, exist_ok=True)
            path.write_text(_KWIN_SCRIPT % {"bus": self.BUS})
            proxy = Gio.DBusProxy.new_sync(conn, 0, None, "org.kde.KWin", "/Scripting",
                                           "org.kde.kwin.Scripting", None)
            proxy.call_sync("unloadScript", GLib.Variant("(s)", (self.PLUGIN,)), 0, 2000, None)
            proxy.call_sync("loadScript", GLib.Variant("(ss)", (str(path), self.PLUGIN)),
                            0, 2000, None)
            proxy.call_sync("start", None, 0, 2000, None)
            debuglog.log("focus.kwin_loaded")
        except Exception as exc:   # noqa: BLE001 - no KWin scripting: helper clue only
            debuglog.log("focus.kwin_failed", error=str(exc))

    def query(self) -> str:
        """The focused app's id, or "none". Called from the IPC thread."""
        if self.current is None:
            desktop, cls, pid = self._raw
            # The window's own desktop file name first: an app started from a
            # terminal sits in the terminal's unit, so its pid would name the
            # terminal.
            app = ((_lookup(desktop) if desktop else None)
                   or (pid_app(pid) if pid else None)
                   or canonical(cls) or canonical(desktop))
            self.current = app or ""
        return self.current or "none"
