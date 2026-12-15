"""Computer → iPhone, automatically: a "new clip" ping through ntfy.

iOS gives Shortcuts no trigger for "the computer copied something", and
nothing but Apple's own Universal Clipboard can write to the iPhone's
clipboard on its own. What iOS does have is an automation that runs when a
notification arrives from a chosen app. So, on every copy here, Clippy
notifies the ntfy app on the iPhone; a Shortcuts automation on that
notification runs "Get from Clippy", which fetches the clip over the LAN as
usual.

Two modes:

* ``builtin`` (default, one device is enough): Clippy *is* the ntfy server.
  The iPhone's ntfy app subscribes to ``http://clippy-xxxxxx.local:47824`` and
  a random topic. iOS can't keep a connection open in the background, so, like
  any self-hosted ntfy with ``upstream-base-url``, Clippy wakes the app through
  ntfy.sh: an empty POST to ``https://ntfy.sh/<sha256(base URL/topic)>`` with
  ``X-Poll-ID``. Apple's push wakes the app, which then fetches the message
  from us (``GET /<topic>/json?poll=1&id=…``). ntfy.sh sees a hash and an id,
  never the text. Served on the iPhone bridge's port, LAN only, and only while
  this mode is on: otherwise those paths are 404.
* ``server``: post to an ntfy server of your own (or ntfy.sh), with an
  optional access token.

Only the ping is a notification: "New clip on <computer>". The clip itself
never leaves the LAN, and nothing is sent for:

* a clip a password manager marked as sensitive (the capture hook doesn't
  announce those);
* a clip from an app set to "Save, but don't sync" (exclusions.py);
* a clip that came from the iPhone, or that the iPhone just got from us
  (the bridge's echo check), so there is no ping-pong;
* a burst of copies: they are coalesced into one ping after a short pause.

Settings live in ``iphone-push.json`` (0600: it holds the access token).
"""
from __future__ import annotations

import hashlib
import json
import os
import secrets
import string
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import parse_qs, urlparse

from . import config, storage

PUSH_PATH = config.DATA_DIR / "iphone-push.json"
TITLE = "Clippy"          # what the iPhone automation matches ("Title contains")
DEBOUNCE = 1.0            # seconds of quiet before the ping goes out
# ntfy.sh limits how many requests one public IP address may send in a day,
# and every computer behind the same home router shares that quota. So
# automatic pings are spaced at least MIN_GAP apart (copies in between are
# announced by the next one: the app fetches every waiting message), and after
# ntfy.sh says the quota is used up, Clippy stops trying for QUOTA_PAUSE.
# Refused requests may count against the quota too.
MIN_GAP = 20.0
QUOTA_PAUSE = 3600.0
_QUOTA = "Too many notifications today."
TIMEOUT = 5.0
UPSTREAM = "https://ntfy.sh"   # relays the wake-up to Apple's push service
RETRY_AFTER = 3.0         # seconds before the one retry of a failed automatic ping
KEEP = 50                 # messages kept for the app to fetch (built-in mode)
KEEP_SECONDS = 12 * 3600
_ID_CHARS = string.ascii_letters + string.digits
_TOPIC_CHARS = string.ascii_lowercase + string.digits   # typed on a phone keyboard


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


def topic_hash(base_url: str, topic: str) -> str:
    """The ntfy.sh topic the iOS app listens on for a self-hosted topic:
    sha256 of the topic URL (ntfy's forwardPollRequest / the app's topicHash)."""
    return hashlib.sha256(f"{base_url.rstrip('/')}/{topic}".encode()).hexdigest()


class Pusher:
    """Sends the ping. ``bridge`` gives the machine name, the .local address,
    the linked phones and the echo check; ``post`` is injectable for tests."""

    def __init__(self, bridge, path=None, post=None):
        self.bridge = bridge
        self._path = Path(path) if path else PUSH_PATH
        self._post = post or _http_post
        self._lock = threading.Lock()
        self._timer: Optional[threading.Timer] = None
        self._pending: Optional[int] = None
        self._messages: deque = deque(maxlen=KEEP)
        self.last_ok: float = 0.0
        self.last_error: Optional[str] = None
        self._last_ping = -MIN_GAP    # time.monotonic() of the last automatic try
        self.paused_until: float = 0.0  # time.time(): no automatic ping before

    # -- settings ---------------------------------------------------------
    def settings(self) -> dict:
        data = {}
        try:
            data = json.loads(self._path.read_text())
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            pass
        # A file from before the built-in server only had a server URL.
        mode = data.get("mode") or ("server" if data.get("url") else "builtin")
        return {"mode": "server" if mode == "server" else "builtin",
                "url": str(data.get("url") or ""),
                "token": str(data.get("token") or ""),
                # Built-in mode: an ntfy.sh access token sent with the wake-up,
                # so ntfy.sh counts it against that account, not this address.
                "upstream_token": str(data.get("upstream_token") or ""),
                "topic": str(data.get("topic") or ""),
                "enabled": bool(data.get("enabled"))}

    def configure(self, url: str = "", token: str = "", enabled: bool = True,
                  mode: Optional[str] = None,
                  upstream_token: Optional[str] = None) -> None:
        """``upstream_token`` None keeps the saved one; "" removes it."""
        cur = self.settings()
        if upstream_token is None:
            upstream_token = cur["upstream_token"]
        mode = mode or cur["mode"]
        url = (url or "").strip()
        if enabled and mode == "server":
            err = check_url(url)
            if err:
                raise ValueError(err)
        topic = cur["topic"] or "clippy-" + "".join(
            secrets.choice(_TOPIC_CHARS) for _ in range(16))
        self._path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(self._path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, json.dumps({"mode": mode, "url": url,
                                     "token": (token or "").strip(),
                                     "upstream_token": upstream_token.strip(),
                                     "topic": topic,
                                     "enabled": bool(enabled)}, indent=2).encode("utf-8"))
        finally:
            os.close(fd)
        self.last_error = None

    def base_url(self) -> str:
        """The server address the ntfy app subscribes to (built-in mode)."""
        return f"http://{self.bridge.host()}:{self.bridge.port}"

    def active(self) -> bool:
        s = self.settings()
        if not s["enabled"]:
            return False
        return s["mode"] == "builtin" or check_url(s["url"]) is None

    def serving(self) -> bool:
        s = self.settings()
        return s["enabled"] and s["mode"] == "builtin"

    def status(self) -> dict:
        s = self.settings()
        out = {"mode": s["mode"], "url": s["url"], "enabled": s["enabled"],
               "token_set": bool(s["token"]), "last_ok": self.last_ok,
               "last_error": self.last_error,
               "paused_until": self.paused_until if self.paused_until > time.time() else 0}
        if s["mode"] == "builtin":
            out.update(server=self.base_url(), topic=s["topic"],
                       upstream_token_set=bool(s["upstream_token"]))
        return out

    # -- sending ------------------------------------------------------------
    def announce(self, entry_id) -> bool:
        """A clip was copied here. True if a ping was scheduled."""
        if not self.active() or not self.bridge.has_phones():
            return False
        try:
            entry = storage.get(int(entry_id))
        except Exception:
            return False
        if entry is None or entry.local_only or self.bridge.phone_has(entry.hash):
            return False
        with self._lock:
            self._pending = int(entry_id)
            if self._timer is not None:
                self._timer.cancel()
            delay = max(DEBOUNCE, self._last_ping + MIN_GAP - time.monotonic())
            self._timer = threading.Timer(delay, self._fire)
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
        if entry is None or entry.local_only or self.bridge.phone_has(entry.hash):
            return
        self.send()

    def send(self, test: bool = False) -> Tuple[bool, str]:
        """Send the ping now. (ok, sentence for the user). An automatic ping
        that couldn't get through (no route, timeout, a 5xx) is tried once
        more after RETRY_AFTER: on a slow mobile connection the first TLS
        handshake to ntfy.sh can time out. A test isn't retried: the person
        clicking it wants the answer now."""
        s = self.settings()
        machine = self.bridge.machine_name()
        body = (f"Test from {machine}: the iPhone automation should now run "
                f"Get from Clippy." if test else f"New clip on {machine}")
        if s["mode"] == "builtin":
            post = self._builtin_post(s, body)
        else:
            err = check_url(s["url"])
            if err:
                return False, err
            headers = {"Title": TITLE, "Tags": "clipboard",
                       "Content-Type": "text/plain; charset=utf-8"}
            if s["token"]:
                headers["Authorization"] = "Bearer " + s["token"]

            def post():
                return self._post(s["url"], body.encode("utf-8"), headers)
        if not test and time.time() < self.paused_until:
            # The message is kept (built-in mode) so refreshing the ntfy app
            # still shows it; only the wake-up through ntfy.sh is skipped.
            until = time.strftime("%H:%M", time.localtime(self.paused_until))
            _log(f"ping skipped: ntfy.sh quota used up, next try after {until}")
            return False, self.last_error or _QUOTA
        t0 = time.monotonic()
        if not test:
            self._last_ping = t0
        ok, msg = post()
        if not ok and not test and _retryable(msg):
            _log(f"ping failed, retrying in {RETRY_AFTER:g} s: {msg}")
            time.sleep(RETRY_AFTER)
            ok, msg = post()
        if ok:
            self.last_ok, self.last_error = time.time(), None
            self.paused_until = 0.0   # a test that gets through ends the pause
            # Logged so a slow notification can be placed: Clippy's side ends
            # here, and the ntfy app's fetch shows up as "ntfy app json".
            _log(f"ping sent ({int((time.monotonic() - t0) * 1000)} ms)"
                 + (" [test]" if test else ""))
        else:
            self.last_error = msg
            _log(f"ping failed: {msg}")
            if msg.startswith(_QUOTA):
                self.paused_until = time.time() + QUOTA_PAUSE
                until = time.strftime("%H:%M", time.localtime(self.paused_until))
                self.last_error = (f"{_QUOTA} Clippy tries again after {until}. "
                                   "Refresh the ntfy app to see new clips meanwhile.")
                _log(f"pings paused until {until}")
        return ok, ("Sent. Your iPhone should show it in a few seconds." if ok else msg)

    def _builtin_post(self, s: dict, body: str):
        """Keep the message for the app to fetch (once, whatever the retries),
        and return the call that wakes the app through ntfy.sh."""
        now = int(time.time())
        mid = "".join(secrets.choice(_ID_CHARS) for _ in range(12))
        with self._lock:
            self._messages.append({"id": mid, "time": now, "expires": now + KEEP_SECONDS,
                                   "event": "message", "topic": s["topic"],
                                   "title": TITLE, "message": body,
                                   "tags": ["clipboard"]})
        url = f"{UPSTREAM}/{topic_hash(self.base_url(), s['topic'])}"
        headers = {"X-Poll-ID": mid}
        if s["upstream_token"]:
            # As a self-hosted ntfy does with upstream-access-token.
            headers["Authorization"] = "Bearer " + s["upstream_token"]
        return lambda: self._post(url, b"", headers)

    # -- built-in server: what the ntfy iOS app asks for --------------------
    def serve(self, path: str, query: str) -> Optional[Tuple[int, bytes, str]]:
        """Answer an ntfy app request, or None if ``path`` isn't ours (or the
        built-in server is off). (status, body, content type)."""
        if not self.serving():
            return None
        topic = self.settings()["topic"]
        if path == f"/{topic}/auth":
            return 200, b'{"success":true}\n', "application/json"
        if path != f"/{topic}/json":
            return None
        q = parse_qs(query or "")
        now = time.time()
        with self._lock:
            msgs = [m for m in self._messages if m["expires"] > now]
        want = (q.get("id") or [None])[0]
        if want is not None:
            msgs = [m for m in msgs if m["id"] == want]
        else:
            since = (q.get("since") or ["all"])[0]
            ids = [m["id"] for m in msgs]
            if since in ids:
                msgs = msgs[ids.index(since) + 1:]
            elif since.isdigit():
                msgs = [m for m in msgs if m["time"] >= int(since)]
        body = "".join(json.dumps(m) + "\n" for m in msgs).encode("utf-8")
        return 200, body, "application/x-ndjson; charset=utf-8"

    def stop(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = self._pending = None


_UNREACHABLE = "Can't reach the server"


def _retryable(msg: str) -> bool:
    """A failure a second try a few seconds later can fix: no connection, a
    timeout, or the server's own error (5xx). Not a refused token or topic."""
    return msg.startswith(_UNREACHABLE) or msg.startswith("The server answered 5")


def _http_post(url: str, body: bytes, headers: dict) -> Tuple[bool, str]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            resp.read(4096)
        return True, "ok"
    except urllib.error.HTTPError as exc:
        # Keep what the server said: ntfy.sh's JSON names the limit that was
        # hit ("limit reached: too many requests", "daily message quota ...").
        try:
            detail = exc.read(400).decode("utf-8", "replace").strip()
        except Exception:
            detail = ""
        retry = exc.headers.get("Retry-After") if exc.headers else None
        _log(f"{urlparse(url).netloc} answered {exc.code}"
             + (f" (Retry-After: {retry})" if retry else "")
             + (f": {detail}" if detail else ""))
        if exc.code in (401, 403):
            return False, "The server refused the token (check it can write to this topic)."
        if exc.code == 404:
            return False, "No such topic on this server."
        if exc.code == 429:
            return False, _QUOTA + " Try again later."
        return False, f"The server answered {exc.code}."
    except (urllib.error.URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return False, f"{_UNREACHABLE} ({reason})."
