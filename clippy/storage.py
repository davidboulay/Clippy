"""Persistent clipboard history backed by SQLite.

Text is stored inline (with an optional rich-text/html copy); images are
written to ``IMAGE_DIR`` and referenced by path. Entries are de-duplicated by
content hash: re-copying something already present bumps it to the top.

GTK-free so the ``_store`` subprocess stays lightweight.
"""
from __future__ import annotations

import hashlib
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional

from . import config, settings

# De-duplication is scoped to (kind, hash), not hash alone. The same bytes can
# legitimately be two different clips: copy a picture in a browser and you get an
# image entry, copy the file it was saved to and you get a file entry — identical
# content, but recovering one hands over raw bytes and the other hands over a
# file reference. With a table-wide UNIQUE(hash) the second copy silently
# de-duplicated into the first, so the file copy produced no file entry and
# pasting it dropped image bytes where a file was expected.
#
# The hash column itself stays the plain sha256 of the content: the X11 owner
# recognises its own publish echoing back by comparing that digest against what
# it published (see x11clip.note_published), so namespacing the digest itself
# would silently break echo detection.
_SCHEMA = """
CREATE TABLE IF NOT EXISTS entries (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT    NOT NULL,            -- 'text' | 'image' | 'file'
    text        TEXT,                        -- plain text (text entries)
    html        TEXT,                        -- rich text, if the source had it
    mime        TEXT,                        -- source MIME type
    image_path  TEXT,                        -- blob file path (image/file entries)
    filename    TEXT,                        -- original name (file entries)
    group_id    TEXT,                        -- files copied together share it
    group_pos   INTEGER,                     -- order within that copy
    source_app  TEXT,                        -- app it was copied from, if known
    local_only  INTEGER NOT NULL DEFAULT 0,  -- never synced (an excluded app)
    hash        TEXT    NOT NULL,            -- sha256 of content
    size        INTEGER NOT NULL DEFAULT 0,  -- bytes
    pinned      INTEGER NOT NULL DEFAULT 0,
    created_at  REAL    NOT NULL,
    UNIQUE (kind, hash)
);
CREATE INDEX IF NOT EXISTS idx_entries_order
    ON entries (pinned DESC, created_at DESC);
"""


@dataclass
class Entry:
    id: int
    kind: str
    text: Optional[str]
    html: Optional[str]
    mime: Optional[str]
    image_path: Optional[str]
    pinned: bool
    size: int
    created_at: float
    filename: Optional[str] = None
    hash: Optional[str] = None
    group_id: Optional[str] = None
    group_pos: Optional[int] = None
    group_size: int = 1
    source_app: Optional[str] = None
    local_only: bool = False

    @property
    def is_image(self) -> bool:
        return self.kind == "image"

    @property
    def is_group(self) -> bool:
        """Several files copied together, shown and recovered as one clip."""
        return self.kind == "file" and bool(self.group_id) and self.group_size > 1

    @property
    def file_label(self) -> str:
        """The footer name: ``a.zip`` or ``a.zip + 2 more`` for a group."""
        name = self.filename or ""
        if self.is_group:
            return f"{name} + {self.group_size - 1} more"
        return name

    @property
    def is_file(self) -> bool:
        return self.kind == "file"

    @property
    def has_formatting(self) -> bool:
        return bool(self.html)


class StorageError(OSError):
    """A database failure, raised as an OSError so existing callers catch it.

    ``sqlite3.OperationalError`` is *not* an ``OSError``, so a locked or corrupt
    database sailed straight through every ``except OSError`` guard around a
    storage call and out through whatever was above it — killing a capture, an
    IPC handler, or the retention sweep with a traceback nobody saw. The
    database is a file, callers already treat storage as file I/O, so failures
    are surfaced in the shape they already handle."""


def _connect() -> sqlite3.Connection:
    config.ensure_dirs()
    conn = sqlite3.connect(config.DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(_SCHEMA)
    _migrate(conn)
    return conn


def _migrate(conn: sqlite3.Connection) -> None:
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(entries)")}
    if "html" not in cols:
        conn.execute("ALTER TABLE entries ADD COLUMN html TEXT")
    if "filename" not in cols:
        conn.execute("ALTER TABLE entries ADD COLUMN filename TEXT")
    _widen_hash_uniqueness(conn)
    # After the rebuild above, which recreates the table without these: a legacy
    # database has no groups yet, so nothing is lost by adding them last.
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(entries)")}
    if "group_id" not in cols:
        conn.execute("ALTER TABLE entries ADD COLUMN group_id TEXT")
    if "group_pos" not in cols:
        conn.execute("ALTER TABLE entries ADD COLUMN group_pos INTEGER")
    if "source_app" not in cols:
        conn.execute("ALTER TABLE entries ADD COLUMN source_app TEXT")
    if "local_only" not in cols:
        conn.execute("ALTER TABLE entries ADD COLUMN local_only INTEGER NOT NULL DEFAULT 0")


def _widen_hash_uniqueness(conn: sqlite3.Connection) -> None:
    """Move a legacy table-wide UNIQUE(hash) to UNIQUE(kind, hash).

    SQLite can't alter a constraint in place, so this is the documented
    rebuild: create the table with the new shape, copy the rows, swap the names.
    Rows can't collide under the wider key — they were unique on `hash` alone,
    which is strictly stronger — so the copy cannot lose an entry. Wrapped in a
    transaction, and skipped entirely once done, so it runs at most once per
    database and leaves history untouched if anything fails."""
    sql = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type='table' AND name='entries'"
    ).fetchone()
    if not sql or "UNIQUE (kind, hash)" in (sql["sql"] or ""):
        return                      # already the new shape (or no table yet)
    if "UNIQUE" not in (sql["sql"] or ""):
        return                      # no uniqueness to widen
    try:
        conn.executescript("""
            BEGIN;
            CREATE TABLE entries_migrating (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                kind        TEXT    NOT NULL,
                text        TEXT,
                html        TEXT,
                mime        TEXT,
                image_path  TEXT,
                filename    TEXT,
                hash        TEXT    NOT NULL,
                size        INTEGER NOT NULL DEFAULT 0,
                pinned      INTEGER NOT NULL DEFAULT 0,
                created_at  REAL    NOT NULL,
                UNIQUE (kind, hash)
            );
            INSERT INTO entries_migrating
                (id, kind, text, html, mime, image_path, filename,
                 hash, size, pinned, created_at)
                SELECT id, kind, text, html, mime, image_path, filename,
                       hash, size, pinned, created_at FROM entries;
            DROP TABLE entries;
            ALTER TABLE entries_migrating RENAME TO entries;
            CREATE INDEX IF NOT EXISTS idx_entries_order
                ON entries (pinned DESC, created_at DESC);
            COMMIT;
        """)
    except sqlite3.Error:
        try:
            conn.execute("ROLLBACK")
        except sqlite3.Error:
            pass
        # Keeping the old constraint costs an occasional cross-kind de-dupe;
        # a half-migrated history would cost the history.
        from . import debuglog
        debuglog.log("storage.migrate_failed", step="widen_hash_uniqueness")


def _row_to_entry(row: sqlite3.Row) -> Entry:
    keys = row.keys()
    return Entry(
        id=row["id"],
        kind=row["kind"],
        text=row["text"],
        html=row["html"] if "html" in row.keys() else None,
        mime=row["mime"],
        image_path=row["image_path"],
        pinned=bool(row["pinned"]),
        size=row["size"],
        created_at=row["created_at"],
        filename=row["filename"] if "filename" in row.keys() else None,
        hash=row["hash"] if "hash" in row.keys() else None,
        group_id=row["group_id"] if "group_id" in keys else None,
        group_pos=row["group_pos"] if "group_pos" in keys else None,
        group_size=(row["group_size"] or 1) if "group_size" in keys else 1,
        source_app=row["source_app"] if "source_app" in keys else None,
        local_only=bool(row["local_only"]) if "local_only" in keys else False,
    )


# Every read that builds an Entry selects through this, so group_size is always
# filled in: how many entries share the row's group (1 when it has none).
_SELECT = """SELECT entries.*,
    CASE WHEN entries.group_id IS NULL THEN 1 ELSE
        (SELECT COUNT(*) FROM entries g WHERE g.group_id = entries.group_id)
    END AS group_size
    FROM entries"""

# A group is listed once, by its first member still present. MIN rather than
# "group_pos = 0" so a group whose first file was pruned or deleted on its own
# doesn't vanish from history with the rest still stored.
_GROUP_HEAD = """(entries.group_id IS NULL OR entries.group_pos =
    (SELECT MIN(g.group_pos) FROM entries g WHERE g.group_id = entries.group_id))"""


def add_text(text: str, mime: str = "text/plain", html: Optional[str] = None) -> Optional[int]:
    """Store a text entry (or bump an existing identical one). Returns id."""
    if not text or not text.strip():
        return None
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    now = time.time()
    with _connect() as conn:
        # Deliberately NOT an `ON CONFLICT(...)` upsert. That clause has to name
        # a constraint that exists, which welds this query to one schema version:
        # a database migrated to UNIQUE(kind, hash) makes `ON CONFLICT(hash)`
        # raise OperationalError on *every* text capture, so an older build
        # sharing the same history file — an interrupted upgrade, a downgrade, a
        # daemon still running from the previous package — stops recording
        # anything at all. Insert-then-handle-collision needs no constraint name
        # and works against either shape.
        existing = conn.execute(
            "SELECT id, html FROM entries WHERE kind='text' AND hash=?", (digest,)
        ).fetchone()
        if existing:
            # Keep the existing html when the new capture has none. This looks
            # like a bug — re-copying the same sentence from a plain editor
            # leaves the formatting from an earlier rich copy attached, so "Copy
            # with formatting" offers markup that didn't come from this copy.
            # Overwriting is worse: recovering a rich clip as plain text (what
            # the always-plain-text setting does) comes straight back as a
            # capture with no html flavor, and would erase the formatting the
            # entry was kept for. Stale markup is cosmetic; deleting the user's
            # formatting is not.
            conn.execute(
                "UPDATE entries SET created_at=?, html=COALESCE(?, html), mime=?"
                " WHERE id=?",
                (now, html, mime, existing["id"]),
            )
            _prune_count(conn)
            return existing["id"]
        row_id = _insert_or_bump(
            conn,
            """INSERT INTO entries (kind, text, html, mime, hash, size, created_at)
               VALUES ('text', ?, ?, ?, ?, ?, ?)""",
            (text, html, mime, digest, len(text.encode("utf-8")), now),
            "text", digest, now,
        )
        _prune_count(conn)
        return row_id




_IMAGE_EXTS = {
    "image/jpeg": "jpg", "image/jpg": "jpg", "image/webp": "webp",
    "image/gif": "gif", "image/bmp": "bmp", "image/tiff": "tiff",
    "image/avif": "avif", "image/heif": "heic", "image/heic": "heic",
    "image/svg+xml": "svg", "image/x-icon": "ico",
}


def add_image(data: bytes, mime: str = "image/png") -> Optional[int]:
    """Store an image entry. The bytes are written to a file in IMAGE_DIR."""
    if not data:
        return None
    if len(data) > config.MAX_IMAGE_BYTES:
        from . import debuglog
        debuglog.log("storage.image_too_big", bytes=len(data),
                     cap=config.MAX_IMAGE_BYTES)
        return None
    kind = "image"
    digest = hashlib.sha256(data).hexdigest()
    now = time.time()
    ext = _IMAGE_EXTS.get((mime or "").split(";")[0].strip().lower(), "png")
    path = config.IMAGE_DIR / f"{digest}.{ext}"
    with _connect() as conn:
        existing = conn.execute(
            "SELECT id FROM entries WHERE kind=? AND hash=?", (kind, digest)
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE entries SET created_at=? WHERE id=?", (now, existing["id"])
            )
            return existing["id"]
        if not path.exists():
            path.write_bytes(data)
        row_id = _insert_or_bump(
            conn,
            """INSERT INTO entries (kind, mime, image_path, hash, size, created_at)
               VALUES ('image', ?, ?, ?, ?, ?)""",
            (mime, str(path), digest, len(data), now),
            kind, digest, now,
        )
        _prune_count(conn)
        return row_id


def _insert_or_bump(conn: sqlite3.Connection, sql: str, params: tuple,
                    kind: str, digest: str, now: float) -> Optional[int]:
    """Run an INSERT that may collide on the UNIQUE content hash, and return the
    row's id either way.

    The check-then-insert above is not atomic across processes, and two of them
    genuinely race: the daemon snapshots the clipboard at startup while the
    ``wl-paste --watch`` hook it just spawned fires for the same selection. The
    loser used to raise IntegrityError out of capture, so that copy was lost.
    Treat a collision as what it is — the same content, already stored — and
    bump it to the front like any re-copy. Scoped by ``kind``: the same bytes
    are allowed to exist once as an image and once as a file."""
    try:
        cur = conn.execute(sql, params)
        return cur.lastrowid
    except sqlite3.IntegrityError:
        conn.execute("UPDATE entries SET created_at=? WHERE kind=? AND hash=?",
                     (now, kind, digest))
        row = conn.execute("SELECT id FROM entries WHERE kind=? AND hash=?",
                           (kind, digest)).fetchone()
        return row["id"] if row else None


def _blob_ext(name: str, mime: str) -> str:
    """Pick a file extension for a content-addressed blob: prefer the original
    name's extension, else derive one from the MIME type. The blob is named
    ``<sha256><ext>`` so that when the file is later put back on the clipboard
    (its path's basename), it carries the right extension and apps recognize the
    type — even when the source had no usable filename (e.g. a copied screenshot)."""
    import mimetypes
    import os
    ext = os.path.splitext(name or "")[1]
    if not ext and mime:
        ext = mimetypes.guess_extension(mime.split(";")[0].strip()) or ""
    return ext


def add_file(data: bytes, name: str, mime: str = "application/octet-stream") -> Optional[int]:
    """Store an arbitrary file entry. Bytes written to FILE_DIR, original name kept."""
    if not data or len(data) > config.SYNC_MAX_CEILING:
        return None
    kind = "file"
    digest = hashlib.sha256(data).hexdigest()
    now = time.time()
    path = config.FILE_DIR / (digest + _blob_ext(name, mime))   # content-addressed blob
    with _connect() as conn:
        existing = conn.execute(
            "SELECT id FROM entries WHERE kind=? AND hash=?", (kind, digest)
        ).fetchone()
        if existing:
            conn.execute(
                "UPDATE entries SET created_at=? WHERE id=?", (now, existing["id"])
            )
            return existing["id"]
        if not path.exists():
            path.write_bytes(data)
        row_id = _insert_or_bump(
            conn,
            """INSERT INTO entries (kind, text, mime, image_path, filename, hash, size, created_at)
               VALUES ('file', ?, ?, ?, ?, ?, ?, ?)""",
            (name, mime, str(path), name, digest, len(data), now),
            kind, digest, now,
        )
        _prune_count(conn)
        return row_id


# A file manager's "same name already here" suffix: "Typora (1).dmg", "a (2)".
_COPY_SUFFIX = re.compile(r" \(\d+\)(?=\.[^.]+$|$)")


def _plain_name(name: str) -> str:
    """``name`` without a trailing " (n)" copy suffix (before the extension)."""
    return _COPY_SUFFIX.sub("", name, count=1)


def add_file_from_path(src: str, name: str,
                       mime: str = "application/octet-stream",
                       group_id: Optional[str] = None,
                       group_pos: Optional[int] = None) -> Optional[int]:
    """Store a copied file by streaming it (no full in-RAM read, so 2 GB works).

    ``group_id``/``group_pos`` tie the files of one multi-file copy together.
    A file already in history takes the new copy's grouping (or none), since a
    file belongs to whichever copy it was last part of.

    The same file can also appear twice in ONE copy: Finder's "Typora (1).dmg"
    beside "Typora.dmg", same bytes. It stays one entry at its first position,
    named without the " (n)" suffix whichever of the two came first, so a paste
    on the other machine isn't named "Typora (1).dmg"."""
    import os
    import shutil
    try:
        size = os.path.getsize(src)
    except OSError:
        return None
    if size <= 0 or size > config.SYNC_MAX_CEILING:
        return None
    h = hashlib.sha256()
    with open(src, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    kind = "file"
    digest = h.hexdigest()
    now = time.time()
    path = config.FILE_DIR / (digest + _blob_ext(name, mime))
    with _connect() as conn:
        existing = conn.execute(
            "SELECT id, filename, group_id FROM entries WHERE kind=? AND hash=?",
            (kind, digest)
        ).fetchone()
        if existing and group_id is not None and existing["group_id"] == group_id:
            # A repeat inside the same copy: keep its place, prefer the plain name.
            old_name = existing["filename"] or ""
            if name != old_name and _plain_name(old_name) == name:
                conn.execute("UPDATE entries SET filename=?, text=? WHERE id=?",
                             (name, name, existing["id"]))
            return existing["id"]
        if existing:
            conn.execute(
                "UPDATE entries SET created_at=?, group_id=?, group_pos=? WHERE id=?",
                (now, group_id, group_pos, existing["id"]))
            return existing["id"]
        if not path.exists():
            shutil.copyfile(src, path)
        row_id = _insert_or_bump(
            conn,
            """INSERT INTO entries (kind, text, mime, image_path, filename, hash, size,
                                    created_at, group_id, group_pos)
               VALUES ('file', ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (name, mime, str(path), name, digest, size, now, group_id, group_pos),
            kind, digest, now,
        )
        if row_id is not None and group_id is not None:
            # _insert_or_bump's collision path only bumps created_at.
            conn.execute("UPDATE entries SET group_id=?, group_pos=? WHERE id=?",
                         (group_id, group_pos, row_id))
        _prune_count(conn)
        return row_id


def list_entries(query: str = "", limit: int = config.MAX_HISTORY,
                 pinned: Optional[bool] = None) -> List[Entry]:
    """Return entries newest-first (pinned first). With a query, only matching
    text entries are returned. ``pinned`` filters by pin state: True for pinned
    only, False for unpinned only, None for both."""
    clauses: List[str] = [_GROUP_HEAD]
    params: List[object] = []
    if query:
        clauses.append("kind='text' AND text LIKE ? COLLATE NOCASE")
        params.append(f"%{query}%")
    if pinned is not None:
        clauses.append("pinned=?")
        params.append(1 if pinned else 0)
    where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(limit)
    with _connect() as conn:
        rows = conn.execute(
            f"""{_SELECT}{where}
                ORDER BY pinned DESC, created_at DESC LIMIT ?""",
            params,
        ).fetchall()
    return [_row_to_entry(r) for r in rows]


def count(pinned: Optional[bool] = None) -> int:
    """Number of stored entries (cheap; no row materialization). ``pinned``
    filters by pin state: True for pinned only, False for unpinned only."""
    with _connect() as conn:
        if pinned is None:
            return conn.execute("SELECT COUNT(*) FROM entries").fetchone()[0]
        return conn.execute(
            "SELECT COUNT(*) FROM entries WHERE pinned=?", (1 if pinned else 0,)
        ).fetchone()[0]


def get(entry_id: int) -> Optional[Entry]:
    with _connect() as conn:
        row = conn.execute(f"{_SELECT} WHERE entries.id=?", (entry_id,)).fetchone()
    return _row_to_entry(row) if row else None


def group_members(entry) -> List[Entry]:
    """Every entry of ``entry``'s multi-file copy in copy order, or [entry]."""
    gid = getattr(entry, "group_id", None)
    if not gid:
        return [entry]
    with _connect() as conn:
        rows = conn.execute(
            f"{_SELECT} WHERE entries.group_id=? ORDER BY entries.group_pos, entries.id",
            (gid,)).fetchall()
    return [_row_to_entry(r) for r in rows] or [entry]


def paste_paths(entry) -> List[str]:
    """``paste_path`` for every file of the entry's copy, in copy order."""
    out = []
    for m in group_members(entry):
        p = paste_path(m) if m.is_file else None
        if p:
            out.append(p)
    return out


def find_by_hash(digest: str, kind: str) -> Optional[int]:
    """The id of the entry storing ``digest`` under ``kind``, or None.

    Content lookup across kinds: the same bytes can reach us as an image *and*
    as a file, and the callers need to tell "already in history under another
    kind" apart from "new clip". Keyed (kind, hash) so it rides the UNIQUE
    index rather than scanning."""
    with _connect() as conn:
        row = conn.execute(
            "SELECT id FROM entries WHERE kind=? AND hash=?", (kind, digest)
        ).fetchone()
    return row["id"] if row else None


def paste_path(entry) -> Optional[str]:
    """A filesystem path with the entry's *original* filename, for putting a
    file back on the clipboard. Blobs are stored content-addressed as
    ``<sha256><ext>``, so pasting the blob directly drops a hash-named file. This
    stages a copy under ``<DATA_DIR>/paste/<original name>`` and returns it, so
    the pasted file carries its real name. Falls back to the blob path. Shared by
    the GTK and macOS panels."""
    import os
    import shutil
    blob = getattr(entry, "image_path", None)
    if not blob:
        return None
    name = os.path.basename(entry.filename or "") or os.path.basename(blob)
    try:
        stage = config.PASTE_DIR
        stage.mkdir(parents=True, exist_ok=True)
        dest = stage / name
        # Re-stage unless an identical copy is already there (size match is a
        # cheap proxy — the blob name is the content hash, so same name+size is
        # the same bytes).
        if not dest.exists() or dest.stat().st_size != (entry.size or 0):
            shutil.copyfile(blob, dest)
        return str(dest)
    except OSError:
        return blob


def touch(entry_id: int) -> None:
    """Bump an entry's created_at to now (move it to the front of history) —
    used when an old clip is recovered from the panel."""
    now = time.time()
    with _connect() as conn:
        conn.executemany("UPDATE entries SET created_at=? WHERE id=?",
                         [(now, i) for i in _group_ids(conn, entry_id)])


def set_source(entry_id: int, app_id: Optional[str], local_only: bool = False) -> None:
    """Record which app a clip was first copied from, and mark it as never to be
    synced when that app is set to "Save, but don't sync" (see exclusions.py).

    ``local_only`` only ever turns on here. Clearing it on a later capture of
    the same content would let Clippy's own paste of a kept-here clip (which
    comes back through the capture hook) switch it to synced."""
    with _connect() as conn:
        ids = _group_ids(conn, entry_id)
        if app_id:
            # First source wins. A dictation tool puts your previous clip back
            # after it pastes, and that put-back comes from the tool: without
            # this, a clip you copied in Chrome would turn into a Handy clip.
            conn.executemany("UPDATE entries SET source_app=? WHERE id=?"
                             " AND (source_app IS NULL OR source_app='')",
                             [(app_id, i) for i in ids])
        if local_only:
            conn.executemany("UPDATE entries SET local_only=1 WHERE id=?",
                             [(i,) for i in ids])


def recent_sources(limit: int = 30) -> List[str]:
    """Distinct source apps of recent clips, most recent first."""
    with _connect() as conn:
        rows = conn.execute(
            """SELECT source_app, MAX(created_at) AS t FROM entries
               WHERE source_app IS NOT NULL AND source_app != ''
               GROUP BY source_app ORDER BY t DESC LIMIT ?""", (limit,)).fetchall()
    return [r["source_app"] for r in rows]


def latest_created_at() -> float:
    """Newest created_at across all entries. A cheap change-detector for panels:
    unlike (count, newest-id), this changes when an existing entry is bumped to
    the front (touch / re-copy of a file already in history), so the panel
    rebuilds instead of showing a stale order."""
    with _connect() as conn:
        row = conn.execute("SELECT MAX(created_at) AS m FROM entries").fetchone()
        return row["m"] if row and row["m"] is not None else 0.0


def _group_ids(conn: sqlite3.Connection, entry_id: int) -> List[int]:
    """The entry's id plus those of the rest of its multi-file copy: a group is
    one tile, so deleting or pinning it acts on every file in it."""
    row = conn.execute("SELECT group_id FROM entries WHERE id=?",
                       (entry_id,)).fetchone()
    if not row or not row["group_id"]:
        return [entry_id]
    return [r["id"] for r in conn.execute(
        "SELECT id FROM entries WHERE group_id=?", (row["group_id"],))]


def delete(entry_id: int) -> None:
    with _connect() as conn:
        ids = _group_ids(conn, entry_id)
        rows = conn.execute(
            f"SELECT image_path FROM entries WHERE id IN ({','.join('?' * len(ids))})",
            ids).fetchall()
        conn.executemany("DELETE FROM entries WHERE id=?", [(i,) for i in ids])
    for row in rows:
        if row["image_path"]:
            _maybe_unlink(Path(row["image_path"]))


def toggle_pin(entry_id: int) -> bool:
    with _connect() as conn:
        row = conn.execute(
            "SELECT pinned FROM entries WHERE id=?", (entry_id,)
        ).fetchone()
        if not row:
            return False
        new = 0 if row["pinned"] else 1
        conn.executemany("UPDATE entries SET pinned=? WHERE id=?",
                         [(new, i) for i in _group_ids(conn, entry_id)])
        return bool(new)


def clear(include_pinned: bool = False) -> None:
    with _connect() as conn:
        if include_pinned:
            rows = conn.execute("SELECT image_path FROM entries").fetchall()
            conn.execute("DELETE FROM entries")
        else:
            rows = conn.execute(
                "SELECT image_path FROM entries WHERE pinned=0"
            ).fetchall()
            conn.execute("DELETE FROM entries WHERE pinned=0")
    for r in rows:
        if r["image_path"]:
            _maybe_unlink(Path(r["image_path"]))


def apply_retention() -> int:
    """Delete unpinned entries older than the configured retention. Returns
    the number removed."""
    secs = config.retention_seconds(settings.get("retention"))
    if secs is None:  # "forever"
        return 0
    cutoff = time.time() - secs
    with _connect() as conn:
        stale = conn.execute(
            "SELECT id, image_path FROM entries WHERE pinned=0 AND created_at < ?",
            (cutoff,),
        ).fetchall()
        if stale:
            conn.executemany(
                "DELETE FROM entries WHERE id=?", [(r["id"],) for r in stale]
            )
    for r in stale:
        if r["image_path"]:
            _maybe_unlink(Path(r["image_path"]))
    return len(stale)


def _prune_count(conn: sqlite3.Connection) -> None:
    """Drop the oldest unpinned entries beyond the hard MAX_HISTORY cap."""
    stale = conn.execute(
        """SELECT id, image_path FROM entries WHERE pinned=0
           ORDER BY created_at DESC LIMIT -1 OFFSET ?""",
        (config.MAX_HISTORY,),
    ).fetchall()
    if not stale:
        return
    conn.executemany(
        "DELETE FROM entries WHERE id=?", [(r["id"],) for r in stale]
    )
    for r in stale:
        if r["image_path"]:
            _maybe_unlink(Path(r["image_path"]))


def _maybe_unlink(path: Path) -> None:
    """Remove an image file unless another entry still references it."""
    try:
        with _connect() as conn:
            still = conn.execute(
                "SELECT 1 FROM entries WHERE image_path=? LIMIT 1", (str(path),)
            ).fetchone()
        if not still and path.exists():
            path.unlink()
    except OSError:
        pass


# --------------------------------------------------------------------------- #
# Surface database failures as OSError (see StorageError).
#
# Applied here in one place rather than as a decorator on each function so the
# list of what's covered is visible and can't drift: every entry point a caller
# outside this module uses goes through the same translation.
# --------------------------------------------------------------------------- #
def _as_os_error(fn):
    import functools

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except sqlite3.Error as exc:
            from . import debuglog
            debuglog.log("storage.db_error", fn=fn.__name__, error=exc)
            raise StorageError(f"{fn.__name__}: {exc}") from exc

    return wrapper


for _name in (
    "add_text", "add_image", "add_file", "add_file_from_path",
    "list_entries", "count", "get", "touch", "latest_created_at",
    "set_source", "recent_sources",
    "delete", "toggle_pin", "clear", "apply_retention",
):
    globals()[_name] = _as_os_error(globals()[_name])
del _name
