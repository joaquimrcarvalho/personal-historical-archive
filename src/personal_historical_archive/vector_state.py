"""Where the vector caches live, and the marker that says they are stale.

Split out of `vectorcache.py` so `db.py` (which writes the vectors) can mark the
cache dirty without importing the module that reads it — the two would form an
import cycle, and a missed marker is exactly the silent staleness this exists to
prevent.

The marker is a file, not a timestamp column: pha is a set of short-lived
processes, so "the cache is stale" has to survive across them, and checking it
must cost a `stat`, not a `count(*)` over half a million rows.
"""
from __future__ import annotations

import os
import pathlib
import time

CACHE_DIR = ".pha/vector-cache"
DIRTY = ".dirty"

_MARKED: set[str] = set()


def cache_root(db_path: str | pathlib.Path) -> pathlib.Path:
    return pathlib.Path(db_path).expanduser().parent / CACHE_DIR


def mark_dirty(conn) -> None:
    """Record that vectors changed. Idempotent, and never fails a write."""
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
    except Exception:  # noqa: BLE001 - a marker failure must not fail the write
        return
    path = (row[2] if row else "") or ""
    if not path:
        return          # in-memory database (tests): nothing to invalidate
    key = os.path.abspath(path)
    if key in _MARKED:
        return          # already marked by this process
    try:
        root = cache_root(path)
        root.mkdir(parents=True, exist_ok=True)
        (root / DIRTY).write_text(str(time.time()), encoding="utf-8")
        _MARKED.add(key)
    except OSError:
        pass


def is_dirty(db_path: str | pathlib.Path) -> bool:
    return (cache_root(db_path) / DIRTY).exists()


def clear_dirty(db_path: str | pathlib.Path) -> None:
    """The cache was rebuilt: forget the marker AND the once-per-process note.

    Forgetting the path in `_MARKED` is what lets the *next* write mark the new
    cache dirty; keeping it would make a second write in the same process
    silently leave a stale cache behind.
    """
    key = os.path.abspath(str(db_path))
    _MARKED.discard(key)
    try:
        (cache_root(db_path) / DIRTY).unlink()
    except OSError:
        pass
