#!/usr/bin/env python3
"""Self-test: SIGTERM ends Clippy's GTK main loop, so its cleanup runs.

With the handler at PRIORITY_HIGH, Gtk.main() hung on Wayland in about 8 of 10
tries, after the loop had ended, and systemd had to kill Clippy.

1. The handler is not registered above GDK's own priority (fake GTK, so this
   also runs where GTK is not installed).
2. Real GTK: several processes get a SIGTERM while the loop is idle, and one
   gets it before the loop runs. All must end. Skipped without GTK or a
   display; only a Wayland display can show the hang. No window is opened.
"""
import os
import signal
import subprocess
import sys
import time
import types

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
TRIES = 10

CHILD = """
import os, signal, sys, threading, time
import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk
if not Gtk.init_check()[0]:
    sys.exit(77)
from clippy.daemon import _quit_on_sigterm
_quit_on_sigterm()
def stop(): os.kill(os.getpid(), signal.SIGTERM)
if sys.argv[1] == "early":
    stop(); time.sleep(0.2)
else:
    threading.Timer(0.5 + int(sys.argv[1]) * 0.03, stop).start()
Gtk.main()
print("ended", flush=True)
os._exit(0)
"""

failures = 0


def ok(cond, label):
    global failures
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        failures += 1


def check_priority():
    """Lower numbers run first; GDK's events are at 0 (PRIORITY_DEFAULT)."""
    from clippy import daemon
    calls, quits = [], []
    glib = types.SimpleNamespace(
        PRIORITY_HIGH=-100, PRIORITY_DEFAULT=0, PRIORITY_DEFAULT_IDLE=200,
        unix_signal_add=lambda prio, sig, fn: calls.append((prio, sig, fn)))
    gtk = types.SimpleNamespace(main_quit=lambda: quits.append(1))
    repo = types.ModuleType("gi.repository")
    repo.GLib, repo.Gtk = glib, gtk
    gi = types.ModuleType("gi")
    gi.repository = repo
    saved = {k: sys.modules.get(k) for k in ("gi", "gi.repository")}
    sys.modules.update({"gi": gi, "gi.repository": repo})
    try:
        daemon._quit_on_sigterm()
    finally:
        for name, mod in saved.items():
            if mod is None:
                del sys.modules[name]
            else:
                sys.modules[name] = mod
    ok([c[1] for c in calls] == [signal.SIGTERM], "SIGTERM has one handler")
    ok(calls[0][0] >= glib.PRIORITY_DEFAULT,
       "the handler does not run ahead of GDK's own events")
    ok(calls[0][2]() is True and quits == [1],
       "it quits the loop and stays for a second SIGTERM")


def check_real():
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY")):
        print("  skip real GTK: no display here")
        return
    try:
        import gi
        gi.require_version("Gtk", "3.0")
    except (ImportError, ValueError):
        print("  skip real GTK: not installed here")
        return
    env = dict(os.environ, PYTHONPATH=ROOT, PYTHONWARNINGS="ignore")
    kids = [(name, subprocess.Popen(
        [sys.executable, "-c", CHILD, name], env=env, text=True,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL))
        for name in [str(i) for i in range(TRIES)] + ["early"]]
    ended = {}
    deadline = time.monotonic() + 8      # for all of them together
    for name, kid in kids:
        try:
            out, _ = kid.communicate(
                timeout=max(0.1, deadline - time.monotonic()))
            ended[name] = None if kid.returncode == 77 else "ended" in out
        except subprocess.TimeoutExpired:
            kid.kill()
            kid.communicate()
            ended[name] = False
    if None in ended.values():
        print("  skip real GTK: the display can't be opened")
        return
    early = ended.pop("early")
    ok(all(ended.values()),
       f"the loop ends on SIGTERM ({sum(ended.values())} of {TRIES} times)")
    ok(early, "a SIGTERM before the loop runs is not lost")


check_priority()
check_real()
print("FAILED" if failures else "OK")
sys.exit(1 if failures else 0)
