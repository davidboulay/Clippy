"""iPhone bridge: a small HTTP endpoint that an iOS Shortcut talks to.

An iPhone can't run Clippy, and a Shortcut can't speak the encrypted sync
protocol (it has SHA-256 but no HMAC, no encryption, no raw sockets). What a
Shortcut *can* do is "Get Contents of URL" over plain HTTP. So the daemon
offers that, on its own port, only once an iPhone has been added:

    GET  /iphone/v1/time    this machine's unix time (no auth): the Shortcut
                            signs with it, so the phone's clock and time zone
                            never matter
    GET  /iphone/v1/hello   link check; answers with this machine's name
    POST /iphone/v1/clip    body = text, image or file: stored and put on the
                            clipboard, like a clip from a synced peer
    GET  /iphone/v1/clip    the latest clip, for "Get from Clippy"

Design notes (docs/iphone-bridge.md has the full story):

* Every request carries ``X-Clippy-Auth: <iphone id>.<unix time>.<nonce>.<sig>``
  where ``sig = sha256(key + time + nonce + METHOD + path)`` as lowercase hex,
  computed by the Shortcut's "Generate Hash", and the nonce is any 1-64 letters
  or digits that change per request (a "Random Number"). Without the nonce, two
  requests in the same second would share a signature and the second would be
  refused as a replay. The key never travels after linking (it is in the
  QR code on the screen). A time outside +-90 s is refused, and so is a repeated
  signature, so a header sniffed off the LAN is useless.
* Clip contents travel UNENCRYPTED on the LAN. That is the honest limit of a
  Shortcut; requests from outside private address ranges are refused.
* Every answer is one short sentence the Shortcut can show as a banner, and the
  last contact / last problem per iPhone is kept for ``clippy iphone list`` and
  the settings window: when something fails, it says what, on both sides.
* Echo: "Get from Clippy" sets the iPhone clipboard, and with an automation on
  clipboard changes (the Clip app) the iPhone would send it straight back. A
  clip equal to what we just handed out, or to the newest history entry, is
  acknowledged and dropped.
* The phone reaches us as ``clippy-<6 hex of device id>.local``, a name this
  module publishes over mDNS. It is unique by construction and independent of
  the OS host name (Avahi renamed one 218 times in a boot), and it is
  re-published when the address changes.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable, Dict, Optional, Tuple
from urllib.parse import unquote

from . import config, settings, storage

API = "/iphone/v1"

# The shortcuts the iPhone installs, as iCloud links (Settings → iOS sync shows
# each as a QR code to scan). Order = install order. They read and write files
# at the top of iCloud Drive/Shortcuts (clippy-link.json, clippy-near-laptop.txt)
# because Save File doesn't create a missing folder. The tethering automations
# (Laptop connected / disconnected) are a tutorial, not a link: their Bluetooth
# trigger names one computer. Build steps: docs/iphone-shortcut.md.
# Raised when a shared shortcut changes in a way people who already installed
# it should pick up; Settings then shows a notice to them once (not to a new
# install). SHORTCUTS_RENEWED: which entries of SHORTCUTS to install again.
#   2 (2026-12-20): Send to Clippy and Get from Clippy show their banner
#   without sound; Automatic send stays quiet while the computer is off.
SHORTCUTS_REV = 2
SHORTCUTS_RENEWED = (2, 3, 4)


def shortcuts_notice(seen, has_phones: bool):
    """Should Settings tell this person to install the changed shortcuts
    again? Returns (show, value to store, or None to leave it).

    ``seen`` is the stored revision, None when nothing was ever decided.
    Nobody has linked an iPhone on a new install, so it gets the current
    revision at once and never sees a notice: the codes it scans are the new
    ones. Someone with a linked iPhone and an older revision installed the
    old shortcuts, and sees it until they close it."""
    if seen is None and not has_phones:
        return False, SHORTCUTS_REV
    return (seen or 0) < SHORTCUTS_REV, None


SHORTCUTS = (
    ("Clippy Sign", "https://www.icloud.com/shortcuts/1af75bc68f714776a6ea4179c26bdef0"),
    ("Clippy Link", "https://www.icloud.com/shortcuts/3f1679f92c804594b1b0b771822c2f5a"),
    ("Send to Clippy", "https://www.icloud.com/shortcuts/7a878040d94a4beb9ee0f0097eb2ceb3"),
    ("Get from Clippy", "https://www.icloud.com/shortcuts/66db57c393334196bdff513af975294f"),
    # Reshared 2026-12-20: also reads clippy-near-laptop.txt on Wi-Fi, so it
    # stays quiet while the computer is off (see clippy/btlink.py). Without
    # that file it sends as before.
    ("Automatic send with the Clip app",
     "https://www.icloud.com/shortcuts/de5033307a28489f920e59d4be116851"),
    # Computer -> iPhone (clippy/push.py): on an ntfy notification titled
    # "Clippy", run Get from Clippy. No Wi-Fi check: with the built-in server
    # the notification only arrives where the computer is reachable.
    ("Automatic receive from Clippy",
     "https://www.icloud.com/shortcuts/b0b09c93f7f647399282a9aa813eee5c"),
)
CLOCK_WINDOW = 90          # seconds of clock difference accepted
_REPLAY_KEEP = 2 * CLOCK_WINDOW + 10
_GIVEN_TTL = 600           # seconds a clip handed to the phone counts as an echo
_READ_CHUNK = 1024 * 1024


def _log(msg: str) -> None:
    """Same log as sync: one place to look when a clip didn't arrive."""
    try:
        from . import sync
        sync._log("iphone: " + msg)
    except Exception:
        pass


def _device_id(path: Path) -> str:
    """The stable per-device id sync uses; created here if sync never ran."""
    config.ensure_dirs()
    try:
        did = path.read_text().strip()
        if did:
            return did
    except OSError:
        pass
    did = uuid.uuid4().hex
    path.write_text(did)
    return did


def host_label(device_id: str) -> str:
    """``clippy-7f3a2c``: the .local name the iPhone uses for this machine."""
    return "clippy-" + "".join(c for c in device_id.lower() if c in "0123456789abcdef")[:6]


def lan_ip() -> str:
    """The IPv4 address other LAN hosts reach us on (127.0.0.1 if none)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))   # no packet is sent
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def sign(key: str, ts: int, nonce: str, method: str, path: str) -> str:
    """The signature a Shortcut computes: sha256 of the five parts, as text."""
    return hashlib.sha256(
        f"{key}{ts}{nonce}{method.upper()}{path}".encode("utf-8")).hexdigest()


def auth_header(phone_id: str, key: str, method: str, path: str,
                ts: Optional[int] = None, nonce: Optional[str] = None) -> str:
    """What the Shortcut sends. Here for tests and for documenting the format."""
    ts = int(time.time()) if ts is None else ts
    nonce = secrets.token_hex(6) if nonce is None else nonce
    return f"{phone_id}.{ts}.{nonce}.{sign(key, ts, nonce, method, path)}"


def source_allowed(addr: str) -> bool:
    """LAN only: private, loopback and link-local sources (v4 or v6)."""
    try:
        ip = ipaddress.ip_address(addr.split("%")[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_loopback or ip.is_link_local


class Refused(Exception):
    """A request we answer with ``status`` and a sentence for the phone."""

    def __init__(self, status: int, message: str, problem: Optional[str] = None):
        super().__init__(message)
        self.status = status
        self.message = message
        self.problem = problem      # what Settings shows, if it differs


class _DualStackServer(ThreadingHTTPServer):
    """Listens on IPv6 *and* IPv4: ``.local`` may resolve to either on the
    phone, and an IPv4-only listener made Velocity hang whenever iOS tried the
    IPv6 address first."""
    address_family = socket.AF_INET6
    daemon_threads = True
    allow_reuse_address = True

    def server_bind(self):
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except (AttributeError, OSError):
            pass
        super().server_bind()


class _V4Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class Bridge:
    """Linked iPhones, their HTTP endpoint and its mDNS name."""

    def __init__(self, port: Optional[int] = None, state_dir=None,
                 bind_host: Optional[str] = None,
                 on_stored: Optional[Callable[[int], None]] = None,
                 machine_name: Optional[Callable[[], str]] = None):
        base = Path(state_dir) if state_dir else None
        if base:
            base.mkdir(parents=True, exist_ok=True)
        self.port = port or config.IPHONE_PORT
        self._phones_path = (base / "iphones.json") if base else config.IPHONES_PATH
        self.device_id = _device_id((base / "device-id") if base else config.DEVICE_ID_PATH)
        self._bind_host = bind_host
        # Called with the history id of a clip that came from the phone, so the
        # daemon can pass it on to synced peers (the Mac's watcher ignores our
        # own clipboard writes, so it wouldn't on its own).
        self.on_stored = on_stored
        self._machine_name = machine_name
        self._lock = threading.Lock()
        self._phones: Dict[str, dict] = self._load()
        self._replay: Dict[str, float] = {}
        self._given: Dict[str, float] = {}
        self._received: Dict[str, float] = {}
        # Computer → iPhone pings (clippy/push.py); set by the daemon.
        self.push = None
        self._server: Optional[ThreadingHTTPServer] = None
        self._zc = None
        self._info = None
        self._net = None          # sync.network_id mDNS was started on
        self._zc_lock = threading.Lock()    # held while mDNS starts, restarts or stops

    # -- linked iPhones ---------------------------------------------------
    def _load(self) -> Dict[str, dict]:
        try:
            data = json.loads(self._phones_path.read_text())
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self) -> None:
        fd = os.open(str(self._phones_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, json.dumps(self._phones, indent=2).encode("utf-8"))
        finally:
            os.close(fd)

    def machine_name(self) -> str:
        if self._machine_name:
            try:
                return self._machine_name()
            except Exception:
                pass
        return settings.get("device_name") or socket.gethostname()

    def host(self) -> str:
        return host_label(self.device_id) + ".local"

    def has_phones(self) -> bool:
        with self._lock:
            return bool(self._phones)

    def add_phone(self, name: str) -> dict:
        """Create a link for a new iPhone. Returns the phone's record plus
        ``link``: the text of the QR code its Shortcut scans."""
        name = (name or "iPhone").strip()[:60] or "iPhone"
        pid = secrets.token_hex(4)
        key = secrets.token_hex(32)
        with self._lock:
            self._phones[pid] = {"name": name, "key": key, "added": int(time.time()),
                                 "last_contact": None, "last_action": None,
                                 "last_problem": None, "last_problem_at": None}
            self._save()
        _log(f"added '{name}' ({pid})")
        return {"id": pid, "name": name, "link": self.link_text(pid)}

    def link_text(self, pid: str) -> str:
        """Everything the Shortcut needs, as compact JSON (a QR code payload).

        ``base`` is the whole address as *text*, so the Shortcut never builds
        it: inserting the number ``port`` into text formats it for the phone's
        region, and in French 47824 becomes "47 824", a URL that can't connect
        (measured on the first real iPhone). ``ip_base`` is the fallback for a
        network where .local names don't resolve."""
        with self._lock:
            phone = self._phones.get(pid)
            if phone is None:
                raise KeyError(pid)
            key = phone["key"]
        ip = lan_ip()
        return json.dumps({"clippy": 1,
                           "base": f"http://{self.host()}:{self.port}",
                           "ip_base": f"http://{ip}:{self.port}",
                           "host": self.host(), "ip": ip, "port": str(self.port),
                           "id": pid, "key": key, "name": self.machine_name()},
                          separators=(",", ":"))

    def remove_phone(self, ref: str) -> Optional[str]:
        """Forget an iPhone by id or name. Returns its name, or None."""
        ref = (ref or "").strip()
        with self._lock:
            pid = ref if ref in self._phones else next(
                (i for i, p in self._phones.items()
                 if p.get("name", "").lower() == ref.lower()), None)
            if pid is None:
                return None
            name = self._phones.pop(pid).get("name", pid)
            self._save()
        _log(f"removed '{name}' ({pid})")
        return name

    def status(self) -> dict:
        with self._lock:
            phones = [{"id": i, "name": p.get("name", i),
                       "linked": bool(p.get("last_contact")),
                       "last_contact": p.get("last_contact"),
                       "last_action": p.get("last_action"),
                       "last_problem": p.get("last_problem"),
                       "last_problem_at": p.get("last_problem_at")}
                      for i, p in self._phones.items()]
        return {"running": self._server is not None, "host": self.host(),
                "ip": lan_ip(), "port": self.port, "phones": phones}

    def _record(self, pid: Optional[str], action: Optional[str] = None,
                problem: Optional[str] = None) -> None:
        if pid is None:
            return
        with self._lock:
            phone = self._phones.get(pid)
            if phone is None:
                return
            now = int(time.time())
            if problem:
                phone["last_problem"], phone["last_problem_at"] = problem, now
            else:
                phone["last_contact"], phone["last_action"] = now, action
            try:
                self._save()
            except OSError:
                pass

    # -- auth ---------------------------------------------------------------
    def authenticate(self, header: Optional[str], method: str, path: str,
                     now: Optional[float] = None) -> str:
        """The id of the iPhone that signed this request, or raise Refused."""
        now = time.time() if now is None else now
        parts = (header or "").strip().split(".")
        if (len(parts) != 4 or not parts[1].lstrip("-").isdigit()
                or not (1 <= len(parts[2]) <= 64 and parts[2].isalnum())):
            raise Refused(401, "Clippy: this shortcut isn't linked. Run it again "
                               "and scan the code in Clippy's settings.")
        pid, ts_s, nonce, sig = parts
        with self._lock:
            phone = self._phones.get(pid)
            key = phone["key"] if phone else None
        if key is None:
            raise Refused(401, f"Clippy: this iPhone was removed from "
                               f"{self.machine_name()}. Link it again.")
        ts = int(ts_s)
        if not hmac.compare_digest(sign(key, ts, nonce, method, path), sig.lower()):
            self._record(pid, problem="wrong key (link the iPhone again)")
            raise Refused(401, f"Clippy: wrong key for {self.machine_name()}. "
                               f"Link this iPhone again.")
        skew = ts - now
        if abs(skew) > CLOCK_WINDOW:
            mins = max(1, round(abs(skew) / 60))
            why = (f"clock off by {mins} min ({'ahead' if skew > 0 else 'behind'}"
                   f"; the shortcut must send UTC unix time)")
            self._record(pid, problem=why)
            raise Refused(401, f"Clippy: the iPhone's clock is {mins} min "
                               f"{'ahead of' if skew > 0 else 'behind'} "
                               f"{self.machine_name()}.", why)
        with self._lock:
            for s in [s for s, exp in self._replay.items() if exp < now]:
                self._replay.pop(s, None)
            if sig.lower() in self._replay:
                replay = True
            else:
                replay = False
                self._replay[sig.lower()] = now + _REPLAY_KEEP
        if replay:
            self._record(pid, problem="repeated request refused")
            raise Refused(409, "Clippy: this request was already used. Try again.")
        return pid

    # -- echo -----------------------------------------------------------------
    def _note_given(self, h: Optional[str]) -> None:
        self._note(self._given, h)

    def _note_received(self, h: Optional[str]) -> None:
        self._note(self._received, h)

    def _note(self, table: Dict[str, float], h: Optional[str]) -> None:
        if not h:
            return
        now = time.time()
        with self._lock:
            for k in [k for k, t in table.items() if now - t > _GIVEN_TTL]:
                table.pop(k, None)
            table[h] = now

    def phone_has(self, h: Optional[str]) -> bool:
        """True if the iPhone sent us this clip, or just got it from us:
        no point telling it about it (clippy/push.py)."""
        if not h:
            return False
        now = time.time()
        with self._lock:
            return any(now - t.get(h, -1e18) <= _GIVEN_TTL
                       for t in (self._given, self._received))

    def is_echo(self, h: str, kind: str) -> bool:
        """True if the phone is sending back what we gave it, or what is
        already the newest clip here."""
        with self._lock:
            t = self._given.get(h)
        if t is not None and time.time() - t <= _GIVEN_TTL:
            return True
        latest = _latest_entry()
        return latest is not None and latest.hash == h and latest.kind == kind

    # -- receive ----------------------------------------------------------------
    def receive(self, pid: str, data_path: str, size: int, digest: str,
                content_type: str, filename: Optional[str]) -> str:
        """Store + inject a clip whose bytes are in ``data_path`` (consumed).
        Returns the sentence for the phone."""
        from . import clipboard
        from .capture import sniff_image_mime
        machine = self.machine_name()
        phone = self._phone_name(pid)
        ctype = (content_type or "").split(";")[0].strip().lower()
        try:
            with open(data_path, "rb") as fh:
                head = fh.read(64)
            sniffed = sniff_image_mime(head)
            text = None
            if ctype.startswith("text/") and not sniffed:
                with open(data_path, "rb") as fh:
                    text = fh.read().decode(_charset(content_type) or "utf-8", "replace")
            elif ctype in ("", "application/octet-stream",
                           "application/x-www-form-urlencoded") and not sniffed \
                    and size <= 16 * 1024 * 1024:
                # No useful label: text if it decodes as UTF-8, else a file.
                with open(data_path, "rb") as fh:
                    raw = fh.read()
                try:
                    text = raw.decode("utf-8")
                except UnicodeDecodeError:
                    text = None
                if text is not None and "\x00" in text:
                    text = None
            if text is not None:
                if not text:
                    raise Refused(400, "Clippy: the clipboard was empty. Nothing sent.")
                h = hashlib.sha256(text.encode("utf-8")).hexdigest()
                if self.is_echo(h, "text"):
                    self._note_received(h)
                    self._record(pid, "sent text (already here)")
                    return f"Already on {machine} ✓"
                eid = storage.add_text(text, "text/plain")
                clipboard.copy_text(text)
                self._record(pid, "sent text")
                self._stored(eid)
                _log(f"text from '{phone}' ({len(text)} chars) on the clipboard")
                return f"Sent to {machine} ✓"

            if ctype.startswith("image/") or sniffed:
                with open(data_path, "rb") as fh:
                    data = fh.read()
                mime = _image_mime(data, ctype, sniffed)
                if mime is None:
                    raise Refused(415, "Clippy: that image format isn't supported.",
                                  f"unreadable image ({ctype or 'no type'})")
                if self.is_echo(digest, "image"):
                    self._note_received(digest)
                    self._record(pid, "sent an image (already here)")
                    return f"Already on {machine} ✓"
                data, mime = from_heic(data, mime)
                data, mime = upright(data, mime)
                eid = storage.add_image(data, mime)
                clipboard.copy_image(data, mime)
                self._record(pid, "sent an image")
                self._stored(eid)
                _log(f"image from '{phone}' ({size} B, {mime}) on the clipboard")
                return f"Image sent to {machine} ✓"

            if self.is_echo(digest, "file"):
                self._note_received(digest)
                self._record(pid, "sent a file (already here)")
                return f"Already on {machine} ✓"
            from .sync import _name_with_ext
            name = _name_with_ext(_safe_name(filename) or "iPhone file",
                                  ctype or "application/octet-stream")
            folder = config.RECV_DIR / digest[:32]
            folder.mkdir(parents=True, exist_ok=True)
            dest = folder / name
            if dest.is_file() and dest.stat().st_size == size:
                os.unlink(data_path)
            else:
                shutil.move(data_path, dest)
            eid = storage.add_file_from_path(str(dest), name,
                                             ctype or "application/octet-stream")
            clipboard.copy_file(str(dest))
            self._record(pid, f"sent {name}")
            self._stored(eid)
            _log(f"file '{name}' from '{phone}' ({size} B) on the clipboard")
            return f"{name} sent to {machine} ✓"
        finally:
            try:
                os.unlink(data_path)
            except OSError:
                pass

    def _stored(self, eid) -> None:
        # The stored hash, not the upload's: a HEIC photo is stored converted.
        try:
            entry = storage.get(int(eid)) if eid else None
        except Exception:
            entry = None
        if entry is not None:
            self._note_received(entry.hash)
        if eid and self.on_stored is not None:
            try:
                self.on_stored(int(eid))
            except Exception:
                pass

    def _phone_name(self, pid: str) -> str:
        with self._lock:
            return self._phones.get(pid, {}).get("name", pid)

    # -- send -------------------------------------------------------------------
    def latest_for_phone(self, pid: str) -> Tuple[bytes, str, Optional[str], str]:
        """(body, content type, filename, message) of the newest clip."""
        machine = self.machine_name()
        entry = _latest_entry()
        if entry is None:
            raise Refused(404, f"Clippy: nothing copied on {machine} yet.")
        if entry.kind == "text" and entry.text:
            self._note_given(entry.hash)
            self._record(pid, "got text")
            return (entry.text.encode("utf-8"), "text/plain; charset=utf-8", None,
                    f"Copied from {machine} ✓")
        path = None
        if getattr(entry, "is_group", False):
            members = storage.group_members(entry)
            entry = members[0] if members else entry
        try:
            path = storage.paste_path(entry) if entry.kind != "image" else entry.image_path
        except Exception:
            path = entry.image_path
        if not path or not os.path.isfile(path):
            raise Refused(410, f"Clippy: the latest clip on {machine} is no longer stored.")
        size = os.path.getsize(path)
        cap = _size_cap()
        if size > cap:
            raise Refused(413, f"Clippy: the latest clip is too large "
                               f"({size // (1024 * 1024)} MiB).")
        with open(path, "rb") as fh:
            body = fh.read()
        self._note_given(entry.hash)
        name = entry.filename or os.path.basename(path)
        mime = entry.mime or "application/octet-stream"
        # A picture copied as a file (a .jpg from the file manager) goes to the
        # phone as an image, not as an attachment: on the iPhone a file pastes
        # as its name, so the photo never arrived (first real test).
        as_image = entry.kind == "image" or (
            mime.startswith("image/") and _image_mime(body, mime, None) is not None)
        if as_image and entry.kind != "image":
            mime = _image_mime(body, mime, None)
        self._record(pid, "got an image" if as_image else f"got {name}")
        return (body, mime, None if as_image else name, f"Copied from {machine} ✓")

    # -- lifecycle ------------------------------------------------------------
    def start(self) -> None:
        """Serve + publish the .local name. Idempotent."""
        if self._server is not None:
            return
        handler = _make_handler(self)
        host = self._bind_host
        try:
            if host is None:
                srv = _DualStackServer(("::", self.port), handler)
            else:
                srv = (_DualStackServer if ":" in host else _V4Server)((host, self.port), handler)
        except OSError:
            if host is not None:
                raise
            srv = _V4Server(("0.0.0.0", self.port), handler)   # no IPv6 here
        self._server = srv
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.5},
                         daemon=True).start()
        with self._zc_lock:
            self._advertise()
        _log(f"listening on port {self.port} as {self.host()}")

    def ensure_running(self) -> None:
        if self.has_phones():
            self.start()

    def stop(self) -> None:
        srv, self._server = self._server, None
        if srv is not None:
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        with self._zc_lock:
            self._close_mdns()

    # -- mDNS -----------------------------------------------------------------
    def service_info(self, ip: str):
        from zeroconf import ServiceInfo
        return ServiceInfo(
            config.IPHONE_SERVICE,
            f"{self.device_id}.{config.IPHONE_SERVICE}",
            addresses=[socket.inet_aton(ip)],     # IPv4 only, on purpose
            port=self.port,
            server=self.host() + ".",
            properties={"id": self.device_id, "name": self.machine_name()},
        )

    def _close_mdns(self) -> None:
        """Withdraw the .local name. Call with _zc_lock held."""
        zc, self._zc, self._info = self._zc, None, None
        if zc is not None:
            try:
                zc.close()     # sends the goodbye for the old address
            except Exception:
                pass

    def _advertise(self) -> None:
        """Publish the .local name. Call with _zc_lock held."""
        if self._zc is not None:
            return
        try:
            from zeroconf import Zeroconf
        except Exception:
            _log("zeroconf missing: the iPhone must use the IP address")
            return
        ip = lan_ip()
        if ip == "127.0.0.1":
            return
        from .sync import network_id
        try:
            self._net = network_id(ip)     # before Zeroconf opens its sockets
            self._zc = Zeroconf()
            self._info = self.service_info(ip)
            self._zc.register_service(self._info)
        except Exception as exc:
            _log(f"mDNS publish failed: {exc!r}")
            self._close_mdns()     # so the next refresh starts over

    def readvertise(self) -> None:
        """Republish when our address or network card changed (dock, hotspot,
        Wi-Fi), announce the name again when it didn't. A dock's card comes back
        as a new one, often with the same address: see sync.network_id.

        Blocks for up to ~2 s, so never on the GTK thread (see netwatch)."""
        with self._zc_lock:
            if self._server is None:
                return
            ip = lan_ip()
            if ip == "127.0.0.1":
                return
            from .sync import network_id
            if self._zc is not None and network_id(ip) == self._net:
                try:
                    self._zc.update_service(self._info)
                except Exception:
                    pass
                return
            # The address changed: start mDNS over, as a restart would. Updating
            # the record in place was not enough. Measured 2026-12-15: Clippy
            # started on the home Wi-Fi, the laptop then joined the iPhone's
            # hotspot, and the in-place update went out, yet the iPhone (the
            # hotspot itself) kept hanging on clippy-xxxxxx.local, so the ntfy
            # app and the shortcuts got nothing while the IP address worked. A
            # fresh Zeroconf (goodbye for the old address, then probe and
            # announce the new one) fixed it at once.
            moved = self._zc is not None
            self._close_mdns()
            self._advertise()
            if moved and self._zc is not None:
                _log(f"network changed, now {ip}: {self.host()} re-published")


# -- helpers --------------------------------------------------------------------
def _latest_entry():
    """The newest clip that may leave this computer: one copied from an app
    set to "Save, but don't sync" (exclusions.py) is skipped, so "Get from Clippy"
    gets the clip before it."""
    try:
        entries = [e for e in storage.list_entries(limit=50) if not e.local_only]
    except Exception:
        return None
    return max(entries, key=lambda e: e.created_at) if entries else None


def _size_cap() -> int:
    try:
        return min(int(settings.get("sync_max_bytes") or 0), config.SYNC_MAX_CEILING)
    except (TypeError, ValueError):
        return config.SYNC_MAX_DEFAULT


def _charset(content_type: str) -> Optional[str]:
    for part in (content_type or "").split(";")[1:]:
        k, _, v = part.strip().partition("=")
        if k.lower() == "charset" and v:
            v = v.strip('"')
            try:
                "".encode(v)
                return v
            except LookupError:
                return None
    return None


def exif_orientation(data: bytes) -> int:
    """The EXIF orientation of a JPEG (1 = upright), read from its APP1
    segment without decoding the picture. 1 when there is none."""
    import struct
    if data[:2] != b"\xff\xd8":
        return 1
    i = 2
    while i + 4 <= len(data) and data[i] == 0xFF:
        marker, seglen = data[i + 1], struct.unpack(">H", data[i + 2:i + 4])[0]
        if marker == 0xDA:          # start of scan: no more headers
            break
        seg = data[i + 4:i + 2 + seglen]
        if marker == 0xE1 and seg[:6] == b"Exif\x00\x00":
            t = seg[6:]
            end = {b"MM": ">", b"II": "<"}.get(t[:2])
            if end is None or len(t) < 8:
                return 1
            off = struct.unpack(end + "I", t[4:8])[0]
            if off + 2 > len(t):
                return 1
            for k in range(struct.unpack(end + "H", t[off:off + 2])[0]):
                e = off + 2 + 12 * k
                if e + 12 > len(t):
                    break
                if struct.unpack(end + "H", t[e:e + 2])[0] == 0x0112:
                    v = struct.unpack(end + "H", t[e + 8:e + 10])[0]
                    return v if 1 <= v <= 8 else 1
            return 1
        i += 2 + seglen
    return 1


HEIC_MIMES = ("image/heic", "image/heif", "image/heic-sequence",
              "image/heif-sequence")
_PNG_MAX = 8 * 1024 * 1024   # bigger than this as PNG: it's a photo, use JPEG
_PHOTO_HEIC = 1536 * 1024     # a HEIC bigger than this is a camera photo


def _heic_decoder() -> Optional[list]:
    """The command that turns a HEIC file into PNG/JPEG: libheif's tool on
    Linux (heif-dec, called heif-convert before libheif 1.17), sips on macOS."""
    for name in ("heif-dec", "heif-convert"):
        path = shutil.which(name)
        if path:
            return [path]
    if sys.platform == "darwin" and shutil.which("sips"):
        return ["sips"]
    return None


def from_heic(data: bytes, mime: str) -> tuple:
    """A HEIC/HEIF image turned into PNG (or JPEG for a big photo).

    iOS keeps edited and cropped screenshots as HEIC, and many Linux apps
    (the Claude app among them) can't paste it: seen on the first real test.
    PNG keeps a screenshot's text sharp; when the PNG passes 8 MiB the image
    is a photo and becomes a JPEG at quality 92 instead. The decoder applies
    the HEIC's own rotation. On any failure the HEIC is kept as it came."""
    if mime not in HEIC_MIMES:
        return data, mime
    cmd = _heic_decoder()
    if cmd is None:
        _log("a HEIC image arrived but no decoder is installed (libheif)")
        return data, mime
    import subprocess
    import tempfile
    with tempfile.TemporaryDirectory(prefix="clippy-heic-") as tmp:
        src = os.path.join(tmp, "in.heic")
        with open(src, "wb") as fh:
            fh.write(data)

        def run(ext: str) -> Optional[bytes]:
            out = os.path.join(tmp, "out." + ext)
            if cmd[0].endswith("sips"):
                args = cmd + ["-s", "format", "jpeg" if ext == "jpg" else "png",
                              src, "--out", out]
            else:
                args = cmd + (["-q", "92"] if ext == "jpg" else []) + [src, out]
            try:
                subprocess.run(args, stdout=subprocess.DEVNULL,
                               stderr=subprocess.DEVNULL, timeout=60, check=True)
            except (OSError, subprocess.SubprocessError):
                return None
            # heif-dec writes out-1.png, out-2.png… for a HEIC with several
            # images; the first one is the picture.
            for cand in (out, os.path.join(tmp, f"out-1.{ext}")):
                if os.path.isfile(cand):
                    with open(cand, "rb") as fh:
                        return fh.read()
            return None

        # A HEIC over 1.5 MiB is a camera photo: straight to JPEG (a 24 MP
        # photo took 5.5 s through PNG first, 2 s directly).
        png = run("png") if len(data) <= _PHOTO_HEIC else None
        if png and len(png) <= _PNG_MAX:
            return png, "image/png"
        jpg = run("jpg")
        if jpg:
            return jpg, "image/jpeg"
        if png:
            return png, "image/png"
    _log("couldn't convert a HEIC image; kept as HEIC")
    return data, mime


def upright(data: bytes, mime: str) -> tuple:
    """A JPEG turned the way its EXIF tag says, re-saved without the tag.

    iPhone photos are stored sideways plus "orientation 6"; many Linux apps
    ignore the tag and paste the photo lying down. Upright photos (most of
    them, and every screenshot) come back unchanged, byte for byte. The
    re-saved copy drops the EXIF block, so the location of the photo doesn't
    travel with it either. On any decoding error the original is kept."""
    if mime != "image/jpeg" or exif_orientation(data) == 1:
        return data, mime
    try:
        import gi
        gi.require_version("GdkPixbuf", "2.0")
        from gi.repository import GdkPixbuf
        loader = GdkPixbuf.PixbufLoader.new_with_type("jpeg")
        loader.write(data)
        loader.close()
        pb = loader.get_pixbuf()
        pb = pb.apply_embedded_orientation() or pb
        ok, out = pb.save_to_bufferv("jpeg", ["quality"], ["92"])
        return (bytes(out), mime) if ok and out else (data, mime)
    except Exception as exc:  # keep the photo, even sideways
        _log(f"couldn't turn the photo upright: {exc}")
        return data, mime


def _image_mime(data: bytes, ctype: str, sniffed: Optional[str]) -> Optional[str]:
    """Trust the bytes over the label; keep a label we have no magic for."""
    from .capture import _looks_like_image, sniff_image_mime
    if ctype.startswith("image/") and _looks_like_image(data, ctype):
        return ctype
    return sniff_image_mime(data) or sniffed


def _safe_name(name: Optional[str]) -> Optional[str]:
    if not name:
        return None
    name = os.path.basename(unquote(name).replace("\\", "/")).strip()
    if name in ("", ".", "..") or "/" in name:
        return None
    return name[:200]


def _filename_from(headers) -> Optional[str]:
    explicit = headers.get("X-Clippy-Name")
    if explicit:
        return explicit
    disp = headers.get("Content-Disposition") or ""
    for part in disp.split(";"):
        k, _, v = part.strip().partition("=")
        if k.lower() in ("filename", "filename*") and v:
            v = v.strip('"')
            if "''" in v:
                v = v.split("''", 1)[1]
            return v
    return None


def _make_handler(bridge: Bridge):
    class Handler(BaseHTTPRequestHandler):
        server_version = "Clippy"
        sys_version = ""
        protocol_version = "HTTP/1.1"
        timeout = 120

        def log_message(self, fmt, *args):   # no stderr chatter per request
            pass

        def _reply(self, status: int, body: bytes, ctype: str = "text/plain; charset=utf-8",
                   message: Optional[str] = None, filename: Optional[str] = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if message:
                # Header values are latin-1; keep the banner text readable there.
                self.send_header("X-Clippy-Message",
                                 message.encode("ascii", "ignore").decode().strip())
            if filename:
                self.send_header("Content-Disposition",
                                 f"attachment; filename*=UTF-8''"
                                 f"{_quote(filename)}")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _say(self, status: int, text: str):
            self._reply(status, (text + "\n").encode("utf-8"), message=text)

        def _note(self, pid: str, what: str, status: int, detail: str):
            """One line per Get/Send from a shortcut, with Clippy's answer.
            iOS blocks an automation for a while after a run fails; this line
            says whether the run reached Clippy, when, and what it got."""
            ms = int((time.monotonic() - self._t0) * 1000)
            _log(f"'{bridge._phone_name(pid)}' {what}: {status} {detail} ({ms} ms)")

        def _guard(self) -> Optional[str]:
            """Common checks; returns the phone id or answers and returns None."""
            if not source_allowed(self.client_address[0]):
                _log(f"refused {self.client_address[0]}: not a local address")
                self._say(403, "Clippy: only devices on your local network can connect.")
                return None
            path = self.path.split("?", 1)[0]
            try:
                return bridge.authenticate(self.headers.get("X-Clippy-Auth"),
                                           self.command, path)
            except Refused as r:
                _log(f"refused {self.command} {path} from {self.client_address[0]}: "
                     f"{r.problem or r.message}")
                self._say(r.status, r.message)
                return None

        def do_GET(self):
            path = self.path.split("?", 1)[0]
            if path == API + "/time":
                # Unauthenticated on purpose: it says nothing secret, and the
                # signature it feeds still needs the key. LAN only, like the rest.
                if not source_allowed(self.client_address[0]):
                    self._say(403, "Clippy: only devices on your local network can connect.")
                    return
                self._reply(200, str(int(time.time())).encode())
                return
            if path not in (API + "/hello", API + "/clip"):
                # The built-in ntfy server (clippy/push.py): only while it's on.
                if bridge.push is not None and not path.startswith(API + "/"):
                    if not source_allowed(self.client_address[0]):
                        self._say(403, "Clippy: only devices on your local network can connect.")
                        return
                    query = self.path.split("?", 1)[1] if "?" in self.path else ""
                    got = bridge.push.serve(path, query)
                    if got is not None:
                        # One line per ntfy app request: the only way to tell
                        # "push never woke the app" from "it couldn't reach us".
                        n = got[1].count(b"\n") if path.endswith("/json") else 0
                        _log(f"ntfy app {path.rsplit('/', 1)[-1]} from "
                             f"{self.client_address[0]}: {n} message(s)")
                        self._reply(*got)
                        return
                self._say(404, "Clippy: unknown request. Update the shortcut.")
                return
            self._t0 = time.monotonic()
            pid = self._guard()
            if pid is None:
                return
            if path == API + "/hello":
                bridge._record(pid, "linked")
                _log(f"'{bridge._phone_name(pid)}' linked")
                self._say(200, f"Linked to {bridge.machine_name()} ✓")
                return
            try:
                body, ctype, name, msg = bridge.latest_for_phone(pid)
            except Refused as r:
                bridge._record(pid, problem=r.problem or r.message)
                self._say(r.status, r.message)
                self._note(pid, "get", r.status, r.message)
                return
            self._reply(200, body, ctype, message=msg, filename=name)
            self._note(pid, "get", 200, f"{(ctype or '').split(';')[0]}, {len(body)} B")

        def do_POST(self):
            path = self.path.split("?", 1)[0]
            if path != API + "/clip":
                self._say(404, "Clippy: unknown request. Update the shortcut.")
                return
            self._t0 = time.monotonic()
            pid = self._guard()
            if pid is None:
                return
            try:
                length = int(self.headers.get("Content-Length") or "-1")
            except ValueError:
                length = -1
            if length < 0:
                self._say(411, "Clippy: the request had no length. Update the shortcut.")
                return
            cap = _size_cap()
            if length > cap:
                msg = f"Clippy: too large ({length // (1024 * 1024)} MiB, the limit is " \
                      f"{cap // (1024 * 1024)} MiB)."
                bridge._record(pid, problem=msg)
                self.close_connection = True
                self._say(413, msg)
                self._note(pid, "send", 413, msg)
                return
            fd, tmp = tempfile.mkstemp(prefix="clippy-iphone-")
            hasher, got = hashlib.sha256(), 0
            try:
                with os.fdopen(fd, "wb") as out:
                    while got < length:
                        chunk = self.rfile.read(min(_READ_CHUNK, length - got))
                        if not chunk:
                            break
                        out.write(chunk)
                        hasher.update(chunk)
                        got += len(chunk)
            except OSError:
                got = -1
            if got != length:
                _safe_unlink(tmp)
                bridge._record(pid, problem="upload cut off")
                self._note(pid, "send", 0, f"upload cut off ({got} of {length} B)")
                return
            if length == 0:
                _safe_unlink(tmp)
                self._say(400, "Clippy: the clipboard was empty. Nothing sent.")
                self._note(pid, "send", 400, "empty")
                return
            try:
                msg = bridge.receive(pid, tmp, length, hasher.hexdigest(),
                                     self.headers.get("Content-Type") or "",
                                     _filename_from(self.headers))
            except Refused as r:
                bridge._record(pid, problem=r.problem or r.message)
                self._say(r.status, r.message)
                self._note(pid, "send", r.status, r.message)
                return
            except Exception as exc:
                _log(f"receive failed: {exc!r}")
                bridge._record(pid, problem=f"error on this computer: {exc}")
                self._say(500, f"Clippy: something failed on {bridge.machine_name()}. "
                               f"See its sync log.")
                return
            finally:
                _safe_unlink(tmp)
            self._say(200, msg)
            self._note(pid, "send", 200, msg)

    return Handler


def _quote(name: str) -> str:
    from urllib.parse import quote
    return quote(name, safe="")


def _safe_unlink(p: str) -> None:
    try:
        os.unlink(p)
    except OSError:
        pass


def link_url(link: str) -> str:
    """The link code as a shortcuts:// address: scanned with the Camera, it
    opens Shortcuts and runs Clippy Link with ``link`` as input, so a user who
    skips "run Clippy Link" still links. Clippy Link (since 2026-12-09) cuts
    everything up to ``text=`` and URL-decodes the rest, so the same code also
    works when scanned from inside the shortcut."""
    from urllib.parse import quote
    return ("shortcuts://run-shortcut?name=Clippy%20Link&input=text&text="
            + quote(link, safe=""))


def print_qr(text: str, out=sys.stdout) -> bool:
    """Draw ``text`` as a QR code in the terminal, if qrencode is installed."""
    exe = shutil.which("qrencode")
    if not exe:
        return False
    import subprocess
    try:
        p = subprocess.run([exe, "-t", "ANSIUTF8", "-m", "2", text],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return False
    if p.returncode != 0:
        return False
    out.write(p.stdout)
    return True
