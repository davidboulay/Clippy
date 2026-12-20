#!/usr/bin/env python3
"""Self-test: starting Clippy is silent, and an update restart opens the panel.

1. The clip already on the clipboard when Clippy starts is captured without
   the copy sound (startup capture and the watcher's first report); a real
   copy afterwards still plays it.
2. The marker an update leaves makes the next start open the panel once; an
   old marker, or none, does not.

Runs in a throwaway XDG home; the clipboard and the sound player are fakes.
"""
import os
import sys
import tempfile
import time

home = tempfile.mkdtemp(prefix="clippy-quiet-test-")
os.environ["XDG_DATA_HOME"] = os.path.join(home, "data")
os.environ["XDG_CONFIG_HOME"] = os.path.join(home, "config")
os.environ.pop("CLIPPY_QUIET_UNTIL", None)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))

from clippy import capture, clipboard, config, settings, sound  # noqa: E402

failures = 0


def ok(cond, label):
    global failures
    print(f"  {'ok  ' if cond else 'FAIL'} {label}")
    if not cond:
        failures += 1


config.ensure_dirs()
settings.set_value("sound_on_copy", True)
played = []
sound.play = lambda *a, **k: played.append(1)
current = {"text": ""}
clipboard.list_types = lambda: ["text/plain;charset=utf-8"]
clipboard.pick_text_type = lambda types: "text/plain;charset=utf-8"
clipboard.pick_html_type = lambda types: None
clipboard.read_text = lambda mime=None: current["text"]


def copy(text, **kw):
    current["text"] = text
    before = len(played)
    capture.capture_current(**kw)
    return len(played) > before


print("1. no copy sound while starting")
ok(not copy("already on the clipboard", quiet=True), "daemon's startup capture is silent")
os.environ[capture.QUIET_ENV] = str(time.time() + 5)
ok(not copy("watcher's first report"), "watcher's report during the quiet window is silent")
os.environ[capture.QUIET_ENV] = str(time.time() - 1)
ok(copy("a real copy afterwards"), "a real copy after the window plays the sound")
os.environ[capture.QUIET_ENV] = "garbage"
ok(copy("another copy"), "a malformed value never mutes copies")
os.environ.pop(capture.QUIET_ENV)

print("2. the panel opens once after an update")
from clippy import daemon  # noqa: E402
ok(daemon._take_updated_marker() is False, "a normal start: no panel")
daemon._mark_updated()
ok(daemon._take_updated_marker() is True, "right after an update: panel opens")
ok(daemon._take_updated_marker() is False, "only once")
daemon._mark_updated()
old = time.time() - daemon._UPDATED_MARKER_MAX_AGE - 5
os.utime(daemon._UPDATED_MARKER, (old, old))
ok(daemon._take_updated_marker() is False, "a stale marker (failed restart) is ignored")

print("3. quiet at login, the panel on any later start")
ok(daemon._started_at_login(8.0, True) is True, "seconds after login: quiet")
ok(daemon._started_at_login(3600.0, True) is False, "launched by hand later: panel")
ok(daemon._started_at_login(3600.0, False) is False, "a restart: panel")
ok(daemon._started_at_login(None, True) is True, "no session clock, first start: quiet")
ok(daemon._started_at_login(None, False) is False, "no session clock, restart: panel")
ok(not daemon._UPDATED_MARKER.exists(), "and removed")

print("FAILED" if failures else "all passed")
sys.exit(1 if failures else 0)
