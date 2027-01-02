#!/usr/bin/env python3
"""The Mac app's rules for a new copy (mac_capture.py): secret copies and
excluded apps are not stored or not synced. Uses a fake pasteboard and a
throwaway history, so it runs anywhere and never touches the real clipboard.

Run:  PYTHONPATH=. python3 scripts/mac_excluded_apps_test.py
"""
import os
import pathlib
import sys
import tempfile

_TMP = tempfile.mkdtemp(prefix="clippy-mac-excl-")
os.environ["XDG_DATA_HOME"] = os.environ["XDG_CONFIG_HOME"] = _TMP
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from clippy import backends, clipboard, exclusions, mac_capture, mac_source  # noqa: E402
from clippy import settings, storage  # noqa: E402
from clippy.backends.mac import _TEXT, MacBackend  # noqa: E402
from clippy.sync import SyncEngine  # noqa: E402

FAILURES = []


def check(name, got, want):
    if got != want:
        FAILURES.append(f"{name}: got {got!r}, want {want!r}")
    print(f"  {'ok  ' if got == want else 'FAIL'} {name}")


class FakePasteboard:
    def __init__(self, text, *marks, item_marks=()):
        self.reps = {_TEXT: text, **{m: "" for m in marks}}
        self.item_marks = item_marks

    def types(self):
        return list(self.reps)

    def stringForType_(self, uti):
        return self.reps.get(uti)

    def dataForType_(self, _uti):
        return None

    def propertyListForType_(self, _uti):
        return None

    def pasteboardItems(self):
        marks = self.item_marks

        class Item:
            def types(self):
                return list(marks)

            def stringForType_(self, _uti):
                return None
        return [Item()]


backend = MacBackend.__new__(MacBackend)
backends.get_backend = clipboard.get_backend = mac_capture.get_backend = lambda: backend
sent = []


def copy(text, *marks, app="com.example.editor", **kw):
    backend._pb = FakePasteboard(text, *marks, **kw)
    sent.clear()
    return mac_capture.handle_copy(app, sent.append)


storage.init_db() if hasattr(storage, "init_db") else None
settings.set_value("usage_stats", False)

eid = copy("plain words")
check("a normal copy is stored and sent", (bool(eid), sent), (True, [eid]))
check("its app is remembered", mac_source.get(eid), "com.example.editor")

before = storage.count()
for mark in ("org.nspasteboard.ConcealedType", "org.nspasteboard.TransientType",
             "com.agilebits.onepassword"):
    check(f"{mark} is skipped", (copy("hunter2 " + mark, mark), sent), (None, []))
check("a mark on a pasteboard item counts too",
      copy("hunter2 item", item_marks=("org.nspasteboard.ConcealedType",)), None)
check("nothing secret reached the history", storage.count(), before)
settings.set_value("skip_secret_copies", False)
check("with the switch off it is kept",
      bool(copy("kept on purpose", "org.nspasteboard.ConcealedType")), True)
settings.set_value("skip_secret_copies", True)

exclusions.set_rule("com.example.vault", "Vault", "ignore")
check("an ignored app is not stored or sent",
      (copy("from the vault", app="com.example.vault"), sent), (None, []))
check("bundle ids match in any case",
      copy("from the vault 2", app="com.Example.Vault"), None)
check("an iPhone copy is not blamed on the app in front",
      bool(copy("from the phone", "com.apple.is-remote-clipboard",
                app="com.example.vault")), True)

exclusions.set_rule("com.example.notes", "Notes", "local")
eid = copy("stays on this Mac", app="com.example.notes")
entry = storage.get(eid)
check("a kept-here app is stored and marked", entry.local_only, True)
engine = SyncEngine.__new__(SyncEngine)
engine._seen_has = lambda _h: (_ for _ in ()).throw(AssertionError("would be sent"))
engine._broadcast_entry(entry)
print("  ok   sync leaves the marked clip alone")

old = copy("already in history")
check("an excluded app putting a clip back changes nothing",
      (copy("already in history", app="com.example.notes"), storage.get(old).local_only),
      (None, False))

print()
if FAILURES:
    print("\n".join(FAILURES))
    sys.exit(1)
print("OK: secret copies and excluded apps on the Mac")
