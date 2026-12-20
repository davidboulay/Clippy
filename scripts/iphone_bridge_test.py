#!/usr/bin/env python3
"""Self-test for the iPhone bridge (clippy/iphone.py).

Plays the iOS Shortcut with plain HTTP requests against a real Bridge:
  1. linking: the QR payload, the .local name, the 0600 phone list;
  2. auth: good signature, wrong key, clock off, replayed request, no header,
     removed phone -- each refused with a sentence the phone can show, and the
     problem recorded for `clippy iphone list`;
  3. text, image (labelled and unlabelled) and file uploads land in history and
     on the clipboard, and are handed to sync (on_stored);
  4. echo: a repeat, and what "Get from Clippy" just returned, are dropped;
  5. GET /clip returns the newest clip; size cap; LAN-only sources;
  6. the listener answers on IPv4 and, where the host has it, IPv6.

Run:  PYTHONPATH=. python3 scripts/iphone_bridge_test.py
Needs: python3-zeroconf (only for the mDNS record check)
"""
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request

_TMP_XDG = tempfile.mkdtemp(prefix="clippy-iphone-test-")
for _var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR"):
    os.environ[_var] = os.path.join(_TMP_XDG, _var.lower())
    os.makedirs(os.environ[_var], exist_ok=True)

sys.path.insert(0, ".")
import pathlib                      # noqa: E402

from clippy import config, iphone, settings, storage, sync   # noqa: E402
import clippy.clipboard as cb       # noqa: E402

sync._SYNC_LOG = pathlib.Path(tempfile.mkdtemp()) / "sync.log"

copied = []
cb.copy_text = lambda text: copied.append(("text", text))
cb.copy_image = lambda data, mime: copied.append(("image", mime))
cb.copy_file = lambda path: copied.append(("file", path))

stored_ids = []
PORT = 48071
B = iphone.Bridge(port=PORT, state_dir=tempfile.mkdtemp(),
                  on_stored=stored_ids.append, machine_name=lambda: "XPS")
fails = 0


def check(cond, label):
    global fails
    print(("ok   " if cond else "FAIL ") + label)
    if not cond:
        fails += 1


def req(method, path, body=None, headers=None, host="127.0.0.1", auth=None, ts=None):
    """(status, text body or bytes, headers)."""
    url = f"http://{host}:{PORT}{iphone.API}{path}"
    h = dict(headers or {})
    if auth is not None:
        pid, key = auth
        h["X-Clippy-Auth"] = iphone.auth_header(pid, key, method,
                                                iphone.API + path, ts=ts)
    r = urllib.request.Request(url, data=body, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            data = resp.read()
            status, hdrs = resp.status, resp.headers
    except urllib.error.HTTPError as e:
        data, status, hdrs = e.read(), e.code, e.headers
    ctype = hdrs.get("Content-Type", "")
    return status, (data.decode() if ctype.startswith("text/") else data), hdrs


# --- 0. the shared shortcuts shown in Settings → iPhone -----------------------
import re as _re   # noqa: E402
names = [n for n, _u in iphone.SHORTCUTS]
check(names == ["Clippy Sign", "Clippy Link", "Send to Clippy", "Get from Clippy",
                "Automatic send with the Clip app", "Automatic receive from Clippy"],
      "the six shared shortcuts, in install order")
check(all(_re.fullmatch(r"https://www\.icloud\.com/shortcuts/[0-9a-f]{32}", u)
          for _n, u in iphone.SHORTCUTS),
      "every shortcut link is a real iCloud link (no placeholder)")

# --- 1. linking ------------------------------------------------------------
rec = B.add_phone("David's iPhone")
pid = rec["id"]
import json  # noqa: E402
link = json.loads(rec["link"])
key = link["key"]
# The QR code holds a shortcuts:// address; Clippy Link's Replace Text
# (regex ^.*?[?&]text=) and URL Decode must give the link back, and must
# leave plain link text (scanned from an older code) unchanged.
import re as _re  # noqa: E402
from urllib.parse import unquote as _unq  # noqa: E402
from clippy.iphone import link_url  # noqa: E402
_u = link_url(rec["link"])
check(_u.startswith("shortcuts://run-shortcut?name=Clippy%20Link&input=text&text="), "link url scheme")
check(_unq(_re.sub(r"^.*?[?&]text=", "", _u)) == rec["link"], "link url round-trips through the shortcut's steps")
check(_unq(_re.sub(r"^.*?[?&]text=", "", rec["link"])) == rec["link"], "plain link text passes through unchanged")
check(link["host"] == B.host() and link["host"].startswith("clippy-")
      and len(link["host"]) == len("clippy-123456.local"), f"link host {link['host']}")
check(link["base"] == f"http://{B.host()}:{PORT}" and link["port"] == str(PORT),
      "link carries the whole address as text (no locale-formatted port)")
check(link["id"] == pid and len(key) == 64
      and link["name"] == "XPS", "link carries port, id, 32-byte key, machine name")
mode = os.stat(B._phones_path).st_mode & 0o777
check(mode == 0o600, f"iphones.json is 0600 (got {oct(mode)})")
try:
    info = B.service_info("192.168.1.17")
    check(info.server == B.host() + "." and info.port == PORT
          and info.addresses == [bytes([192, 168, 1, 17])],
          "mDNS record: own .local name, IPv4 only")
except ImportError:
    print("skip mDNS record (zeroconf missing)")

B.start()
time.sleep(0.2)

# --- 1b. server time for the Shortcut's signature ---------------------------------
st, txt, _ = req("GET", "/time")
check(st == 200 and abs(int(txt) - time.time()) <= 2, f"GET /time without auth -> {txt!r}")
st, txt, _ = req("GET", "/hello", auth=(pid, key), ts=int(txt))
check(st == 200, "a request signed with the server's time is accepted")

# --- 2. auth -------------------------------------------------------------------
st, txt, _ = req("GET", "/hello", auth=(pid, key))
check(st == 200 and "Linked to XPS" in txt, f"hello -> {st} {txt.strip()}")
check(B.status()["phones"][0]["linked"], "phone shows as linked")

st, txt, _ = req("GET", "/hello", auth=(pid, "0" * 64))
check(st == 401 and "wrong key" in txt, f"wrong key -> {st} {txt.strip()}")
st, txt, _ = req("GET", "/hello", auth=(pid, key), ts=int(time.time()) - 600)
check(st == 401 and "10 min behind" in txt, f"clock off -> {st} {txt.strip()}")
check("clock off by 10 min" in (B.status()["phones"][0]["last_problem"] or ""),
      "clock problem recorded for Settings")
hdr = {"X-Clippy-Auth": iphone.auth_header(pid, key, "GET", iphone.API + "/hello")}
st1, _, _ = req("GET", "/hello", headers=hdr)
st2, txt, _ = req("GET", "/hello", headers=hdr)
check(st1 == 200 and st2 == 409, f"replayed header refused ({st1}, {st2})")
st, txt, _ = req("GET", "/hello")
check(st == 401 and "isn't linked" in txt, f"no header -> {st}")
st, txt, _ = req("GET", "/nope", auth=(pid, key))
check(st == 404, f"unknown path -> {st}")
check(B.authenticate(iphone.auth_header(pid, key, "POST", "/x"), "POST", "/x") == pid,
      "signature covers method and path")
try:
    B.authenticate(iphone.auth_header(pid, key, "GET", "/x"), "POST", "/x")
    check(False, "GET signature reused for POST is refused")
except iphone.Refused:
    check(True, "GET signature reused for POST is refused")

# --- 3. uploads ------------------------------------------------------------------
st, txt, _ = req("POST", "/clip", "hello from the iPhone ✨".encode(),
                 {"Content-Type": "text/plain; charset=utf-8"}, auth=(pid, key))
check(st == 200 and "Sent to XPS" in txt, f"text -> {st} {txt.strip()}")
check(copied[-1] == ("text", "hello from the iPhone ✨"), "text on the clipboard")
latest = iphone._latest_entry()
check(latest.kind == "text" and latest.text == "hello from the iPhone ✨", "text in history")
check(stored_ids and stored_ids[-1] == latest.id, "handed to sync (on_stored)")

st, txt, _ = req("POST", "/clip", "hello from the iPhone ✨".encode(),
                 {"Content-Type": "text/plain"}, auth=(pid, key))
check(st == 200 and "Already on XPS" in txt, f"repeat -> {txt.strip()}")

PNG = (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00\x00\x00\x01" * 2
       + b"\x08\x02\x00\x00\x00" + b"\x90wS\xde" + b"\x00" * 32)
st, txt, _ = req("POST", "/clip", PNG, {"Content-Type": "image/png"}, auth=(pid, key))
check(st == 200 and "Image sent" in txt and copied[-1] == ("image", "image/png"),
      f"labelled image -> {txt.strip()}")
PNG2 = PNG + b"\x01"
st, txt, _ = req("POST", "/clip", PNG2, {"Content-Type": "application/octet-stream"},
                 auth=(pid, key))
check(st == 200 and "Image sent" in txt and iphone._latest_entry().kind == "image",
      f"unlabelled image detected from its bytes -> {txt.strip()}")

# An iPhone photo: stored sideways (40x20) with EXIF orientation 6. It must
# land upright (20x40), without its EXIF block; an upright one is untouched.
try:
    import gi
    gi.require_version("GdkPixbuf", "2.0")
    from gi.repository import GdkPixbuf
    pb = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 40, 20)
    pb.fill(0x3366ccff)
    jpg = bytes(pb.save_to_bufferv("jpeg", [], [])[1])
    tiff = (b"MM\x00*\x00\x00\x00\x08" + b"\x00\x01"
            + b"\x01\x12\x00\x03\x00\x00\x00\x01\x00\x06\x00\x00" + b"\x00\x00\x00\x00")
    app1 = b"Exif\x00\x00" + tiff
    SIDEWAYS = jpg[:2] + b"\xff\xe1" + (len(app1) + 2).to_bytes(2, "big") + app1 + jpg[2:]
except (ImportError, ValueError):
    SIDEWAYS = None
if SIDEWAYS:
    check(iphone.exif_orientation(SIDEWAYS) == 6 and iphone.exif_orientation(jpg) == 1,
          "EXIF orientation read from a JPEG (6 = sideways, none = 1)")
    got = []
    cb.copy_image = lambda data, mime: (got.append(data), copied.append(("image", mime)))
    st, txt, _ = req("POST", "/clip", SIDEWAYS, {"Content-Type": "image/jpeg"},
                     auth=(pid, key))
    L = GdkPixbuf.PixbufLoader()
    L.write(got[-1] if got else b"")
    L.close()
    out = L.get_pixbuf()
    check(st == 200 and out and (out.get_width(), out.get_height()) == (20, 40)
          and iphone.exif_orientation(got[-1]) == 1,
          f"sideways iPhone photo stored upright -> {out and (out.get_width(), out.get_height())}")
    check(iphone.upright(jpg, "image/jpeg")[0] is jpg
          and iphone.upright(PNG, "image/png")[0] is PNG,
          "upright photos and PNGs are kept byte for byte")
else:
    print("skip: GdkPixbuf not available, orientation not tested")

# A HEIC (iOS keeps edited screenshots as HEIC) lands as PNG: many Linux apps
# can't paste HEIC. Needs libheif's heif-enc to make one, else skipped.
import shutil as _sh, subprocess as _sp, tempfile as _tf   # noqa: E402
if _sh.which("heif-enc") and iphone._heic_decoder() and SIDEWAYS:
    tmp = _tf.mkdtemp()
    src_jpg, heic = os.path.join(tmp, "s.jpg"), os.path.join(tmp, "s.heic")
    pb64 = GdkPixbuf.Pixbuf.new(GdkPixbuf.Colorspace.RGB, False, 8, 64, 64)
    pb64.fill(0xcc3366ff)
    pb64.savev(src_jpg, "jpeg", [], [])
    _sp.run(["heif-enc", src_jpg, "-o", heic], stdout=_sp.DEVNULL,
            stderr=_sp.DEVNULL, check=True)
    got = []
    cb.copy_image = lambda data, mime: (got.append((data, mime)), copied.append(("image", mime)))
    st, txt, _ = req("POST", "/clip", open(heic, "rb").read(),
                     {"Content-Type": "image/heic"}, auth=(pid, key))
    check(st == 200 and got and got[-1][1] == "image/png"
          and got[-1][0][:8] == b"\x89PNG\r\n\x1a\n",
          f"HEIC screenshot lands as PNG -> {got and got[-1][1]}")
    check(iphone.from_heic(PNG, "image/png")[0] is PNG,
          "non-HEIC images are untouched by the HEIC step")
else:
    print("skip: libheif tools not installed, HEIC not tested")

BIN = bytes(range(256)) * 4
st, txt, _ = req("POST", "/clip", BIN, {"Content-Type": "application/zip",
                                        "X-Clippy-Name": "notes.zip"}, auth=(pid, key))
dest = config.RECV_DIR / __import__("hashlib").sha256(BIN).hexdigest()[:32] / "notes.zip"
check(st == 200 and "notes.zip sent" in txt and dest.is_file()
      and copied[-1] == ("file", str(dest)), f"file -> {txt.strip()}")
st, txt, _ = req("POST", "/clip", BIN, {"Content-Type": "application/zip",
                                        "X-Clippy-Name": "../../evil"}, auth=(pid, key))
check(st == 200 and not (config.RECV_DIR.parent / "evil").exists(),
      "file name can't climb out of received/")

# --- 4. echo of "Get from Clippy" ------------------------------------------------
storage.add_text("copied on Linux", "text/plain")
st, body, hdrs = req("GET", "/clip", auth=(pid, key))
check(st == 200 and body == "copied on Linux"
      and "Copied from XPS" in hdrs.get("X-Clippy-Message", ""), f"GET clip -> {body!r}")
time.sleep(0.01)
storage.add_text("something newer", "text/plain")
before = len(copied)
st, txt, _ = req("POST", "/clip", b"copied on Linux", {"Content-Type": "text/plain"},
                 auth=(pid, key))
check("Already on XPS" in txt and len(copied) == before,
      "what the phone just got is not sent back (echo)")

# A picture copied as a *file* (a .jpg from the file manager) reaches the phone
# as an image, without an attachment name; on the iPhone a file pastes as its
# name. Any other file keeps its name.
import tempfile   # noqa: E402
pic = os.path.join(tempfile.mkdtemp(), "wallpaper.png")
with open(pic, "wb") as fh:
    fh.write(PNG)
time.sleep(0.01)
storage.add_file_from_path(pic, "wallpaper.png", "image/png")
st, body, hdrs = req("GET", "/clip", auth=(pid, key))
check(st == 200 and body == PNG and hdrs.get("Content-Type") == "image/png"
      and not hdrs.get("Content-Disposition"),
      f"an image copied as a file goes to the phone as an image "
      f"({hdrs.get('Content-Type')}, disposition={hdrs.get('Content-Disposition')})")
time.sleep(0.01)
storage.add_file_from_path(str(dest), "notes.zip", "application/zip")
st, body, hdrs = req("GET", "/clip", auth=(pid, key))
check(st == 200 and "notes.zip" in (hdrs.get("Content-Disposition") or ""),
      "any other file keeps its name")

# --- 5. limits ---------------------------------------------------------------------
settings.set_value("sync_max_bytes", 1000)
st, txt, _ = req("POST", "/clip", b"x" * 5000, {"Content-Type": "text/plain"},
                 auth=(pid, key))
check(st == 413 and "too large" in txt, f"over the cap -> {st}")
settings.set_value("sync_max_bytes", config.SYNC_MAX_DEFAULT)
st, txt, _ = req("POST", "/clip", b"", {"Content-Type": "text/plain"}, auth=(pid, key))
check(st == 400 and "empty" in txt, f"empty -> {st}")

# Every Get and Send from a shortcut leaves one log line with Clippy's answer.
time.sleep(0.2)
logtxt = sync._SYNC_LOG.read_text()
check(_re.search(r"' get: 200 \S+, \d+ B \(\d+ ms\)", logtxt) is not None,
      "a Get is logged with its answer and duration")
check(_re.search(r"' send: 200 .+ \(\d+ ms\)", logtxt) is not None, "a Send is logged")
check(_re.search(r"' send: 413 Clippy: too large", logtxt) is not None,
      "a refused Send is logged")
check("' send: 400 empty" in logtxt, "an empty Send is logged")

for addr, ok in (("192.168.1.5", True), ("10.1.2.3", True), ("172.20.10.3", True),
                 ("127.0.0.1", True), ("::1", True), ("::ffff:192.168.1.9", True),
                 ("fe80::1%en0", True), ("fd12::1", True),
                 ("8.8.8.8", False), ("2001:4860::8888", False), ("::ffff:1.1.1.1", False)):
    check(iphone.source_allowed(addr) is ok, f"source {addr} allowed={ok}")

# --- 6. IPv6 -------------------------------------------------------------------------
try:
    st, txt, _ = req("GET", "/hello", host="[::1]", auth=(pid, key))
    check(st == 200, "answers on IPv6 (::1) too")
except urllib.error.URLError as exc:
    print(f"skip IPv6 ({exc.reason})")

# --- through the daemon's IPC socket, as `clippy iphone` uses it -------------------
from clippy import daemon, ipc   # noqa: E402
srv = ipc.Server(handler=lambda c: None, query=daemon._sync_query(None, B))
srv.start()
reply = ipc.send("iphone-list")
check(reply is not None and json.loads(reply)["phones"][0]["id"] == pid,
      f"`clippy iphone list` reaches the bridge over IPC ({(reply or '')[:40]})")
reply = ipc.send(f"iphone-link {pid}")
check(reply is not None and json.loads(reply)["link"].startswith('{"clippy":1'),
      "`clippy iphone link` over IPC")
srv.stop()

# --- removal -------------------------------------------------------------------------
check(B.remove_phone("david's iphone") == "David's iPhone", "remove by name")
st, txt, _ = req("GET", "/hello", auth=(pid, key))
check(st == 401 and "removed" in txt, f"removed phone -> {txt.strip()}")

# --- the "shortcuts changed" notice: for people who update, never a new install ------
REV = iphone.SHORTCUTS_REV
check(iphone.shortcuts_notice(None, False) == (False, REV),
      "new install, no iPhone linked: no notice, marked as current")
check(iphone.shortcuts_notice(REV, True) == (False, None),
      "new install after linking its first iPhone: still no notice")
check(iphone.shortcuts_notice(None, True) == (True, None),
      "an iPhone linked before this version: notice")
check(iphone.shortcuts_notice(REV - 1, True) == (True, None),
      "an older revision read: notice for the newer one")
check(iphone.shortcuts_notice(REV, False) == (False, None), "closed: stays closed")
check(all(0 <= i < len(iphone.SHORTCUTS) for i in iphone.SHORTCUTS_RENEWED),
      "the renewed shortcuts exist")

B.stop()
print("\nALL OK" if not fails else f"\n{fails} FAILED")
raise SystemExit(1 if fails else 0)
