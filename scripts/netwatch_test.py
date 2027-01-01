#!/usr/bin/env python3
"""Our mDNS names are refreshed when this computer's own network changes.

Checks which changes count (a wake that brings the same address back does, a
container starting doesn't), that a burst gives one refresh, and that the timer
still works without netlink. The last part reads real kernel messages in a
private network namespace; it is skipped where those aren't allowed.

Run:  PYTHONPATH=. python3 scripts/netwatch_test.py"""
from __future__ import annotations

import errno
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
from ipaddress import IPv4Network
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="clippy-netwatch-test-")
for _var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR"):
    os.environ[_var] = os.path.join(_TMP, _var.lower())
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clippy import netwatch, sync  # noqa: E402

FAILURES = []


def check(name, ok):
    if not ok:
        FAILURES.append(name)
    print(f"  {'ok  ' if ok else 'FAIL'} {name}", flush=True)


def until(cond, secs=3.0):
    end = time.time() + secs
    while not cond() and time.time() < end:
        time.sleep(0.01)
    return cond()


def real():
    """Inside the namespace: d0 is our card."""
    def ip(*args):
        subprocess.run(["ip", *args], check=True)

    def up(addr, card="d0"):
        ip("addr", "add", f"{addr}/24", "dev", card)
        ip("link", "set", card, "up")
        ip("route", "add", "default", "via", "10.9.0.254")

    ip("link", "set", "lo", "up")
    ip("link", "add", "d0", "type", "dummy")
    seen = []
    netwatch.NetWatch([lambda: seen.append(sync._local_ip())]).start()
    time.sleep(0.2)

    def step(name, want):
        ok = until(lambda: seen == want)
        time.sleep(0.8)                 # a second refresh would show up here
        check(f"kernel: {name}", ok and seen == want)
        seen.clear()

    up("10.9.0.1")
    step("the network comes up after Clippy started", ["10.9.0.1"])
    ip("addr", "flush", "dev", "d0")
    time.sleep(0.8)
    check("kernel: no network, nothing to refresh", seen == [])
    up("10.9.0.1")
    step("the same address comes back (wake)", ["10.9.0.1"])
    ip("link", "set", "d0", "down")     # keeps its address
    ip("link", "set", "d0", "up")
    ip("route", "add", "default", "via", "10.9.0.254")
    step("the card goes down and up", ["10.9.0.1"])
    ip("link", "del", "d0")
    ip("link", "add", "d0", "type", "dummy")
    up("10.9.0.1")
    step("a new card with the same address (dock)", ["10.9.0.1"])
    ip("link", "add", "c0", "type", "dummy")
    ip("addr", "add", "172.17.0.1/16", "dev", "c0")
    ip("link", "set", "c0", "up")
    step("a container network is not ours", [])


if "--real" in sys.argv:
    real()
    sys.exit(1 if FAILURES else 0)


def message(kind, addr, attr=1, prefix=32):
    body = bytes([2, prefix]).ljust(netwatch._HEADERS[kind], b"\0") + struct.pack("=HH", 8, attr) + socket.inet_aton(addr)
    return struct.pack("=IHHII", 16 + len(body), kind, 0, 0, 0) + body


DEFAULT_ROUTE = message(24, "0.0.0.0", attr=5, prefix=0)     # no destination, a gateway


class FakeSock:
    """Hands out queued batches, then times out at once."""

    def __init__(self):
        self.queue = []

    def settimeout(self, _t):
        pass

    def recvfrom(self, _n):
        if not self.queue:
            time.sleep(0.005)
            raise socket.timeout
        item = self.queue.pop(0)
        if isinstance(item, OSError):
            raise item
        return item if isinstance(item, tuple) else (item, (0, 0))


check("reads address and route messages in one batch",
      netwatch.networks(message(20, "10.0.0.5", prefix=24) + message(25, "10.1.0.0", prefix=16))
      == {IPv4Network("10.0.0.5/32"), IPv4Network("10.1.0.0/16")})
check("ignores other attributes", netwatch.networks(message(20, "10.0.0.5", attr=4)) == set())
whole = message(20, "10.0.0.5")
check("a cut-off or odd message does no harm",
      all(netwatch.networks(whole[:n]) <= {IPv4Network("10.0.0.5")} for n in range(len(whole)))
      and netwatch.networks(bytes(64)) == set()
      and netwatch.networks(message(24, "10.0.0.5", prefix=99)) == set())

net = {"ip": "192.168.1.93", "card": 3}
sync._local_ip = lambda: net["ip"]
sync.network_id = lambda ip: (ip, net["card"])
logged = []
sync._log = logged.append

sock = FakeSock()
watch = netwatch.NetWatch([], sock=sock)
watch._net = ("192.168.1.93", 3)


def change(*batches):
    sock.queue += batches
    return watch.wait(0.01) and watch.concerns_us()


check("quiet network: nothing to do", not change())
check("another address (container, VPN): not ours", not change(message(20, "172.17.0.1"),
                                                               message(24, "172.17.0.0", prefix=16)))
check("a message not from the kernel is ignored",
      not change((message(20, "192.168.1.93"), (4242, 0))))
net["ip"] = "127.0.0.1"
check("network gone: nothing to refresh yet", not change(message(21, "192.168.1.93")))
net["ip"] = "192.168.1.93"
check("the same address is back (wake): refresh", change(DEFAULT_ROUTE))
check("... once", not change(DEFAULT_ROUTE))
check("the route to our subnet is back (card down and up): refresh",
      change(message(24, "192.168.1.0", prefix=24)))
net["ip"] = "172.20.10.12"
check("another network: refresh", change(DEFAULT_ROUTE))
net["card"] = 9
check("same address on a new card: refresh", change(DEFAULT_ROUTE))
check("messages were lost: refresh to be safe", change(OSError(errno.ENOBUFS, "full")))

# The loop: a burst gives one refresh, a failing refresh doesn't stop the others.
calls = []


def broken():
    raise RuntimeError("no")


sock2 = FakeSock()
loop = netwatch.NetWatch([broken, lambda: calls.append(time.time())], sock=sock2)
loop.start()
time.sleep(0.05)
check("starting doesn't refresh", calls == [])
sock2.queue += [message(21, "172.20.10.12"), message(20, "172.20.10.12"), DEFAULT_ROUTE]
check("a burst refreshes, past one that fails", until(lambda: calls))
time.sleep(0.1)
check("... once", len(calls) == 1)
check("the failure is logged", any("refresh failed" in m for m in logged))

# Without netlink (or when it breaks) the timer is still there.
netwatch.EVERY = 0.1
ticks = []
sock3 = FakeSock()
sock3.queue = [OSError(errno.EBADF, "gone")]
netwatch.NetWatch([lambda: ticks.append(1)], sock=sock3).start()
check("netlink broke: refreshed by the timer", until(lambda: len(ticks) >= 2))
net["ip"] = "127.0.0.1"
time.sleep(0.15)
ticks.clear()
time.sleep(0.3)
check("the timer rests without a network", ticks == [])

ns = ["unshare", "-Urn"]
if shutil.which("unshare") and shutil.which("ip") and subprocess.run(
        ns + ["ip", "link", "add", "d0", "type", "dummy"], capture_output=True).returncode == 0:
    if subprocess.run(ns + [sys.executable, __file__, "--real"]).returncode:
        FAILURES.append("real kernel messages")
else:
    print("  skip kernel messages: no private network namespace here")

if FAILURES:
    print("FAILED: " + ", ".join(FAILURES))
    sys.exit(1)
print("ALL OK")
