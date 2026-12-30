#!/usr/bin/env python3
"""Self-test: LAN sync survives a peer's device_id regenerating (no re-pair).

A peer's ``device-id`` file can regenerate while its keypair (``identity.key``)
stays the same — trust must follow the stable key, not the random device_id.
Mirrors ``scripts/sync_selftest.py``'s two-in-process-engines harness. Proves:
 - a drifted sender is still received (crypto-matched + entry migrated)
 - a stale duplicate entry is deduped by fingerprint
 - a peer is never re-keyed under our own id by a clip that comes back to us,
   and one that was (up to 1.12.1) gets its id back

Run:  PYTHONPATH=. python3 scripts/sync_drift_test.py
"""
import hashlib
import pathlib
import sys
import tempfile
import time
import uuid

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

# Keep the run out of the real <data>/sync.log — this is a test, not traffic.
sync._SYNC_LOG = pathlib.Path(tempfile.mkdtemp()) / "sync.log"

A = sync.SyncEngine(port=48011, state_dir=tempfile.mkdtemp())
B = sync.SyncEngine(port=48012, state_dir=tempfile.mkdtemp())
A.start(); B.start()

# Pair (inject A's addr into B in case mDNS multicast is blocked).
B._peers_online.setdefault(A.device_id, ("127.0.0.1", 48011, "A"))
code = A.enter_pairing()
assert B.join_pairing(code).get("ok") and B.device_id in A.trusted
print("1. paired mutually")

got = []
st.add_text = lambda text, mime="text/plain", html=None: got.append(text) or 1
cb.copy_text = lambda text: got.append("COPY:" + text)


def send(txt):
    h = hashlib.sha256(txt.encode()).hexdigest()

    class E:
        kind = "text"; text = txt; mime = "text/plain"; html = None; hash = h
    B._broadcast_entry(E())


send("hello-1"); time.sleep(1.0)
assert "COPY:hello-1" in got, ("baseline failed", got)
print("2. baseline B->A delivery works")

# --- DRIFT: B's device-id regenerates; keypair (identity.key) unchanged ---
old_b = B.device_id
B.device_id = uuid.uuid4().hex
assert old_b in A.trusted and B.device_id not in A.trusted
print(f"3. B device_id drifted {old_b[:8]} -> {B.device_id[:8]} (same key)")

send("hello-2"); time.sleep(1.0)
assert "COPY:hello-2" in got, ("drifted sender was rejected", got)
print("4. drifted sender still received (matched by key, not device_id)")
assert B.device_id in A.trusted and old_b not in A.trusted, list(A.trusted)
print("5. A's trusted entry migrated to new id; old id removed")

# --- phantom dedupe (what re-pairing leaves behind) ---
A.trusted[old_b] = dict(A.trusted[B.device_id])          # inject a stale dup
fp = sync._fp_of(A.trusted[B.device_id]["pubkey"])
A._adopt_peer_id(fp, B.device_id)
assert B.device_id in A.trusted and old_b not in A.trusted, list(A.trusted)
print("6. stale duplicate deduped by fingerprint")

# --- our own frame coming back (a peer's saved address is now ours) ---
from nacl.public import Box, PublicKey  # noqa: E402
peer = A.trusted[B.device_id]
own = {"from": A.device_id, "box": bytes(Box(A._priv, PublicKey(bytes.fromhex(
    peer["pubkey"]))).encrypt(b'{"kind": "unpair"}')).hex()}
A._handle_sync(own, "192.0.2.1")
assert A.device_id not in A.trusted and B.device_id in A.trusted, list(A.trusted)
A._adopt_peer_id(fp, A.device_id)
assert A.device_id not in A.trusted and B.device_id in A.trusted, list(A.trusted)
assert "own id" in sync._SYNC_LOG.read_text(), "the refusal must be logged"
print("7. our own frame is refused; the peer keeps its id")

peer["addr"] = "127.0.0.1"
A._peers_online.pop(B.device_id, None)
real_port, sync.config.SYNC_PORT = sync.config.SYNC_PORT, A.port
assert A._peer_addrs(B.device_id, peer) == [], "must not send to ourselves"
A._peer_addrs = lambda pid, peer: [("127.0.0.1", A.port)]   # reached us anyway
assert A._ping_peer(B.device_id, peer) is False, "our own answer is not the peer's"
del A._peer_addrs
sync.config.SYNC_PORT = real_port
print("8. our own address is never used for a peer")

A.trusted[A.device_id] = A.trusted.pop(B.device_id)      # damage from <= 1.12.1
send("hello-3"); time.sleep(1.0)
assert "COPY:hello-3" in got, ("damaged entry: clip lost", got)
assert B.device_id in A.trusted and A.device_id not in A.trusted, list(A.trusted)
print("9. an entry saved under our own id gets its real id back on the next clip")

r = A._pair_client("127.0.0.1", A.port, A.enter_pairing())
assert not r["ok"] and "this device" in r["error"], r
assert A.device_id not in A.trusted
print("10. pairing with ourselves is refused")

A.stop(); B.stop()
print("\n✅ DEVICE-ID DRIFT SELF-HEAL TESTS PASSED")
