#!/usr/bin/env python3
"""The iPhone bridge starts mDNS over when this computer's address changes.

Updating the record in place left the iPhone hanging on clippy-xxxxxx.local
after the laptop moved from the home Wi-Fi to the iPhone's own hotspot
(measured 2026-12-15); a fresh Zeroconf fixed it. Zeroconf and the address are
stubbed: no network is touched."""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="clippy-mdns-test-")
for _var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR"):
    os.environ[_var] = os.path.join(_TMP, _var.lower())
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import zeroconf  # noqa: E402

from clippy import iphone, sync  # noqa: E402

FAILURES = []


def check(name, ok):
    if not ok:
        FAILURES.append(name)
    print(f"  {'ok  ' if ok else 'FAIL'} {name}")


class FakeZC:
    made = []

    def __init__(self):
        time.sleep(0.02)               # the real one takes a moment too
        self.registered, self.updated, self.closed = [], [], False
        FakeZC.made.append(self)

    def register_service(self, info):
        self.registered.append(info)

    def update_service(self, info):
        self.updated.append(info)

    def close(self):
        self.closed = True


zeroconf.Zeroconf = FakeZC
address = {"ip": "192.168.1.88"}
iphone.lan_ip = lambda: address["ip"]
card = {"index": 4}
sync.network_id = lambda ip: (ip, card["index"])

bridge = iphone.Bridge(port=0, state_dir=_TMP)
bridge._server = object()          # "serving": readvertise only runs then
bridge._advertise()
first = FakeZC.made[-1]
check("registered on the first address", len(first.registered) == 1)

bridge.readvertise()               # same address: a cheap refresh, no restart
check("same address: updated in place", len(first.updated) == 1 and len(FakeZC.made) == 1)

address["ip"] = "172.20.10.12"     # joined the iPhone's hotspot
bridge.readvertise()
for _ in range(50):
    if len(FakeZC.made) == 2:
        break
    time.sleep(0.02)
check("new address: old Zeroconf closed", first.closed)
check("new address: a fresh Zeroconf", len(FakeZC.made) == 2)
fresh = FakeZC.made[-1]
check("new address: registered fresh, with the new address",
      len(fresh.registered) == 1
      and fresh.registered[0].parsed_addresses() == ["172.20.10.12"])

card["index"] = 9                  # docked again: same address, new network card
bridge.readvertise()
for _ in range(50):
    if len(FakeZC.made) == 3:
        break
    time.sleep(0.02)
check("same address on a new card: a fresh Zeroconf",
      fresh.closed and len(FakeZC.made) == 3)

# A wake is several network changes at once: overlapping refreshes must not
# start a second Zeroconf that nobody closes.
address["ip"] = "192.168.1.88"
made = len(FakeZC.made)
threads = [threading.Thread(target=bridge.readvertise) for _ in range(8)]
for t in threads:
    t.start()
for t in threads:
    t.join()
check("overlapping refreshes: one fresh Zeroconf",
      len(FakeZC.made) == made + 1 and [z.closed for z in FakeZC.made].count(False) == 1)

# A card that is only half up can refuse the announcement: start over next time.
address["ip"] = "192.168.1.89"
register, FakeZC.register_service = FakeZC.register_service, lambda *_: 1 / 0
bridge.readvertise()
check("announcement failed: nothing left open", all(z.closed for z in FakeZC.made))
FakeZC.register_service = register
bridge.readvertise()
check("announcement failed: done on the next refresh",
      FakeZC.made[-1].registered and not FakeZC.made[-1].closed)

bridge._server = None              # stopped (last iPhone removed)
bridge._close_mdns()
bridge.readvertise()
check("stopped: a late refresh doesn't bring the name back",
      all(z.closed for z in FakeZC.made))

if FAILURES:
    print("FAILED: " + ", ".join(FAILURES))
    sys.exit(1)
print("ALL OK")
