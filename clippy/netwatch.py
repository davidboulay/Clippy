"""Refresh our mDNS names as soon as this computer's network changes (Linux).

The names other devices find us by (``clippy-<id>.local`` for the iPhone, the
sync record for other computers) used to be refreshed by timers only, so after
a wake, a dock or a change of Wi-Fi they could be stale for up to a minute, and
the iPhone's shortcut hung on a name nobody answered (2027-01-01).

The kernel reports every IPv4 address and route change on a netlink socket:
standard library only, no root. The timer stays as a safety net, and is all
there is where netlink doesn't exist.

Everything runs on one background thread. A refresh blocks its caller for about
half a second (python-zeroconf sends its announcement three times), which is why
it must not run on the GTK thread, and one thread means refreshes never overlap.
"""
from __future__ import annotations

import errno
import socket
import struct
import threading
import time
from ipaddress import IPv4Address, IPv4Network
from typing import Callable, Iterable, Optional, Set

from . import sync

EVERY = 60.0        # refresh at least this often (s)
SETTLE = 0.5        # act once changes have stopped for this long: a wake or a
SETTLE_MAX = 3.0    # dock is a burst of them. Never wait longer than this.

_GROUPS = 0x10 | 0x40                   # RTMGRP_IPV4_IFADDR | RTMGRP_IPV4_ROUTE
# Message type -> size of its fixed header: RTM_NEWADDR/DELADDR, NEWROUTE/DELROUTE
_HEADERS = {20: 8, 21: 8, 24: 12, 25: 12}
_ANY = IPv4Network("0.0.0.0/0")         # messages were lost: assume it was ours


def _open() -> Optional[socket.socket]:
    try:
        s = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 0)   # NETLINK_ROUTE
        s.bind((0, _GROUPS))
        return s
    except (AttributeError, OSError):
        return None                     # not Linux, or not allowed: timer only


def networks(data: bytes) -> Set[IPv4Network]:
    """What a batch of netlink messages is about: single addresses, and the
    destinations of routes.

    Attribute 1 is the address in an address message (IFA_ADDRESS) and the
    destination in a route message (RTA_DST; a default route has none). The
    routes matter: a card that goes down and up without losing its address is
    only reported as the route to its subnet."""
    found, pos = set(), 0
    while pos + 16 <= len(data):
        size, kind = struct.unpack_from("=IH", data, pos)
        if size < 16:
            break
        end, at = min(pos + size, len(data)), pos + 16 + _HEADERS.get(kind, size)
        # The second byte of a route message is the length of its prefix.
        prefix = data[pos + 17] if kind in (24, 25) and pos + 17 < end else 32
        while at + 4 <= end:
            length, attr = struct.unpack_from("=HH", data, at)
            if length < 4:
                break
            if attr == 1 and length == 8 and at + 8 <= end and prefix <= 32:
                found.add(IPv4Network((data[at + 4:at + 8], prefix), strict=False))
            at += (length + 3) & ~3
        pos += (size + 3) & ~3
    return found


class NetWatch:
    """Calls ``refresh`` when our own network changed, and every ``EVERY`` s."""

    def __init__(self, refresh: Iterable[Callable[[], None]], sock=None):
        self._refresh = list(refresh)
        self._sock = sock if sock is not None else _open()
        self._touched: Set[IPv4Network] = set()     # changed since we last acted
        self._net: Optional[tuple] = None   # sync.network_id when we last looked

    def start(self) -> None:
        self._net = sync.network_id(sync._local_ip())
        threading.Thread(target=self._run, name="clippy-netwatch", daemon=True).start()

    def _read(self, timeout: float) -> bool:
        """Note one batch of changes. False when none came in time."""
        if self._sock is None:
            time.sleep(timeout)
            return False
        self._sock.settimeout(max(timeout, 0.001))
        try:
            data, sender = self._sock.recvfrom(65536)
        except socket.timeout:
            return False
        except OSError as exc:
            if exc.errno == errno.ENOBUFS:      # too many at once, some dropped
                self._touched.add(_ANY)
                return True
            sync._log(f"network watch stopped ({exc}), refreshing by timer only")
            self._sock = None
            return False
        if sender[0] == 0:                      # from the kernel, nobody else
            self._touched |= networks(data)
        return True

    def wait(self, timeout: float) -> bool:
        """Wait for the network to change and settle. False on timeout."""
        if not self._read(timeout):
            return False
        limit = time.monotonic() + SETTLE_MAX
        while time.monotonic() < limit and self._read(SETTLE):
            pass
        return True

    def concerns_us(self) -> bool:
        """Was the change about the address other devices reach us on? Containers
        and VPNs come and go without touching it. Without a network there is
        nothing to do yet, but what changed is remembered: an address that goes
        and comes back the same (a wake) must still count."""
        ip = sync._local_ip()
        if ip == "127.0.0.1":
            return False
        net = sync.network_id(ip)
        ours = net != self._net or any(IPv4Address(ip) in n for n in self._touched)
        self._net = net
        self._touched.clear()
        return ours

    def _run(self) -> None:
        due = time.monotonic() + EVERY
        while True:
            try:
                if self.wait(due - time.monotonic()):
                    if not self.concerns_us():
                        continue
                    sync._log(f"network changed, now {self._net[0]}: refreshing our names")
                elif time.monotonic() < due:
                    continue                    # netlink just failed: keep the pace
                due = time.monotonic() + EVERY
                if sync._local_ip() == "127.0.0.1":
                    continue
                for refresh in self._refresh:
                    try:
                        refresh()
                    except Exception as exc:    # one must not stop the other
                        sync._log(f"network refresh failed: {exc!r}")
            except Exception as exc:            # never let the thread die silently
                sync._log(f"network watch: {exc!r}")
                time.sleep(SETTLE)
