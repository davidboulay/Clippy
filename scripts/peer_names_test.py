"""Self-test for local nicknames of paired devices (SyncEngine.rename_peer).

A nickname masks the name a peer announces, on this device only: it lives in
peer-names.json beside peers.json, is never written into the peer record (so
it is never sent), survives the peer record being replaced by a re-pair, and an
empty name goes back to the device's own name.
"""
import json
import sys
import tempfile
from pathlib import Path

from clippy.sync import SyncEngine

failures = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures.append(msg)


state = Path(tempfile.mkdtemp(prefix="clippy-peer-names-"))
calls = []
eng = SyncEngine(on_status=lambda: calls.append(1), port=0, state_dir=state)
eng.trusted["peer-a"] = {"name": "cachyos-xps", "pubkey": "00" * 32}
eng.stale_peers["peer-old"] = {"name": "old-mac"}


def peer(pid):
    return next(p for p in eng.status()["peers"] if p["id"] == pid)


check(peer("peer-a")["name"] == "cachyos-xps", "no nickname: own name shown")
check(eng.rename_peer("peer-a", "  Office   laptop "), "rename accepted")
check(peer("peer-a")["name"] == "Office laptop", "nickname shown, spaces tidied")
check(peer("peer-a")["device_name"] == "cachyos-xps", "own name still available")
check(eng.trusted["peer-a"]["name"] == "cachyos-xps", "peer record (sent data) untouched")
check(json.loads((state / "peer-names.json").read_text()) == {"peer-a": "Office laptop"},
      "nickname stored in peer-names.json")
check(calls, "status listeners told about the change")

# A re-pair replaces the peer record; the nickname stays.
eng.trusted["peer-a"] = {"name": "cachyos-xps-2", "pubkey": "11" * 32}
check(peer("peer-a")["name"] == "Office laptop", "nickname survives a re-pair")
check(eng._name_of(eng.trusted["peer-a"]) == "Office laptop", "send/progress paths use it")

check(eng.rename_peer("peer-a", "x" * 80) and len(peer("peer-a")["name"]) == 40,
      "nickname capped at 40 characters")
check(eng.rename_peer("peer-a", "cachyos-xps-2") and "peer-a" not in eng._aliases(),
      "same as own name: no nickname kept")
eng.rename_peer("peer-a", "Desk")
check(eng.rename_peer("peer-a", "   ") and peer("peer-a")["name"] == "cachyos-xps-2",
      "empty name: back to own name")

check(eng.rename_peer("peer-old", "Old Mac") and
      eng.status()["stale"][0]["name"] == "Old Mac", "stale peers can be renamed")
check(not eng.rename_peer("nobody", "X"), "unknown peer refused")

# A fresh engine on the same folder reads the nickname back.
eng2 = SyncEngine(port=0, state_dir=state)
eng2.stale_peers["peer-old"] = {"name": "old-mac"}
check(eng2.display_name("peer-old") == "Old Mac", "nickname persists across restarts")

print()
if failures:
    print(f"{len(failures)} FAILED")
    sys.exit(1)
print("all peer-name checks passed")
