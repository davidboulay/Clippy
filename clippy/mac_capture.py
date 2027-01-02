"""What the Mac app does with a new copy: skip it, keep it here, or keep and sync it.

The Mac side of what ``cli._cmd_store`` does on Linux, with the same settings:
``skip_secret_copies`` and the excluded apps (exclusions.py). On a Mac the app a
copy came from is the one in front when the clipboard changed. AppKit-free, so
CI can test it on Linux.
"""
from __future__ import annotations

from typing import Callable, Optional

from . import capture, debuglog, exclusions, mac_source, settings, storage
from .backends import get_backend


def handle_copy(app: Optional[str],
                broadcast: Optional[Callable[[int], None]] = None) -> Optional[int]:
    """Store the current clipboard and sync it, unless a rule says otherwise.
    Returns the entry's id, or None when nothing was stored.

    Errors are left to the caller on purpose: if a check fails, the copy is not
    stored, rather than stored unchecked."""
    backend = get_backend()
    if settings.get("skip_secret_copies") and backend.is_secret():
        debuglog.log("store.secret_skipped")
        return None
    if backend.is_remote():
        app = None          # Universal Clipboard: copied on another Apple device
    rule = exclusions.rule_for(app)
    if rule:
        import hashlib
        text = capture.peek_text()
        if text and storage.find_by_hash(
                hashlib.sha256(text.encode("utf-8")).hexdigest(), "text") is not None:
            # An excluded app put back a clip that is already in history, as
            # dictation tools do after they paste. Leave the entry as it is.
            debuglog.log("store.excluded_putback", app=app)
            return None
        if rule == "ignore":
            debuglog.log("store.excluded_ignored", app=app)
            return None
    entry_id = capture.capture_current()
    if not entry_id:
        return None
    if app:
        mac_source.record(entry_id, app)
    if rule == "local":
        # Set before the broadcast: _broadcast_entry checks this mark.
        storage.set_source(entry_id, None, local_only=True)
        debuglog.log("store.excluded_local", app=app, id=entry_id)
    if broadcast is not None:
        broadcast(entry_id)
    return entry_id
