#!/usr/bin/env python3
"""Self-test for clippy LAN sync *delivery hardening*.

Proves the retry / try-both-addresses behaviour added to fight intermittent,
silently-dropped clips:
  1. delivery falls back to the stored address when the (first) mDNS address is
     unreachable — a stale mDNS record or dual-homed peer no longer loses the clip;
  2. the hash is marked 'seen' only after a send *succeeds*, so a totally failed
     send doesn't suppress a later re-copy of the same content;
  3. every delivery is logged, the first-attempt success included — the log used
     to stay silent unless a send retried or fell back, so an idle sync was
     indistinguishable from a broken one.

Run:  PYTHONPATH=. python3 scripts/sync_delivery_test.py
Needs: python3-nacl + python3-zeroconf
"""
import hashlib
import pathlib
import sys
import tempfile
import time

# Run against throwaway XDG dirs, never the real history, received/ files or
# settings: a received file would otherwise land in the real received/ folder.
import os as _os  # noqa: E402
import tempfile as _tempfile  # noqa: E402
_TMP_XDG = _tempfile.mkdtemp(prefix="clippy-sync-test-")
for _var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR"):
    _os.environ[_var] = _os.path.join(_TMP_XDG, _var.lower())
    _os.makedirs(_os.environ[_var], exist_ok=True)

sys.path.insert(0, ".")
from clippy import sync          # noqa: E402
import clippy.storage as st      # noqa: E402
import clippy.clipboard as cb    # noqa: E402

if not sync.sync_available():
    print("FAIL: pynacl/zeroconf not installed")
    raise SystemExit(1)

# Assert on what gets logged — and keep this run out of the real sync.log.
sync._SYNC_LOG = pathlib.Path(tempfile.mkdtemp()) / "sync.log"


def _log_lines():
    try:
        return sync._SYNC_LOG.read_text().splitlines()
    except OSError:
        return []

A = sync.SyncEngine(port=48051, state_dir=tempfile.mkdtemp())
B = sync.SyncEngine(port=48052, state_dir=tempfile.mkdtemp())
A.start(); B.start()

# Pair them (inject addr in case mDNS is blocked on the CI runner).
B._peers_online.setdefault(A.device_id, ("127.0.0.1", 48051, "A"))
code = A.enter_pairing()
assert B.join_pairing(code).get("ok"), "pairing failed"
print("1. paired A<->B")

got = []
st.add_text = lambda text, mime="text/plain", html=None: got.append(text) or 1
cb.copy_text = lambda text: got.append("COPY:" + text)
cb.copy_html = lambda html: got.append("COPYHTML")

# A fires its received-clip hook (macOS wires this to the copy sound, since its
# changeCount watcher is suppressed for our own writes).
received = []
A._on_received = lambda: received.append(1)

# --- 2. candidate-address ordering (mDNS first, then stored addr, de-duped) --
B._peers_online[A.device_id] = ("127.0.0.1", 48051, "A")
B.trusted[A.device_id]["addr"] = "10.0.0.9"
assert B._peer_addrs(A.device_id, B.trusted[A.device_id]) == \
    [("127.0.0.1", 48051), ("10.0.0.9", sync.config.SYNC_PORT)], "candidate order/dedup wrong"
print("2. _peer_addrs yields live mDNS addr first, stored addr as fallback")

# --- 3. delivery retries across addresses: first (bad) fails, second lands ---
peer = B.trusted[A.device_id]
_TXT = "fallback works ✨"
import json
env = {"v": 1, "origin": B.device_id, "ts": 0, "hash":
       hashlib.sha256(_TXT.encode()).hexdigest(), "kind": "text",
       "mime": "text/plain", "text": _TXT}
payload = json.dumps(env).encode()
B._deliver_text([("127.0.0.1", 9), ("127.0.0.1", 48051)], peer, env["hash"], payload)
time.sleep(0.5)
assert "COPY:" + _TXT in got, f"fallback delivery failed: {got}"
assert B._seen_has(env["hash"]), "hash should be 'seen' after a successful send"
assert received, "the _on_received hook should fire for a received clip"
print("3. delivered via the 2nd address after the 1st refused; seen + hook fired")

# --- 4. total failure leaves the hash un-seen (a later re-copy can retry) ----
_T2 = "this never arrives"
h2 = hashlib.sha256(_T2.encode()).hexdigest()
env2 = dict(env, text=_T2, hash=h2)
B._deliver_text([("127.0.0.1", 9)], peer, h2, json.dumps(env2).encode())  # only-bad addr
assert not B._seen_has(h2), "a fully-failed send must NOT mark the hash seen"
print("4. fully-failed send left the hash un-seen (a later re-copy will retry)")

# --- 5. 'seen' expires after the TTL so a deliberate re-copy re-syncs ---------
hx = hashlib.sha256(b"re-copy me later").hexdigest()
B._seen_add(hx)
assert B._seen_has(hx), "freshly-added hash should be seen (echo suppression)"
B._seen[hx] = time.time() - sync._SEEN_TTL - 1          # backdate past the TTL
assert not B._seen_has(hx), "an expired hash must no longer be 'seen' (re-copy re-syncs)"
print("5. 'seen' entry expires after the TTL — re-copying an item later re-syncs")

# --- 6. a clean first-attempt delivery is logged, not silent -----------------
# The regression this guards: the log line was gated on `attempt or (ip, port)
# != addrs[0]`, so the healthy path wrote nothing and an idle sync read exactly
# like a dead one.
_T3 = "logged even when nothing goes wrong"
h3 = hashlib.sha256(_T3.encode()).hexdigest()
env3 = dict(env, text=_T3, hash=h3)
before = len(_log_lines())
B._deliver_text([("127.0.0.1", 48051)], peer, h3, json.dumps(env3).encode())
time.sleep(0.5)
new = _log_lines()[before:]
assert any("delivered" in ln and "127.0.0.1:48051" in ln and "attempt 1" in ln
           for ln in new), \
    f"a first-attempt delivery to the primary address must be logged, got {new}"
print("6. first-attempt delivery to the primary address is logged")

# --- received and refused clips are logged on the receiving side -------------
log = "\n".join(_log_lines())
assert "text: received from" in log, log
assert _TXT not in log, "clip contents must never be logged"
A._handle_sync({"from": "deadbeef", "box": "00"}, "192.0.2.7")
A._handle_sync({"from": "deadbeef", "box": "00"}, "192.0.2.7")
rejected = [ln for ln in _log_lines() if "192.0.2.7 rejected" in ln]
assert len(rejected) == 1, ("one line per address per minute", rejected)
print("receiver logs what arrived, and what it refused (rate-limited)")

# --- a file goes through the same way: stored, on the clipboard, logged ------
files = []
st.add_file_from_path = lambda path, name, mime, **k: 1
cb.copy_file = files.append
blob = pathlib.Path(tempfile.mkdtemp()) / "report.pdf"
blob.write_bytes(b"%PDF-1.4 " + b"x" * 5000)


class F:
    kind = "file"; mime = "application/pdf"; html = None; text = None
    filename = "report.pdf"; image_path = str(blob); size = blob.stat().st_size
    hash = hashlib.sha256(blob.read_bytes()).hexdigest()


B._peers_online[A.device_id] = ("127.0.0.1", 48051, "A")
B._broadcast_entry(F())
deadline = time.time() + 5
while not files and time.time() < deadline:
    time.sleep(0.05)
assert files and pathlib.Path(files[0]).read_bytes() == blob.read_bytes(), files
log = "\n".join(_log_lines())
assert "media: 'report.pdf' from" in log and f"received ({F.size} B)" in log, log
print("a file arrives, goes on the clipboard, and is logged")

A.stop(); B.stop()
print("\n✅ DELIVERY HARDENING TESTS PASSED")
