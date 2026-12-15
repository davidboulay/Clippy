"""Apps whose copies Clippy leaves alone (Settings → History → Excluded apps).

Each excluded app has one of two modes:

* ``ignore``: its copies are not kept in history and not synced;
* ``local``: its copies are kept in history on this computer, but never sent
  to other computers or to the iPhone. The entry is marked ``local_only`` in
  storage, and every way out (sync, the iPhone ping, "Get from Clippy")
  checks that mark.

Dictation tools such as Handy paste by putting the text on the clipboard,
pressing Ctrl+V and then putting the previous clip back. That put-back comes
from the excluded app too, but it is a clip you already had: when an excluded
app puts something on the clipboard that is already in history, Clippy leaves
the entry as it is (no move to the front, no sync).

Password managers that mark a copy as secret are skipped whatever this list
says (see cli._cmd_store). GTK-free: the capture hook imports this.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from . import settings

MODES = (("ignore", "Don't save or sync"), ("local", "Save, but don't sync"))
MODE_HELP = {
    "ignore": "Not saved in Clippy's history and not sent to your other devices.",
    "local": "Saved in Clippy's history on this computer. Not sent to your other "
             "computers or your iPhone.",
}


def load() -> List[Dict[str, str]]:
    items = settings.get("excluded_apps") or []
    out = []
    for it in items:
        if isinstance(it, dict) and it.get("id") and it.get("mode") in dict(MODES):
            out.append({"id": str(it["id"]), "name": str(it.get("name") or it["id"]),
                        "mode": it["mode"]})
    return out


def save(items: List[Dict[str, str]]) -> None:
    settings.set_value("excluded_apps", items)


def rule_for(app_id: Optional[str]) -> Optional[str]:
    """"ignore", "local", or None when the app isn't excluded."""
    if not app_id:
        return None
    low = app_id.lower()
    for it in load():
        if it["id"].lower() == low:
            return it["mode"]
    return None


def set_rule(app_id: str, name: str, mode: Optional[str]) -> None:
    """Add or change an app's mode; ``mode=None`` removes it."""
    items = [it for it in load() if it["id"].lower() != app_id.lower()]
    if mode:
        items.append({"id": app_id, "name": name, "mode": mode})
    save(items)
