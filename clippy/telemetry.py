"""Anonymous usage stats, sent to Google Analytics 4 (Measurement Protocol).

GTK-free and stdlib-only, like updates.py: it runs on a background thread and
never raises. On by default; Settings has a switch ("Share anonymous usage
stats"), and ``CLIPPY_NO_TELEMETRY=1`` or ``DO_NOT_TRACK=1`` in the environment
turns it off without touching settings.json.

What is sent, at most once a day (``clippy stats --show`` prints the exact
payload):

* a random install id, made here and used for nothing else (not the sync
  device id, so stats can never be tied to a paired device);
* app version, platform, OS version, desktop (cosmic / hyprland / kde /
  generic / macos) and how Clippy was installed;
* which features are on (sync, iOS sync, sound, plain text, retention, theme)
  and how many peers, iPhones and custom tabs there are;
* how many clips are in history by type, and how often the panel was opened
  and a clip pasted from it since the last report.

Never sent: clipboard content, file names, device or host names, the sync
identity, or anything typed into the panel.

The GA4 property is set by MEASUREMENT_ID and API_SECRET below (or the
CLIPPY_GA_MEASUREMENT_ID / CLIPPY_GA_API_SECRET environment variables). While
either is empty, nothing is collected or sent.
"""
from __future__ import annotations

import json
import os
import platform
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Dict, Optional

from . import __version__, config

# GA4 web data stream → Measurement Protocol API secrets. Empty = disabled.
MEASUREMENT_ID = "G-X1HCXFZLM4"
API_SECRET = "3sjuOIuVSwO0XN5uoB5Opw"

# Shown by both Settings windows when someone turns stats off.
OFF_TITLE = "Turn off usage stats?"
OFF_MESSAGE = (
    "These stats are anonymous and only about usage: the app version, your "
    "desktop and which features are on. Clippy never sends what you copy, "
    "file names or device names.\n\n"
    "They help me, as the developer, see what people use and make Clippy "
    "better.\n\n"
    "If you'd still rather turn them off, that's fine. Feedback and ideas for "
    "new features on GitHub are always welcome.")
OFF_KEEP = "Keep sharing"
OFF_TURN_OFF = "Turn off"
OFF_FEEDBACK = "Turn off and give feedback"
FEEDBACK_URL = "https://github.com/davidboulay/clippy/issues"

ENDPOINT = "https://www.google-analytics.com/mp/collect"
DEBUG_ENDPOINT = "https://www.google-analytics.com/debug/mp/collect"
INTERVAL = 24 * 3600

USAGE_PATH = config.DATA_DIR / "usage.json"   # counters since the last report

_lock = threading.Lock()


# ---- on / off -------------------------------------------------------------
def _credentials() -> tuple:
    mid = os.environ.get("CLIPPY_GA_MEASUREMENT_ID", MEASUREMENT_ID).strip()
    secret = os.environ.get("CLIPPY_GA_API_SECRET", API_SECRET).strip()
    return mid, secret


def env_opt_out() -> bool:
    """True when the environment says not to collect anything."""
    for var in ("CLIPPY_NO_TELEMETRY", "DO_NOT_TRACK"):
        if (os.environ.get(var) or "").strip().lower() in ("1", "true", "yes"):
            return True
    return False


def configured() -> bool:
    mid, secret = _credentials()
    return bool(mid and secret)


def enabled() -> bool:
    if env_opt_out() or not configured():
        return False
    from . import settings
    return bool(settings.get("usage_stats"))


# ---- counters ------------------------------------------------------------
_COUNTERS = ("panel_opens", "pastes")


def _read_counts() -> Dict[str, int]:
    try:
        data = json.loads(USAGE_PATH.read_text())
        if isinstance(data, dict):
            return {k: int(data.get(k, 0) or 0) for k in _COUNTERS}
    except (OSError, ValueError, TypeError):
        pass
    return {k: 0 for k in _COUNTERS}


def _write_counts(counts: Dict[str, int]) -> None:
    config.ensure_dirs()
    tmp = USAGE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(counts))
    tmp.replace(USAGE_PATH)


def count(name: str) -> None:
    """Add one to a usage counter. Cheap, never raises, no-op when disabled."""
    if name not in _COUNTERS:
        return
    try:
        if not enabled():
            return
        with _lock:
            counts = _read_counts()
            counts[name] += 1
            _write_counts(counts)
    except Exception:
        pass


# ---- the report ----------------------------------------------------------
def _install_id() -> str:
    from . import settings
    iid = settings.get("install_id") or ""
    if not iid:
        iid = str(uuid.uuid4())
        settings.set_value("install_id", iid)
    return iid


def _os_version() -> str:
    if sys.platform == "darwin":
        return platform.mac_ver()[0] or "unknown"
    try:
        info = platform.freedesktop_os_release()
        return f"{info.get('ID', 'linux')} {info.get('VERSION_ID', '')}".strip()
    except (OSError, AttributeError):
        return "linux"


def _desktop() -> str:
    if sys.platform == "darwin":
        return "macos"
    try:
        from .desktops import get_desktop
        return get_desktop().name
    except Exception:
        return "unknown"


def _install_source() -> str:
    if sys.platform == "darwin":
        return "mac-app"
    try:
        from . import updates
        return updates.install_source()
    except Exception:
        return "unknown"


def _json_len(path) -> int:
    try:
        data = json.loads(path.read_text())
        return len(data) if isinstance(data, dict) else 0
    except (OSError, ValueError):
        return 0


def _history_counts() -> Dict[str, int]:
    out = {"clips_text": 0, "clips_image": 0, "clips_file": 0, "clips_pinned": 0}
    try:
        from . import storage
        with storage._connect() as conn:
            for kind, n in conn.execute(
                    "SELECT kind, COUNT(*) FROM entries GROUP BY kind"):
                key = f"clips_{kind}"
                if key in out:
                    out[key] = int(n)
        out["clips_pinned"] = storage.count(pinned=True)
    except Exception:
        pass
    return out


def _custom_tabs() -> int:
    try:
        from . import tabs
        return len(tabs.tabs())
    except Exception:
        return 0


def build_payload(event: str = "clippy_active",
                  make_id: bool = True) -> Dict[str, Any]:
    """The exact request body that would be sent. Reads, never writes counters.
    With make_id False (``clippy stats --show``) no install id is created."""
    from . import settings
    prefs = settings.load()
    up = {
        "app_version": __version__,
        "platform": "macos" if sys.platform == "darwin" else "linux",
        "os_version": _os_version()[:36],
        "desktop": _desktop(),
        "install_source": _install_source(),
        "sync_enabled": str(bool(prefs.get("sync_enabled"))).lower(),
        "retention": str(prefs.get("retention")),
        "theme_mode": str(prefs.get("theme_mode")),
    }
    params: Dict[str, Any] = {
        # GA4 counts a user as active only with engagement time and a session.
        "engagement_time_msec": 1,
        "session_id": str(int(time.time())),
        "sync_peers": _json_len(config.PEERS_PATH),
        "iphones": _json_len(config.IPHONES_PATH),
        "custom_tabs": _custom_tabs(),
        "sound_on_copy": int(bool(prefs.get("sound_on_copy"))),
        "always_plain_text": int(bool(prefs.get("always_plain_text"))),
        "keep_clipboard": int(bool(prefs.get("keep_clipboard"))),
    }
    params.update(_history_counts())
    params.update(_read_counts())
    return {
        "client_id": (_install_id() if make_id
                      else (prefs.get("install_id") or "<made on first report>")),
        "user_properties": {k: {"value": v} for k, v in up.items()},
        "events": [{"name": event, "params": params}],
    }


def _post(payload: Dict[str, Any], debug: bool = False,
          timeout: float = 8.0) -> Optional[bytes]:
    mid, secret = _credentials()
    url = f"{DEBUG_ENDPOINT if debug else ENDPOINT}?measurement_id={mid}&api_secret={secret}"
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json",
                 "User-Agent": f"Clippy/{__version__}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if 200 <= resp.status < 300:
                return resp.read()
    except (urllib.error.URLError, OSError, TimeoutError, ValueError):
        pass
    return None


def maybe_report() -> bool:
    """Send the daily report if it is enabled and due. Returns True if sent.

    The first report from an install is a ``clippy_install`` event, one after a
    version change a ``clippy_update`` event, the rest ``clippy_active``. The
    timestamp is only recorded after a successful send, so a failure retries on
    the next tick; counters are reset by what was sent, not zeroed, so a count
    made while the request was in flight is kept.
    """
    try:
        if not enabled():
            return False
        from . import settings
        prefs = settings.load()
        if time.time() - float(prefs.get("last_usage_report") or 0) < INTERVAL:
            return False
        last_version = prefs.get("last_reported_version") or ""
        if not prefs.get("install_id"):
            event = "clippy_install"
        elif last_version and last_version != __version__:
            event = "clippy_update"
        else:
            event = "clippy_active"
        payload = build_payload(event)
        sent = payload["events"][0]["params"]
        if _post(payload) is None:
            return False
        with _lock:
            counts = _read_counts()
            for k in _COUNTERS:
                counts[k] = max(0, counts[k] - int(sent.get(k, 0)))
            _write_counts(counts)
        settings.set_value("last_usage_report", time.time())
        settings.set_value("last_reported_version", __version__)
        return True
    except Exception:
        return False


def maybe_report_async() -> None:
    threading.Thread(target=maybe_report, daemon=True).start()


def forget() -> None:
    """Called when the user turns stats off: drop the id and pending counters,
    so turning them back on later starts as a new, unlinked install."""
    from . import settings
    try:
        settings.set_value("install_id", "")
        settings.set_value("last_usage_report", 0)
        USAGE_PATH.unlink(missing_ok=True)
    except Exception:
        pass


def set_enabled(on: bool) -> None:
    """The Settings switch: store the choice; forget the install when off."""
    from . import settings
    settings.set_value("usage_stats", bool(on))
    if not on:
        forget()
    else:
        maybe_report_async()
