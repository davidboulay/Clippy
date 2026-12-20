#!/usr/bin/env python3
"""Self-test for the Bluetooth link Clippy keeps to the iPhone (clippy/btlink.py).

No Bluetooth hardware needed: BlueZ and the channel are replaced by fakes.

  1. each state is told apart: no service, no adapter, Bluetooth off, no phone
     paired, paired but off, searching, connected;
  2. the phone chosen at pairing wins over another paired phone;
  3. the channel opens only while the setting is on, is opened again after it
     ends, and retries a phone that is away with growing pauses;
  4. turning the setting off, or losing the pairing, closes the channel;
  5. forgetting removes the pairing and turns the setting off;
  6. the settings file is owner-only (it names the phone and its address);
  7. the keep-alive question is a well-formed SDP request.

Run:  PYTHONPATH=. python3 scripts/iphone_bluetooth_test.py
"""
import os
import stat
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="clippy-bt-test-")
for _var in ("XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR"):
    os.environ[_var] = os.path.join(_TMP, _var.lower())
    os.makedirs(os.environ[_var], exist_ok=True)

sys.path.insert(0, ".")
from clippy import btlink            # noqa: E402

A, D = btlink.ADAPTER, btlink.DEVICE
HCI = "/org/bluez/hci0"


def phone(n, name, apple=True, paired=True):
    return {f"{HCI}/dev_{n}": {D: {
        "Icon": "phone", "Paired": paired, "Address": f"AA:00:00:00:00:0{n}",
        "Adapter": HCI, "Alias": name, "Connected": False,
        "Modalias": "bluetooth:v004Cp791E" if apple else "bluetooth:v0075p0100"}}}


class FakeBlueZ:
    def __init__(self):
        self.objs = {HCI: {A: {"Powered": True}}}
        self.removed = []

    def objects(self):
        if self.objs is None:
            raise btlink.Unavailable("no bluetoothd")
        return self.objs

    def remove(self, adapter, device):
        self.removed.append((adapter, device))
        self.objs.pop(device, None)
        return None


class FakeChannel:
    def __init__(self):
        self.alive, self.closed = True, False

    def check(self):
        return None if self.alive else "closed by the phone"

    def close(self):
        self.closed = True


class World:
    def __init__(self):
        self.bluez = FakeBlueZ()
        self.now = 1000.0
        self.reachable = True
        self.opens = []          # addresses tried
        self.chan = None
        self.holder = btlink.Holder(path=os.path.join(_TMP, "bt.json"),
                                    bluez=self.bluez, opener=self.open,
                                    clock=lambda: self.now)

    def open(self, address):
        self.opens.append(address)
        if not self.reachable:
            return None, "Host is down"
        self.chan = FakeChannel()
        return self.chan, None

    def state(self):
        return self.holder.status()["state"]


def check(cond, what):
    if not cond:
        print("FAIL:", what)
        sys.exit(1)
    print("ok  ", what)


def main():
    w = World()
    h = w.holder

    # 1. states
    w.bluez.objs = None
    check(w.state() == "unavailable", "no Bluetooth service is 'unavailable'")
    w.bluez.objs = {}
    check(w.state() == "no_adapter", "no adapter is 'no_adapter'")
    w.bluez.objs = {HCI: {A: {"Powered": False}}}
    check(w.state() == "off", "adapter switched off is 'off'")
    w.bluez.objs = {HCI: {A: {"Powered": True}}}
    check(w.state() == "unpaired", "no phone paired is 'unpaired'")
    w.bluez.objs.update(phone(1, "Seen only", paired=False))
    check(w.state() == "unpaired", "a phone seen but not paired doesn't count")
    w.bluez.objs.update(phone(2, "Android", apple=False))
    w.bluez.objs.update(phone(3, "Test iPhone"))
    st = h.status()
    check(st["state"] == "paired" and st["name"] == "Test iPhone",
          "paired, setting off: 'paired', and the iPhone is preferred")

    # 2. the phone chosen at pairing wins
    h.configure(address="AA:00:00:00:00:02")
    check(h.status()["name"] == "Android", "the phone chosen at pairing wins")
    h.configure(address="AA:00:00:00:00:03", name="Test iPhone")

    # 3. channel only while on; reopen; retries with growing pauses
    h.tick()
    check(not w.opens, "setting off: nothing is opened")
    h.configure(enabled=True)
    h.tick()
    check(w.opens == ["AA:00:00:00:00:03"] and w.state() == "connected",
          "setting on: the channel opens to the chosen phone")
    h.tick()
    check(len(w.opens) == 1, "an open channel is not opened twice")
    first = w.chan
    first.alive = False
    w.reachable = False
    h.tick()
    check(first.closed and w.state() == "searching",
          "a channel that ended is closed: 'searching'")
    h.tick()
    check(len(w.opens) == 1, "no new try right after the link ended")
    tries = []
    for _ in range(400):
        before = len(w.opens)
        w.now += 1.0
        h.tick()
        if len(w.opens) > before:
            tries.append(w.now)
    gaps = [round(b - a) for a, b in zip(tries, tries[1:])]
    check(gaps[:4] == [5, 10, 20, 40] and max(gaps) == 60,
          f"an absent phone is retried with growing pauses, at most 60 s ({gaps[:6]})")
    check(h.status()["last_error"] == "Host is down", "the reason is kept for the UI")
    w.reachable = True
    w.now += 61
    h.tick()
    check(w.state() == "connected" and h.status()["last_error"] is None,
          "back in range: connected again, error cleared")

    # 4. off, Bluetooth off, pairing gone: the channel closes
    cur = w.chan
    h.configure(enabled=False)
    h.tick()
    check(cur.closed and w.state() == "paired", "setting off closes the channel")
    h.configure(enabled=True)
    h.tick()
    cur = w.chan
    w.bluez.objs[HCI][A]["Powered"] = False
    h.tick()
    check(cur.closed and w.state() == "off", "Bluetooth switched off closes it")
    w.bluez.objs[HCI][A]["Powered"] = True
    h.tick()
    check(w.state() == "connected", "Bluetooth back on: connected again")

    # 5. forget
    cur = w.chan
    check(h.forget() is None, "forget succeeds")
    check(cur.closed and w.bluez.removed == [(HCI, f"{HCI}/dev_3")],
          "forget closes the channel and removes that pairing only")
    s = h.settings()
    check(not s["enabled"] and not s["address"], "forget turns the setting off")

    # 6. the file
    mode = stat.S_IMODE(os.stat(os.path.join(_TMP, "bt.json")).st_mode)
    check(mode == 0o600, "the settings file is owner-only (0600)")
    again = btlink.Holder(path=os.path.join(_TMP, "bt.json"), bluez=w.bluez,
                          opener=w.open)
    check(again.settings() == s, "settings survive a restart")

    # 7. the keep-alive question
    q = btlink._question(7)
    check(q[0] == 0x06 and q[1:3] == b"\x00\x07"
          and int.from_bytes(q[3:5], "big") == len(q) - 5,
          "the keep-alive is a well-formed SDP request")
    # which keys the pairing has: a classic-only one is said so (for Tether)
    path = f"{HCI}/dev_7"
    objs = {HCI: {A: {"Powered": True}}, **phone(7, "Keys")}
    check(not btlink.phones(objs)[0]["classic_only"],
          "no bearer info (older BlueZ): not called classic-only")
    objs[path][btlink.CLASSIC] = {"Bonded": True, "Connected": True}
    check(btlink.phones(objs)[0]["classic_only"], "classic keys alone: classic-only")
    objs[path][btlink.LOW_ENERGY] = {"Bonded": True}
    check(not btlink.phones(objs)[0]["classic_only"],
          "classic and Low Energy keys: a full pairing")
    fb = FakeBlueZ()
    fb.objs = {HCI: {A: {"Powered": True}}, **phone(7, "Keys")}
    fb.objs[path][btlink.CLASSIC] = {"Bonded": True, "Connected": True}
    hk = btlink.Holder(path=os.path.join(tempfile.mkdtemp(), "bt.json"), bluez=fb,
                       opener=lambda a: FakeChannel())
    check(hk.status()["classic_only"], "status reports a classic-only pairing")

    # the name noted at pairing survives a system that later calls the phone "4"
    hk.configure(enabled=True, address=fb.objs[path][D]["Address"], name="Keys")
    fb.objs[path][D]["Alias"] = "4"
    check(hk.status()["name"] == "Keys", "the saved name wins over a garbled system name")

    print("\nall good")


if __name__ == "__main__":
    main()
