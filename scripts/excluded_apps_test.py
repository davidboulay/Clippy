#!/usr/bin/env python3
"""Excluded apps: where a clip came from, and what the capture hook does with it.

Covers the parts that decide (sources.py's unit and helper parsing,
exclusions.py's rules, the _store hook's choices) with the clipboard, IPC and
detection stubbed, against a throwaway history database in a temporary
XDG_DATA_HOME. Safe to run on a working desktop: nothing touches the real
clipboard or the running daemon."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="clippy-excl-")
os.environ["XDG_DATA_HOME"] = _TMP
os.environ["XDG_CONFIG_HOME"] = _TMP
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from clippy import (capture, cli, clipboard, exclusions, ipc, settings,  # noqa: E402
                    sources, storage)

FAILURES = []


def check(name, got, want):
    ok = got == want
    if not ok:
        FAILURES.append(f"{name}: got {got!r}, want {want!r}")
    print(f"  {'ok  ' if ok else 'FAIL'} {name}")


print("unit names → app")
for unit, want in [
    ("handy.service", "handy"),
    ("app-bitwarden@autostart.service", "bitwarden"),
    ("app-com.google.Chrome-330337.scope", "com.google.Chrome"),
    ("app-ghostty-surface-transient-1622145.scope", "ghostty-surface-transient"),
    ("app-flatpak-com.rtosta.zapzap-2007142099.scope", "com.rtosta.zapzap"),
    ("app-claude\\x2dhere@28cdf89bd00944cb897f9b6873b322f6.service", "claude-here"),
    ("app-dbus\\x2d:1.1\\x2dorg.kde.kwalletd6.slice", None),
    ("app-gnome-org.gnome.Nautilus-4242.scope", "org.gnome.Nautilus"),
]:
    check(unit, sources.unit_app(unit), want)

print("helpers that serve the clipboard (not the primary selection)")
for args, want in [
    (["wl-copy", "--", "hello"], True),
    (["wl-copy", "--primary", "--", "hello"], False),
    (["wl-copy", "-p"], False),
    (["xclip", "-selection", "clipboard"], True),
    (["xclip", "-sel", "c", "-o"], False),
    (["xclip"], False),
    (["xsel", "-b", "-i"], True),
    (["xsel", "-p"], False),
]:
    check(" ".join(args), sources._serves_clipboard(args[0], args), want)

print("Clippy's own clipboard writes")
_real = (sources.helper_owner, sources._pid_unit)
sources.helper_owner = lambda text=None: 4242
units = {4242: "app-ghostty-surface-transient-1.scope", os.getpid(): "app-ghostty-surface-transient-1.scope"}
sources._pid_unit = lambda pid: units.get(pid)
check("same unit as Clippy: Clippy, not the terminal", sources.detect()["id"], "clippy")
units[4242] = "handy.service"
check("another unit: that app", sources.detect()["id"], "handy")
sources.helper_owner, sources._pid_unit = _real

print("rules")
exclusions.set_rule("handy", "Handy", "local")
exclusions.set_rule("bitwarden", "Bitwarden", "ignore")
check("handy is local", exclusions.rule_for("handy"), "local")
check("case-insensitive", exclusions.rule_for("Bitwarden"), "ignore")
check("not excluded", exclusions.rule_for("com.mitchellh.ghostty"), None)
check("no app", exclusions.rule_for(None), None)
exclusions.set_rule("handy", "Handy", "ignore")
check("mode changed, no duplicate", [i["mode"] for i in exclusions.load()
                                     if i["id"] == "handy"], ["ignore"])
exclusions.set_rule("bitwarden", "Bitwarden", None)
check("removed", exclusions.rule_for("bitwarden"), None)
check("clippy is never a source", sources.is_self("clippy"), True)


# -- the capture hook ------------------------------------------------------------
class Hook:
    """Runs cli._cmd_store with a fake clipboard, source and daemon."""

    def __init__(self):
        self.sent = []
        ipc.send = lambda cmd, timeout=5.0: (self.sent.append(cmd), "ok")[1]
        cli._send_current = lambda eid: (self.sent.append(f"_current {eid}"), True)[1]
        self.text = ""
        self.app = None
        clipboard.list_types = lambda: ["text/plain;charset=utf-8", "text/plain"]
        clipboard.pick_image_type = lambda types: None
        clipboard.pick_text_type = lambda types: "text/plain;charset=utf-8"
        clipboard.pick_html_type = lambda types: None
        clipboard.read_file_paths = lambda types: []
        clipboard.read_text = lambda mime=None: self.text
        sources.detect = lambda text=None: {"id": self.app, "via": "test"} if self.app else None
        capture._should_play_sound = lambda eid: False
        sys.stdin = open(os.devnull)

    def copy(self, text, app, state="data"):
        self.text, self.app, self.sent = text, app, []
        os.environ["CLIPBOARD_STATE"] = state
        cli._cmd_store()
        return self.sent

    @staticmethod
    def entry(text):
        import hashlib
        eid = storage.find_by_hash(hashlib.sha256(text.encode()).hexdigest(), "text")
        return storage.get(eid) if eid else None


h = Hook()
settings.set_value("excluded_apps", [])

print("hook: nothing excluded")
sent = h.copy("from ghostty", "com.mitchellh.ghostty")
e = h.entry("from ghostty")
check("stored with its source", (e.source_app, e.local_only), ("com.mitchellh.ghostty", False))
check("broadcast", any(s.startswith("_broadcast") for s in sent), True)
check("iPhone ping", any(s.startswith("iphone-announce") for s in sent), True)

print("hook: a put-back from an app that isn't excluded")
sent = h.copy("from ghostty", "handy")
check("first source kept", h.entry("from ghostty").source_app, "com.mitchellh.ghostty")

print("hook: Handy set to Keep here only")
exclusions.set_rule("handy", "Handy", "local")
before = h.entry("from ghostty").created_at
sent = h.copy("dictated words", "handy")
e = h.entry("dictated words")
check("kept, marked local", (e is not None, e.local_only, e.source_app), (True, True, "handy"))
check("no broadcast", any(s.startswith("_broadcast") for s in sent), False)
check("no iPhone ping", any(s.startswith("iphone-announce") for s in sent), False)
sent = h.copy("from ghostty", "handy")          # Handy puts the old clip back
check("put-back: entry not bumped", h.entry("from ghostty").created_at, before)
check("put-back: only _current", [s.split()[0] for s in sent], ["_current"])
check("put-back: not marked local", h.entry("from ghostty").local_only, False)

print("hook: Handy set to Don't keep")
exclusions.set_rule("handy", "Handy", "ignore")
sent = h.copy("never stored", "handy")
check("not stored", h.entry("never stored"), None)
check("told the keeper", sent, ["_forget uncaptured"])

print("hook: Clippy's own paste of a kept-here clip")
sent = h.copy("dictated words", "clippy")
check("still local", h.entry("dictated words").local_only, True)
check("source unchanged", h.entry("dictated words").source_app, "handy")

print("hook: a clip marked secret")
sent = h.copy("hunter2", "bitwarden", state="sensitive")
check("not stored", h.entry("hunter2"), None)
check("never put back", sent, ["_forget sensitive"])
settings.set_value("skip_secret_copies", False)
sent = h.copy("hunter2", "bitwarden", state="sensitive")
check("switch off: stored", h.entry("hunter2") is not None, True)
check("switch off: no iPhone ping", any(s.startswith("iphone-announce") for s in sent), False)

print("sync and iPhone skip local clips")
from clippy import iphone, sync  # noqa: E402

latest = iphone._latest_entry()
check("Get from Clippy skips the local clip", latest.text != "dictated words", True)
sent_entries = []
eng = sync.SyncEngine.__new__(sync.SyncEngine)
eng._seen_has = lambda h_: (sent_entries.append(h_), True)[1]
eng._broadcast_entry(h.entry("dictated words"))
check("sync never looks at it", sent_entries, [])

if FAILURES:
    print("\n" + "\n".join(FAILURES))
    sys.exit(1)
print("\nall ok")
