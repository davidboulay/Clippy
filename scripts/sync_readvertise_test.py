#!/usr/bin/env python3
"""Self-test: discovery follows this machine to another network.

`readvertise()` runs on a timer so peers rediscover us after a blip. It used to
re-announce `self._info` verbatim — a snapshot taken at startup — so after a
network change it kept broadcasting the old address indefinitely.

Measured: a laptop paired on the LAN joined an iPhone hotspot, registered
172.20.10.8, came back to the LAN, and went on advertising the hotspot address.
The peer relearned it (by design — peers trust the advertisement) and every send
then timed out against an unroutable host until the app was restarted:

    text: send to <peer> FAILED after 3x over [('172.20.10.8', 47823)]: TimeoutError

Only one candidate in that list, because the freshly advertised address had also
overwritten the stored fallback.

Republishing on the existing zeroconf was not enough either: its sockets stay on
the network cards that were there when it started. So a change of address *or*
card (a dock's Ethernet card comes back as a new one) starts zeroconf over.
Zeroconf and the network are stubbed here.

Run:  PYTHONPATH=. python3 scripts/sync_readvertise_test.py
"""
import pathlib
import socket
import sys
import tempfile

# Run against throwaway XDG dirs, never the real history, received/ files or
# settings: a received file would otherwise land in the real received/ folder.
import os as _os  # noqa: E402
import tempfile as _tempfile  # noqa: E402
_TMP_XDG = _tempfile.mkdtemp(prefix="clippy-sync-test-")
for _var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR"):
    _os.environ[_var] = _os.path.join(_TMP_XDG, _var.lower())
    _os.makedirs(_os.environ[_var], exist_ok=True)

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from clippy import sync  # noqa: E402

if not sync.sync_available():
    print("FAIL: pynacl/zeroconf not installed")
    raise SystemExit(1)

# Never touch the real <data>/sync.log — this is a test, not traffic.
sync._SYNC_LOG = pathlib.Path(tempfile.mkdtemp()) / "sync.log"

LAN = "192.168.1.17"
HOTSPOT = "172.20.10.8"

failures = []


def check(label, ok, detail=""):
    if not ok:
        failures.append(f"{label}{(' — ' + detail) if detail else ''}")


class FakeZC:
    """Records what would go on the wire."""
    made = []

    def __init__(self):
        self.updated, self.registered, self.unregistered = [], [], []
        self.closed = False
        FakeZC.made.append(self)

    def update_service(self, info):
        self.updated.append(info)

    def register_service(self, info):
        self.registered.append(info)

    def unregister_service(self, info):
        self.unregistered.append(info)

    def close(self):
        self.closed = True


sync.Zeroconf = FakeZC
sync.ServiceBrowser = lambda zc, *_a, **_k: zc
net = {"ip": LAN, "card": 4}
sync.network_id = lambda ip: (ip, net["card"])


def engine_at(ip, card=4):
    """A running engine whose discovery was started on this network."""
    net.update(ip=ip, card=card)
    eng = sync.SyncEngine(port=48123, state_dir=tempfile.mkdtemp())
    eng._running = True
    with eng._zc_lock:
        eng._advertise()
    return eng


def refresh(eng):
    eng.readvertise()
    with eng._zc_lock:      # held until a restart is done
        pass


def published(eng):
    """The address most recently handed to zeroconf."""
    sent = eng._zc.updated or eng._zc.registered
    addrs = sent[-1].addresses if sent else None
    return socket.inet_ntoa(addrs[0]) if addrs else None


def main():
    real_local_ip = sync._local_ip
    sync._local_ip = lambda: net["ip"]
    try:
        # 1. Address changed under us: publish the new one, on new sockets.
        #    Updating in place sent it out on the network we had left.
        eng = engine_at(HOTSPOT)
        old = eng._zc
        net["ip"] = LAN
        refresh(eng)
        check("a changed address must be republished", published(eng) == LAN,
              f"still advertising {published(eng)}")
        check("a changed address must start zeroconf over",
              old.closed and eng._zc is not old)
        check("the browser must move to the new zeroconf", eng._browser is eng._zc)

        # TXT properties must survive the rebuild, or peers lose the id/fp that
        # identifies us and _adopt_peer_id can't heal device-id drift.
        props = {k.decode(): v for k, v in (eng._info.properties or {}).items()}
        check("rebuilt record keeps its TXT properties",
              {"id", "name", "fp"} <= set(props), str(sorted(props)))
        check("rebuilt record keeps our device id",
              props.get("id", b"").decode() == eng.device_id)

        # 2. Nothing changed: still refresh (that's the point of the timer), but
        #    don't churn the record or the sockets.
        eng = engine_at(LAN)
        before, zc = eng._info, eng._zc
        refresh(eng)
        check("an unchanged network must not rebuild the record", eng._info is before)
        check("an unchanged network must keep its zeroconf",
              eng._zc is zc and not zc.closed)
        check("an unchanged network must still re-announce", len(zc.updated) == 1)

        # 3. No route: _local_ip falls back to loopback. Advertising 127.0.0.1
        #    would be worse than keeping a stale address.
        net["ip"] = "127.0.0.1"
        refresh(eng)
        check("loopback must never be advertised",
              eng._zc is zc and published(eng) == LAN, f"advertised {published(eng)}")

        # 4. Same address, new network card (a dock plugged in again).
        net.update(ip=LAN, card=11)
        refresh(eng)
        check("a new card with the same address must start zeroconf over",
              zc.closed and eng._zc is not zc and published(eng) == LAN)

        # 5. Started before the network was up: only loopback was there.
        eng = engine_at("127.0.0.1", card=1)
        zc = eng._zc
        net.update(ip=LAN, card=4)
        refresh(eng)
        check("discovery started before the network must start over",
              zc.closed and published(eng) == LAN)

        # 6. update_service failing must still get the record out.
        eng = engine_at(LAN)

        def boom(_info):
            raise RuntimeError("update_service unsupported")

        eng._zc.update_service = boom
        refresh(eng)
        check("fallback path must register the record again",
              len(eng._zc.unregistered) == 1 and len(eng._zc.registered) == 2)

        # 7. Zeroconf failing to start is retried, not fatal.
        def no_zeroconf():
            raise OSError("no network")

        eng = engine_at(LAN)
        sync.Zeroconf = no_zeroconf
        net["card"] = 12
        refresh(eng)
        check("a failed start leaves discovery off", eng._zc is None)
        sync.Zeroconf = FakeZC
        refresh(eng)
        check("the next refresh must try again", eng._zc is not None)

        # 8. Never start discovery on an engine that isn't running.
        made = len(FakeZC.made)
        eng = sync.SyncEngine(port=48124, state_dir=tempfile.mkdtemp())
        try:
            refresh(eng)          # _zc and _info are both None
        except Exception as exc:
            check("readvertise with no discovery must be a no-op", False, repr(exc))
        eng = engine_at(LAN)
        eng.stop()
        net["card"] = 13
        refresh(eng)
        check("a stopped engine must stay stopped",
              eng._zc is None and len(FakeZC.made) == made + 1)
    finally:
        sync._local_ip = real_local_ip

    if failures:
        print("FAIL: mDNS refresh does not track the local address:")
        for f in failures:
            print("  " + f)
        return 1
    print("OK: discovery follows the network; loopback and no-ops do not restart it")
    return 0


if __name__ == "__main__":
    sys.exit(main())
