"""Computer → iPhone, automatically: a "new clip" ping through ntfy.

iOS gives Shortcuts no trigger for "the computer copied something", and
nothing but Apple's own Universal Clipboard can write to the iPhone's
clipboard on its own. What iOS does have is an automation that runs when a
notification arrives from a chosen app. So, on every copy here, Clippy posts
a short message to an ntfy topic (https://ntfy.sh, or a server of your own);
the ntfy app on the iPhone shows it, and a Shortcuts automation on that
notification runs "Get from Clippy", which fetches the clip over the LAN as
usual.

Only the ping goes through ntfy: "New clip on <computer>". The clip itself
never leaves the LAN, and nothing is sent for:

* a clip a password manager marked as sensitive (the capture hook doesn't
  announce those);
* a clip that came from the iPhone, or that the iPhone just got from us
  (the bridge's echo check), so there is no ping-pong;
* a burst of copies: they are coalesced into one ping after a short pause.

Settings live in ``iphone-push.json`` (0600: it holds the access token).
"""
from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import urlparse

from . import config, storage

PUSH_PATH = config.DATA_DIR / "iphone-push.json"
TITLE = "Clippy"          # what the iPhone automation matches ("Title contains")
DEBOUNCE = 1.0            # seconds of quiet before the ping goes out
TIMEOUT = 5.0


def _log(msg: str) -> None:
    try:
        from . import sync
        sync._log("push: " + msg)
    except Exception:
        pass


def check_url(url: str) -> Optional[str]:
    """None if ``url`` is a usable topic URL, else what is wrong with it."""
    p = urlparse((url or "").strip())
    if p.scheme not in ("http", "https") or not p.netloc:
        return "Use the full address, starting with https://"
    topic = p.path.strip("/")
    if not topic:
        return "Add the topic at the end, e.g. https://ntfy.sh/your-topic"
    if "/" in topic:
        return "The topic is one word after the server, e.g. https://ntfy.sh/your-topic"
    return None


class Pusher:
    """Sends the ping. ``bridge`` gives the machine name, the linked phones
    and the echo check; ``post`` is injectable for tests."""

    def __init__(self, bridge, path=None, post=None):
        self.bridge = bridge
        self._path = Path(path) if path else PUSH_PATH
        self._post = post or _http_post
        self._lock = threading.Lock()
        self._timer: Optional[threading.Timer] = None
        self._pending: Optional[int] = None
        self.last_ok: float = 0.0
        self.last_error: Optional[str] = None

    # -- settings ---------------------------------------------------------
    def settings(self) -> dict:
        try:
            data = json.loads(self._path.read_text())
            if isinstance(data, dict):
                return {"url": str(data.get("url") or ""),
                        "token": str(data.get("token") or ""),
                        "enabled": bool(data.get("enabled"))}
        except (OSError, ValueError):
            pass
        return {"url": "", "token": "", "enabled": False}

    def configure(self, url: str, token: str = "", enabled: bool = True) -> None:
        url = (url or "").strip()
        if enabled:
            err = check_url(url)
            if err:
                raise ValueError(err)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self._path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, json.dumps({"url": url, "token": (token or "").strip(),
                                     "enabled": bool(enabled)}, indent=2).encode("utf-8"))
        finally:
            os.close(fd)
        self.last_error = None

    def active(self) -> bool:
        s = self.settings()
        return s["enabled"] and check_url(s["url"]) is None

    def status(self) -> dict:
        s = self.settings()
        return {"url": s["url"], "enabled": s["enabled"], "token_set": bool(s["token"]),
                "last_ok": self.last_ok, "last_error": self.last_error}

    # -- sending ------------------------------------------------------------
    def announce(self, entry_id) -> bool:
        """A clip was copied here. True if a ping was scheduled."""
        if not self.active() or not self.bridge.has_phones():
            return False
        try:
            entry = storage.get(int(entry_id))
        except Exception:
            return False
        if entry is None or self.bridge.phone_has(entry.hash):
            return False
        with self._lock:
            self._pending = int(entry_id)
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(DEBOUNCE, self._fire)
            self._timer.daemon = True
            self._timer.start()
        return True

    def _fire(self) -> None:
        with self._lock:
            eid, self._pending, self._timer = self._pending, None, None
        if eid is None:
            return
        # Still the clip to announce? (It may have come back from the phone
        # meanwhile, or been deleted.)
        entry = storage.get(eid)
        if entry is None or self.bridge.phone_has(entry.hash):
            return
        self.send()

    def send(self, test: bool = False) -> Tuple[bool, str]:
        """Post the ping now. (ok, sentence for the user)."""
        s = self.settings()
        err = check_url(s["url"])
        if err:
            return False, err
        machine = self.bridge.machine_name()
        body = (f"Test from {machine}: the iPhone automation should now run "
                f"Get from Clippy." if test else f"New clip on {machine}")
        headers = {"Title": TITLE, "Tags": "clipboard",
                   "Content-Type": "text/plain; charset=utf-8"}
        if s["token"]:
            headers["Authorization"] = "Bearer " + s["token"]
        ok, msg = self._post(s["url"], body.encode("utf-8"), headers)
        if ok:
            self.last_ok, self.last_error = time.time(), None
        else:
            self.last_error = msg
            _log(f"ping failed: {msg}")
        return ok, ("Sent. Your iPhone should show it in a few seconds." if ok else msg)

    def stop(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = self._pending = None


def _http_post(url: str, body: bytes, headers: dict) -> Tuple[bool, str]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            resp.read(4096)
        return True, "ok"
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            return False, "The server refused the token (check it can write to this topic)."
        if exc.code == 404:
            return False, "No such topic on this server."
        if exc.code == 429:
            return False, "The server is rate-limiting this computer. Try again later."
        return False, f"The server answered {exc.code}."
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return False, f"Can't reach the server ({reason})."
