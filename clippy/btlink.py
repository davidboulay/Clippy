"""Clippy keeps its own Bluetooth link to the paired iPhone (Linux only).

Why: the iPhone's "Laptop connected / disconnected" automations
(docs/iphone-shortcut.md §5) follow the Bluetooth connection, and a plain
pairing doesn't make one. Measured 2026-12-20 on BlueZ: with nothing asking
for the phone there is no classic link at all, only a Low Energy one that
drops and returns every 10-20 s. Once something opens a classic link, it
stays, and the iPhone's automations follow it.

How: a classic link lives as long as one L2CAP channel is open on it. The
Holder opens one channel to the service directory every phone offers a paired
computer (SDP, PSM 1), asks a small question now and then so the channel isn't
idle, and opens it again when it drops. Nothing else is read from the phone,
no audio is routed, no root is needed. Other apps' channels on the same link
are untouched: closing ours never disconnects the device.

Three parts:
  BlueZ    the few D-Bus calls needed (Gio, which GTK already brings)
  Holder   the background thread; settings in iphone-bluetooth.json
  Pairing  pair a new iPhone from Clippy's own window (agent + discovery)

By hand:  python -m clippy.btlink [--seconds N]
"""
from __future__ import annotations

import json
import os
import select
import socket
import struct
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Optional, Tuple

from . import config

PATH = config.DATA_DIR / "iphone-bluetooth.json"
BLUEZ = "org.bluez"
ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
CLASSIC = "org.bluez.Bearer.BREDR1"     # recent BlueZ only
LOW_ENERGY = "org.bluez.Bearer.LE1"     # there only if the pairing has LE keys
PROPS = "org.freedesktop.DBus.Properties"
PSM_SDP = 0x0001
APPLE_MODALIAS = "bluetooth:v004C"
KEEPALIVE = 20.0           # seconds between the questions on the channel
RETRY_MIN, RETRY_MAX = 5.0, 60.0   # each try pages the phone: not too often
CONNECT_TIMEOUT = 20.0


def _log(msg: str) -> None:
    try:
        from . import sync
        sync._log("bluetooth: " + msg)
    except Exception:
        pass


class Unavailable(Exception):
    """BlueZ isn't answering: no Bluetooth service on this computer."""


# -- BlueZ ----------------------------------------------------------------------

class BlueZ:
    """The D-Bus calls, synchronous and short. One shared system-bus connection."""

    def __init__(self):
        self._conn = None

    def conn(self):
        if self._conn is None:
            import gi
            gi.require_version("Gio", "2.0")
            from gi.repository import Gio, GLib
            try:
                self._conn = Gio.bus_get_sync(Gio.BusType.SYSTEM, None)
            except GLib.Error as exc:
                raise Unavailable(exc.message)
        return self._conn

    def call(self, path, iface, method, args=None, timeout=3000):
        from gi.repository import Gio
        return self.conn().call_sync(BLUEZ, path, iface, method, args, None,
                                     Gio.DBusCallFlags.NONE, timeout, None)

    def objects(self) -> dict:
        from gi.repository import GLib
        try:
            return self.call("/", "org.freedesktop.DBus.ObjectManager",
                             "GetManagedObjects").unpack()[0]
        except GLib.Error as exc:
            raise Unavailable(exc.message)

    def set_property(self, path, iface, name, variant) -> Optional[str]:
        """None when set, else BlueZ's reason."""
        from gi.repository import GLib
        try:
            self.call(path, PROPS, "Set", GLib.Variant("(ssv)", (iface, name, variant)))
        except GLib.Error as exc:
            return _reason(exc)
        return None

    def power_on(self, adapter_path) -> Optional[str]:
        from gi.repository import GLib
        return self.set_property(adapter_path, ADAPTER, "Powered",
                                 GLib.Variant("b", True))

    def trust(self, device_path) -> Optional[str]:
        from gi.repository import GLib
        return self.set_property(device_path, DEVICE, "Trusted",
                                 GLib.Variant("b", True))

    def remove(self, adapter_path, device_path) -> Optional[str]:
        from gi.repository import GLib
        try:
            self.call(adapter_path, ADAPTER, "RemoveDevice",
                      GLib.Variant("(o)", (device_path,)), timeout=10000)
        except GLib.Error as exc:
            return _reason(exc)
        return None


def _reason(exc) -> str:
    """A GLib.Error from BlueZ without the D-Bus wrapping."""
    msg = getattr(exc, "message", str(exc))
    if "GDBus.Error:" in msg:
        msg = msg.split("GDBus.Error:", 1)[1]
        msg = msg.split(": ", 1)[1] if ": " in msg else msg
    return msg.strip() or "unknown error"


def adapters(objs: dict) -> list:
    return sorted((path, ifaces[ADAPTER]) for path, ifaces in objs.items()
                  if ADAPTER in ifaces)


def phones(objs: dict, paired: bool = True) -> list:
    """Phones BlueZ knows, paired ones or the others (seen while searching)."""
    out = []
    for path, ifaces in sorted(objs.items()):
        dev = ifaces.get(DEVICE)
        if not dev or dev.get("Icon") != "phone":
            continue
        if bool(dev.get("Paired")) != paired:
            continue
        classic = ifaces.get(CLASSIC, {}).get("Connected")
        out.append({
            "path": path, "address": dev.get("Address", ""),
            "adapter": dev.get("Adapter", ""),
            "name": dev.get("Alias") or dev.get("Name") or "iPhone",
            "apple": str(dev.get("Modalias", "")).startswith(APPLE_MODALIAS),
            # Without the bearer interface, "connected" may be Low Energy only;
            # the Holder's own open channel is then what proves a classic link.
            "connected": bool(dev.get("Connected") if classic is None else classic),
            # A pairing started from the computer over classic Bluetooth (as
            # Clippy's own is) has no Low Energy keys. Clippy needs none, but
            # an app that mirrors iPhone notifications does (seen with Tether,
            # 2026-12-20: "the bond covers BR/EDR only"). Only said where BlueZ
            # reports bearers at all; otherwise it can't be told. The same
            # pairing made while tetherd was running came out with both key
            # types (15:19 that day; with it stopped at 13:40, classic only).
            # Two cases, not a proof: Tether advertises over Low Energy.
            "classic_only": bool(
                CLASSIC in ifaces and ifaces[CLASSIC].get("Bonded")
                and not ifaces.get(LOW_ENERGY, {}).get("Bonded")),
        })
    return out


def mirroring_apps() -> list:
    """Installed apps known to need a pairing with Low Energy keys, which a
    pairing made by Clippy doesn't have. The iPhone should be paired from
    them; Clippy then uses that pairing."""
    import shutil
    return ["Tether"] if shutil.which("tetherd") else []


def pick_phone(objs: dict, address: str = "") -> Optional[dict]:
    """The phone to hold: the one chosen at pairing, else an iPhone, else any."""
    found = phones(objs)
    for want in (lambda p: p["address"] == address, lambda p: p["apple"],
                 lambda p: True):
        for p in found:
            if want(p):
                return p
    return None


# -- the channel ----------------------------------------------------------------

def _question(tid: int) -> bytes:
    """SDP ServiceSearchAttributeRequest for the Device ID record (0x1200):
    the small question any computer asks a phone."""
    params = (b"\x35\x03\x19\x12\x00"          # search pattern: PnP Information
              b"\x00\x40"                      # at most 64 bytes back
              b"\x35\x05\x0a\x00\x00\xff\xff"  # all attributes
              b"\x00")                         # no continuation
    return struct.pack(">BHH", 0x06, tid & 0xFFFF, len(params)) + params


class Channel:
    """One L2CAP channel to the phone's service directory, kept open."""

    def __init__(self, address: str, keepalive: float = KEEPALIVE):
        self.address, self.keepalive = address, keepalive
        self.sock: Optional[socket.socket] = None
        self.opened = 0.0
        self._next = 0.0
        self._tid = 0

    def open(self) -> Optional[str]:
        """None when open, else why not."""
        if not hasattr(socket, "AF_BLUETOOTH"):
            return "this Python has no Bluetooth sockets"
        s = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_SEQPACKET,
                          socket.BTPROTO_L2CAP)
        s.settimeout(CONNECT_TIMEOUT)
        try:
            s.connect((self.address, PSM_SDP))
        except OSError as exc:
            s.close()
            return exc.strerror or str(exc)
        s.setblocking(False)
        self.sock, self.opened = s, time.monotonic()
        self._next = self.opened
        return None

    def close(self) -> None:
        s, self.sock = self.sock, None
        if s is not None:
            try:
                s.close()
            except OSError:
                pass

    def check(self) -> Optional[str]:
        """None while the channel lives, else why it ended."""
        s = self.sock
        if s is None:
            return "not open"
        try:
            readable, _, _ = select.select([s], [], [], 0)
            if readable and not s.recv(4096):
                return "closed by the phone"
            if self.keepalive and time.monotonic() >= self._next:
                self._tid += 1
                s.send(_question(self._tid))
                self._next = time.monotonic() + self.keepalive
        except BlockingIOError:
            return None
        except OSError as exc:
            return exc.strerror or str(exc)
        return None


def open_channel(address: str) -> Tuple[Optional[Channel], Optional[str]]:
    chan = Channel(address)
    why = chan.open()
    return (None, why) if why else (chan, None)


# -- the holder -----------------------------------------------------------------

class Holder:
    """Keeps the link while the setting is on. ``bluez``, ``opener`` and
    ``clock`` are injectable for tests.

    States (status()["state"]):
      unavailable  no Bluetooth service        no_adapter  no Bluetooth hardware
      off          Bluetooth is switched off   unpaired    no phone paired
      paired       a phone is paired, the setting is off
      searching    on, the phone isn't reachable (away, off, Bluetooth off)
      connected    on, our channel is open
    """

    def __init__(self, path=None, bluez=None, opener=None, clock=time.monotonic):
        self._path = Path(path) if path else PATH
        self.bluez = bluez or BlueZ()
        self._open = opener or open_channel
        self._clock = clock
        self._lock = threading.RLock()
        self._chan = None
        self._chan_addr = ""
        self._retry = RETRY_MIN
        self._next_try = 0.0
        self._failing = False
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._wake = threading.Event()
        self.last_error: Optional[str] = None
        self._settings = self._load()

    # -- settings ---------------------------------------------------------
    def _load(self) -> dict:
        data = {}
        try:
            data = json.loads(self._path.read_text())
            if not isinstance(data, dict):
                data = {}
        except (OSError, ValueError):
            pass
        return {"enabled": bool(data.get("enabled")),
                "address": str(data.get("address") or ""),
                "name": str(data.get("name") or "")}

    def settings(self) -> dict:
        return dict(self._settings)

    def configure(self, enabled: Optional[bool] = None,
                  address: Optional[str] = None, name: Optional[str] = None) -> None:
        with self._lock:
            s = dict(self._settings)
            if enabled is not None:
                s["enabled"] = bool(enabled)
            if address is not None:
                s["address"] = address
            if name is not None:
                s["name"] = name
            self._path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(self._path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            try:
                os.write(fd, json.dumps(s, indent=2).encode("utf-8"))
            finally:
                os.close(fd)
            self._settings = s
            self._next_try, self._retry = 0.0, RETRY_MIN
            self.last_error = None
        self._wake.set()

    # -- state ------------------------------------------------------------
    def _survey(self) -> Tuple[str, Optional[dict]]:
        try:
            objs = self.bluez.objects()
        except Unavailable:
            return "unavailable", None
        found = adapters(objs)
        if not found:
            return "no_adapter", None
        if not any(props.get("Powered") for _path, props in found):
            return "off", None
        phone = pick_phone(objs, self._settings["address"])
        if phone is None:
            return "unpaired", None
        # The name noted at pairing wins over the system's current one for the
        # same phone: after a reboot BlueZ called a phone named "iPhone … Pro" just
        # "4" (2026-12-20), and that is what the card and the log then said.
        saved = self._settings
        if saved["name"] and saved["address"] == phone["address"]:
            phone = dict(phone, name=saved["name"])
        return "paired", phone

    def status(self) -> dict:
        base, phone = self._survey()
        s = self.settings()
        state = base
        if base == "paired" and s["enabled"]:
            state = "connected" if self._chan is not None else "searching"
        return {"state": state, "enabled": s["enabled"],
                "name": phone["name"] if phone else s["name"],
                "address": phone["address"] if phone else s["address"],
                "classic_only": bool(phone and phone.get("classic_only")),
                "last_error": self.last_error}

    def adapter_path(self) -> Optional[str]:
        try:
            found = adapters(self.bluez.objects())
        except Unavailable:
            return None
        return found[0][0] if found else None

    def computer_name(self) -> str:
        """This computer's Bluetooth name: what the iPhone lists it as."""
        try:
            found = adapters(self.bluez.objects())
        except Unavailable:
            return ""
        return str(found[0][1].get("Alias") or found[0][1].get("Name") or "") if found else ""

    def power_on(self) -> Optional[str]:
        path = self.adapter_path()
        if path is None:
            return "This computer has no Bluetooth."
        why = self.bluez.power_on(path)
        self._wake.set()
        return why

    def forget(self) -> Optional[str]:
        """Remove the pairing on this computer and turn the setting off. The
        iPhone keeps its own half until "Forget This Device" there."""
        base, phone = self._survey()
        self.configure(enabled=False, address="", name="")
        self._drop()
        if phone is None:
            return None
        why = self.bluez.remove(phone["adapter"], phone["path"])
        if why is None:
            _log(f"forgot {phone['name']}")
        return why

    # -- the loop ---------------------------------------------------------
    def _drop(self) -> None:
        with self._lock:
            chan, self._chan = self._chan, None
        if chan is not None:
            chan.close()

    def tick(self) -> None:
        """One round: open the channel if it should be open and isn't, notice
        when it ended, close it when the setting or the pairing went away."""
        if not self._settings["enabled"]:
            self._drop()
            return
        base, phone = self._survey()
        if base != "paired":
            self._drop()
            return
        now = self._clock()
        if self._chan is not None and self._chan_addr != phone["address"]:
            self._drop()
        if self._chan is None:
            if now < self._next_try:
                return
            chan, why = self._open(phone["address"])
            if chan is not None:
                with self._lock:
                    self._chan, self._chan_addr = chan, phone["address"]
                self._retry, self._failing, self.last_error = RETRY_MIN, False, None
                _log(f"connected to {phone['name']}")
            else:
                self.last_error = why
                if not self._failing:
                    _log(f"can't reach {phone['name']}: {why}")
                    self._failing = True
                self._next_try = now + self._retry
                self._retry = min(self._retry * 2, RETRY_MAX)
            return
        why = self._chan.check()
        if why is not None:
            _log(f"link to {phone['name']} ended: {why}")
            self._drop()
            self._next_try = now + RETRY_MIN

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as exc:    # never let the thread die silently
                _log(f"error: {exc!r}")
            # Off: sleep until the setting changes. On: once a second.
            self._wake.wait(1.0 if self._settings["enabled"] else 3600.0)
            self._wake.clear()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="clippy-bluetooth",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._drop()


# -- pairing from Clippy's window -----------------------------------------------

_AGENT_PATH = "/io/github/davidboulay/Clippy/agent"
_AGENT_XML = """<node><interface name='org.bluez.Agent1'>
<method name='Release'/>
<method name='RequestPinCode'><arg type='o' direction='in'/><arg type='s' direction='out'/></method>
<method name='DisplayPinCode'><arg type='o' direction='in'/><arg type='s' direction='in'/></method>
<method name='RequestPasskey'><arg type='o' direction='in'/><arg type='u' direction='out'/></method>
<method name='DisplayPasskey'><arg type='o' direction='in'/><arg type='u' direction='in'/><arg type='q' direction='in'/></method>
<method name='RequestConfirmation'><arg type='o' direction='in'/><arg type='u' direction='in'/></method>
<method name='RequestAuthorization'><arg type='o' direction='in'/></method>
<method name='AuthorizeService'><arg type='o' direction='in'/><arg type='s' direction='in'/></method>
<method name='Cancel'/>
</interface></node>"""

_PAIR_ERRORS = {
    "AuthenticationCanceled": "Pairing was canceled.",
    "AuthenticationRejected": "Pairing was refused.",
    "AuthenticationTimeout": "The iPhone didn't answer in time. Try again.",
    "AuthenticationFailed": (
        "Pairing failed. If the iPhone already lists this computer, tap ⓘ "
        "next to it, choose Forget This Device, then try again."),
    "ConnectionAttemptFailed": (
        "Couldn't reach the iPhone. Keep Settings › Bluetooth open on it "
        "and try again."),
}


class Pairing:
    """Search for a phone and pair it, from the GTK thread.

    ``on_change`` is called (on the GTK thread) whenever ``state`` changes:
      searching   looking; found() lists the phones seen
      pairing     asked the phone
      confirm     both screens show ``code``: answer(True/False)
      done        paired and trusted; ``phone`` is the one
      failed      ``message`` says why
    """

    def __init__(self, on_change: Callable[[], None], bluez: Optional[BlueZ] = None):
        self.bluez = bluez or BlueZ()
        self._on_change = on_change
        self.state = "searching"
        self.message = ""
        self.code = ""
        self.phone: Optional[dict] = None
        self._adapter: Optional[str] = None
        self._agent_id = 0
        self._invocation = None
        self._discovering = False
        self._closed = False

    def _set(self, state: str, message: str = "") -> None:
        self.state, self.message = state, message
        if not self._closed:
            self._on_change()

    def start(self) -> Optional[str]:
        """Register the agent and start searching. None, or why not."""
        from gi.repository import Gio, GLib
        try:
            found = adapters(self.bluez.objects())
        except Unavailable:
            return "Bluetooth isn't available on this computer."
        if not found:
            return "This computer has no Bluetooth."
        self._adapter = found[0][0]
        conn = self.bluez.conn()
        if not self._agent_id:
            info = Gio.DBusNodeInfo.new_for_xml(_AGENT_XML).interfaces[0]
            self._agent_id = conn.register_object(_AGENT_PATH, info, self._on_agent,
                                                  None, None)
            try:
                self.bluez.call("/org/bluez", "org.bluez.AgentManager1",
                                "RegisterAgent",
                                GLib.Variant("(os)", (_AGENT_PATH, "DisplayYesNo")))
            except GLib.Error as exc:
                return _reason(exc)
        try:
            # Classic only: the link Clippy keeps is a classic one, so the
            # pairing has to be made over it.
            self.bluez.call(self._adapter, ADAPTER, "SetDiscoveryFilter",
                            GLib.Variant("(a{sv})", ({"Transport": GLib.Variant("s", "bredr")},)))
            self.bluez.call(self._adapter, ADAPTER, "StartDiscovery")
            self._discovering = True
        except GLib.Error as exc:
            return _reason(exc)
        return None

    def found(self) -> list:
        try:
            return phones(self.bluez.objects(), paired=False)
        except Unavailable:
            return []

    def pair(self, phone: dict) -> None:
        from gi.repository import Gio
        self.phone, self.code = phone, ""
        self._set("pairing")
        self.bluez.conn().call(BLUEZ, phone["path"], DEVICE, "Pair", None, None,
                               Gio.DBusCallFlags.NONE, 90000, None, self._on_paired)

    def _on_paired(self, conn, result) -> None:
        from gi.repository import GLib
        if self._closed:
            return
        try:
            conn.call_finish(result)
        except GLib.Error as exc:
            msg = exc.message or ""
            if "AlreadyExists" not in msg:
                for key, text in _PAIR_ERRORS.items():
                    if key in msg:
                        self._set("failed", text)
                        return
                self._set("failed", "Pairing failed: " + _reason(exc))
                return
        self.bluez.trust(self.phone["path"])
        self._stop_discovery()
        _log(f"paired {self.phone['name']}")
        self._set("done")

    def answer(self, same: bool) -> None:
        inv, self._invocation = self._invocation, None
        if inv is None:
            return
        if same:
            inv.return_value(None)
            self._set("pairing")
        else:
            inv.return_dbus_error("org.bluez.Error.Rejected", "The codes differ")

    def _on_agent(self, _conn, _sender, _path, _iface, method, params, invocation):
        if method == "RequestConfirmation":
            _device, passkey = params.unpack()
            self.code = f"{passkey:06d}"
            self._invocation = invocation
            self._set("confirm")
        elif method in ("RequestAuthorization", "AuthorizeService",
                        "DisplayPasskey", "DisplayPinCode", "Release"):
            if method == "DisplayPasskey":
                self.code = f"{params.unpack()[1]:06d}"
            elif method == "DisplayPinCode":
                self.code = str(params.unpack()[1])
            invocation.return_value(None)
            if method.startswith("Display"):
                self._set("confirm")
        elif method == "Cancel":
            self._invocation = None
            invocation.return_value(None)
        else:   # RequestPinCode / RequestPasskey: typing a code is not offered
            invocation.return_dbus_error("org.bluez.Error.Rejected", "Not supported")

    def _stop_discovery(self) -> None:
        from gi.repository import GLib
        if self._discovering and self._adapter:
            self._discovering = False
            try:
                self.bluez.call(self._adapter, ADAPTER, "StopDiscovery")
            except GLib.Error:
                pass

    def close(self) -> None:
        """Stop searching, drop a pairing in progress, remove the agent."""
        from gi.repository import GLib
        if self._closed:
            return
        self._closed = True
        if self._invocation is not None:
            self._invocation.return_dbus_error("org.bluez.Error.Canceled", "Closed")
            self._invocation = None
        if self.state in ("pairing", "confirm") and self.phone:
            try:
                self.bluez.call(self.phone["path"], DEVICE, "CancelPairing")
            except GLib.Error:
                pass
        self._stop_discovery()
        if self._agent_id:
            try:
                self.bluez.call("/org/bluez", "org.bluez.AgentManager1",
                                "UnregisterAgent", GLib.Variant("(o)", (_AGENT_PATH,)))
            except GLib.Error:
                pass
            self.bluez.conn().unregister_object(self._agent_id)
            self._agent_id = 0


# -- by hand --------------------------------------------------------------------

def main(argv=None) -> int:
    import argparse
    import tempfile
    ap = argparse.ArgumentParser(prog="python -m clippy.btlink",
                                 description="Hold the link to the paired iPhone "
                                             "and print what happens.")
    ap.add_argument("--seconds", type=float, help="stop after this long")
    args = ap.parse_args(argv)
    # A throwaway settings file: this never touches the daemon's setting.
    tmp = Path(tempfile.mkdtemp(prefix="clippy-btlink-")) / "bt.json"
    holder = Holder(path=tmp)
    holder.configure(enabled=True)
    end = time.monotonic() + args.seconds if args.seconds else None
    last = None
    try:
        while end is None or time.monotonic() < end:
            holder.tick()
            st = holder.status()
            line = st["state"] + (f" ({st['name']})" if st["name"] else "")
            if st["last_error"] and st["state"] == "searching":
                line += f": {st['last_error']}"
            if line != last:
                print(time.strftime("%H:%M:%S"), line, flush=True)
                last = line
            time.sleep(1.0)
    except KeyboardInterrupt:
        pass
    finally:
        holder.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
