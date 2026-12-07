"""A memory-mapped copy of the archive's vectors, so a semantic query is a
matrix multiply instead of a scan of the database.

Until 0.55 a semantic search read every stored vector out of the row store and
scored them one by one in Python: 530k chunks meant ~1.6 GB of blobs moved
through `fetchall` and 530k `np.frombuffer`/`dot` calls, measured at 129 s warm
and 201 s under load on the jesuit archive. Nothing about that work changes
between queries — the vectors only change when pha re-indexes — so it was being
redone from scratch for every question, which is why the agent-facing search
tool had been pinned to keyword mode and why a question that needed semantic
recall timed out instead of answering.

This module keeps the vectors in one contiguous float32 file per kind and model,
memory-maps it, and scores with a single BLAS matmul (0.47 s for 529k x 768 on
an M2, versus 129 s). Rows are stored **unit-normalised**, so the dot product
*is* the cosine and the ranking matches `embed.cosine` exactly — this is a
faithful copy, not an approximation, and no re-ranking pass is needed.

Freshness is explicit and cheap:

- `build()` records `(kind, model, dim, n, max_id, version)` in a manifest;
- `get()` accepts the cache only when that manifest matches the current
  schema version and `MAX(id) == max_id` (an O(1) primary-key lookup, not a
  count over 500k rows);
- every write path that changes vectors calls `mark_dirty()`, which drops a
  marker file; a marker means the next `get()` rebuilds rather than serving
  ids that were deleted or re-embedded in place.

`mark_dirty` is called from `db.py` (the only module that writes vectors), so a
caller cannot forget it by using a different entry point.
"""
from __future__ import annotations

import json
import os
import pathlib
import time
from dataclasses import dataclass

import numpy as np

from . import vector_state

CACHE_VERSION = 1

# kind -> the query that yields (id, embedding) rows for one model.
# `pages` and `records` are scored as vectors; `notes` are scored per NOTE
# (a note has many chunks and counts by its best one), so its id column is the
# note id and duplicates are expected.
_QUERIES = {
    "pages": ("SELECT id, embedding FROM chunks "
              "WHERE embedding IS NOT NULL AND embed_model = ?"),
    "records": ("SELECT record_id AS id, embedding FROM record_embeddings "
                "WHERE embed_model = ?"),
    "notes": ("SELECT note_id AS id, embedding FROM note_chunks "
              "WHERE embed_model = ?"),
}
_COUNT = {
    "pages": "SELECT COUNT(*) FROM chunks WHERE embedding IS NOT NULL AND embed_model = ?",
    "records": "SELECT COUNT(*) FROM record_embeddings WHERE embed_model = ?",
    "notes": "SELECT COUNT(*) FROM note_chunks WHERE embed_model = ?",
}
_NEW_ROWS = {
    "pages": ("SELECT id, embedding FROM chunks WHERE id > ? "
              "AND embedding IS NOT NULL AND embed_model = ?"),
    "records": ("SELECT record_id AS id, embedding FROM record_embeddings "
                "WHERE record_id > ? AND embed_model = ?"),
}
_MAX_ID = {
    "pages": "SELECT MAX(id) FROM chunks",
    "records": "SELECT MAX(record_id) FROM record_embeddings",
    "notes": "SELECT MAX(id) FROM note_chunks",
}


class CacheUnavailable(Exception):
    """The cache could not be built (no vectors, no permission, no space)."""


@dataclass(frozen=True)
class VectorIndex:
    kind: str
    model: str
    ids: np.ndarray        # int64, one entry per matrix row
    mat: np.ndarray        # float32 (n, dim), unit rows
    path: pathlib.Path
    built_at: float

    @property
    def dim(self) -> int:
        return int(self.mat.shape[1])

    def scores(self, query: np.ndarray) -> np.ndarray:
        """Cosine of `query` against every row — one BLAS matmul."""
        q = np.asarray(query, dtype=np.float32)
        norm = float(np.linalg.norm(q))
        if norm == 0.0:
            return np.zeros(len(self.ids), dtype=np.float32)
        return self.mat @ (q / norm)


# --------------------------------------------------------------------------- paths and freshness

def _slug(model: str) -> str:
    keep = [c if (c.isalnum() or c in "-._") else "-" for c in model]
    return "".join(keep).strip(".-")[:80] or "model"


def _paths(db_path, kind: str, model: str) -> tuple[pathlib.Path, pathlib.Path, pathlib.Path]:
    stem = f"{kind}-{_slug(model)}-v{CACHE_VERSION}"
    root = vector_state.cache_root(db_path)
    return root / (stem + ".npy"), root / (stem + "-ids.npy"), root / (stem + ".json")


def db_path_of(conn) -> pathlib.Path | None:
    """The database file this connection reads, or None for an in-memory DB."""
    try:
        row = conn.execute("PRAGMA database_list").fetchone()
    except Exception:  # noqa: BLE001 - no path simply means "no cache"
        return None
    path = (row[2] if row else "") or ""
    return pathlib.Path(path) if path else None


def cache_dir(conn) -> pathlib.Path | None:
    path = db_path_of(conn)
    return None if path is None else vector_state.cache_root(path)


def invalidate(conn) -> None:
    """Drop the caches for this archive (after a re-index the ids are gone)."""
    root = cache_dir(conn)
    if root is not None and root.is_dir():
        for pattern in ("*.npy", "*.json", "*.tmp"):
            for path in root.glob(pattern):
                try:
                    path.unlink()
                except OSError:
                    pass
    path = db_path_of(conn)
    if path is not None:
        vector_state.clear_dirty(path)


# --------------------------------------------------------------------------- load / build

def load(db_path, kind: str, model: str,
         ignore_dirty: bool = False) -> VectorIndex | None:
    """The cache for (kind, model), or None when it is absent or stale."""
    if kind not in _QUERIES:
        raise ValueError(f"unknown vector kind {kind!r}")
    mat_path, ids_path, meta_path = _paths(db_path, kind, model)
    if not (mat_path.is_file() and ids_path.is_file() and meta_path.is_file()):
        return None
    if not ignore_dirty and vector_state.is_dirty(db_path):
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (meta.get("version") != CACHE_VERSION or meta.get("kind") != kind
            or meta.get("model") != model):
        return None
    try:
        mat = np.load(mat_path, mmap_mode="r")
        ids = np.load(ids_path, mmap_mode="r")
    except (OSError, ValueError):
        return None
    if mat.ndim != 2 or ids.ndim != 1 or mat.shape[0] != ids.shape[0]:
        return None
    return VectorIndex(kind=kind, model=model, ids=ids, mat=mat,
                       path=mat_path, built_at=float(meta.get("built_at") or 0.0))


def _max_id(conn, kind: str) -> int | None:
    row = conn.execute(_MAX_ID[kind]).fetchone()
    return None if row is None or row[0] is None else int(row[0])


def fresh(conn, kind: str, model: str) -> VectorIndex | None:
    """`load()` plus the O(1) check that no rows were appended since the build."""
    db_path = db_path_of(conn)
    if db_path is None:
        return None
    index = load(db_path, kind, model)
    if index is None:
        return None
    meta_path = _paths(db_path, kind, model)[2]
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if int(meta.get("max_id") or 0) != (_max_id(conn, kind) or 0):
        return None
    return index


def build(conn, kind: str, model: str) -> VectorIndex:
    """Write the cache from the database. One sequential read, then mmap forever.

    Streamed in batches straight into the memory-mapped file, so a 1.6 GB cache
    does not have to be held in Python objects first. Written to `*.tmp` and
    renamed, so a query in another process never sees a half-written matrix.
    """
    if kind not in _QUERIES:
        raise ValueError(f"unknown vector kind {kind!r}")
    db_path = db_path_of(conn)
    if db_path is None:
        raise CacheUnavailable("in-memory database")
    total = int(conn.execute(
        _COUNT[kind], (model,)).fetchone()[0] or 0)
    if not total:
        raise CacheUnavailable(f"no {kind} vectors for model {model}")

    mat_path, ids_path, meta_path = _paths(db_path, kind, model)
    mat_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_mat = mat_path.parent / (mat_path.name + ".tmp")
    tmp_ids = ids_path.parent / (ids_path.name + ".tmp")

    dim = 0
    written = 0
    mat = None
    ids = np.empty(total, dtype=np.int64)
    cursor = conn.execute(_QUERIES[kind], (model,))
    try:
        while True:
            rows = cursor.fetchmany(20000)
            if not rows:
                break
            for row_id, blob in rows:
                vec = np.frombuffer(blob, dtype=np.float32)
                if not vec.size:
                    continue
                if not dim:
                    dim = int(vec.size)
                    mat = np.lib.format.open_memmap(
                        tmp_mat, mode="w+", dtype=np.float32,
                        shape=(total, dim))
                if vec.size != dim:
                    continue            # a mixed-dimension row: never crash
                norm = float(np.linalg.norm(vec))
                mat[written] = vec / norm if norm else vec
                ids[written] = int(row_id)
                written += 1
                if mat is not None and written % 20000 == 0:
                    mat.flush()
        if mat is None or not written:
            raise CacheUnavailable(f"no usable {kind} vectors for model {model}")
        mat.flush()
        del mat
        with open(tmp_ids, "wb") as handle:
            np.save(handle, ids[:written])
        os.replace(tmp_mat, mat_path)
        os.replace(tmp_ids, ids_path)
    finally:
        for leftover in (tmp_mat, tmp_ids):
            try:
                leftover.unlink()
            except OSError:
                pass

    meta = {
        "version": CACHE_VERSION, "kind": kind, "model": model, "dim": dim,
        "n": int(written), "max_id": _max_id(conn, kind), "built_at": time.time(),
    }
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    vector_state.clear_dirty(db_path)
    return VectorIndex(kind=kind, model=model, ids=ids[:written],
                       mat=np.load(mat_path, mmap_mode="r"), path=mat_path,
                       built_at=meta["built_at"])


def _extend(conn, kind: str, model: str, db_path) -> VectorIndex | None:
    """Append the rows added since the build; None when that is not possible.

    A scan usually appends chunks and nothing else, and rebuilding 1.6 GB to
    gain a few hundred vectors is most of the cost with none of the reason. When
    the per-model count equals the old `n` plus exactly the rows found above the
    recorded `max_id`, nothing was deleted or re-embedded and the rows can be
    appended. A delete (which does not move `max_id`) shows up as a count that
    does not add up, and falls back to a full rebuild.
    """
    if kind not in _NEW_ROWS:
        return None
    mat_path, ids_path, meta_path = _paths(db_path, kind, model)
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    old = load(db_path, kind, model, ignore_dirty=True)
    if old is None:
        return None
    n, dim, max_id = int(meta.get("n") or 0), int(meta.get("dim") or 0), int(meta.get("max_id") or 0)
    if not n or not dim or old.mat.shape != (n, dim):
        return None
    new_rows = conn.execute(_NEW_ROWS[kind], (max_id, model)).fetchall()
    total = int(conn.execute(_COUNT[kind], (model,)).fetchone()[0] or 0)
    if total != n + len(new_rows):
        return None                      # a delete or an in-place re-embed
    if not new_rows:
        vector_state.clear_dirty(db_path)
        return old
    new_n = n + len(new_rows)
    tmp_mat = mat_path.parent / (mat_path.name + ".tmp")
    tmp_ids = ids_path.parent / (ids_path.name + ".tmp")
    mat = np.lib.format.open_memmap(tmp_mat, mode="w+", dtype=np.float32,
                                    shape=(new_n, dim))
    mat[:n] = old.mat
    ids = np.empty(new_n, dtype=np.int64)
    ids[:n] = old.ids
    written = n
    try:
        for row_id, blob in new_rows:
            vec = np.frombuffer(blob, dtype=np.float32)
            if vec.size != dim:
                continue
            norm = float(np.linalg.norm(vec))
            mat[written] = vec / norm if norm else vec
            ids[written] = int(row_id)
            written += 1
        if written != new_n:
            return None                  # a row did not fit; rebuild instead
        mat.flush()
        del mat
        with open(tmp_ids, "wb") as handle:
            np.save(handle, ids)
        os.replace(tmp_mat, mat_path)
        os.replace(tmp_ids, ids_path)
    finally:
        for leftover in (tmp_mat, tmp_ids):
            try:
                leftover.unlink()
            except OSError:
                pass
    meta.update({"n": new_n, "max_id": _max_id(conn, kind), "built_at": time.time()})
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    vector_state.clear_dirty(db_path)
    return VectorIndex(kind=kind, model=model, ids=ids,
                       mat=np.load(mat_path, mmap_mode="r"), path=mat_path,
                       built_at=meta["built_at"])


def ensure(conn, kind: str, model: str) -> VectorIndex | None:
    """The index for (kind, model): fresh, appended, or rebuilt — in that order."""
    db_path = db_path_of(conn)
    if db_path is None:
        return None
    index = fresh(conn, kind, model)
    if index is not None:
        return index
    extended = _extend(conn, kind, model, db_path)
    if extended is not None:
        return extended
    try:
        return build(conn, kind, model)
    except CacheUnavailable:
        return None
    except (OSError, ValueError, MemoryError):
        return None


def ensure_all(conn, model: str) -> dict[str, str]:
    """Bring every kind up to date; {'kind': 'fresh'|'extended'|'rebuilt'|'none'}."""
    out: dict[str, str] = {}
    for kind in _QUERIES:
        before = fresh(conn, kind, model)
        if before is not None:
            out[kind] = "fresh"
            continue
        index = _extend(conn, kind, model, db_path_of(conn) or "")
        if index is not None:
            out[kind] = "extended"
            continue
        try:
            build(conn, kind, model)
            out[kind] = "rebuilt"
        except (CacheUnavailable, OSError, ValueError, MemoryError):
            out[kind] = "none"
    return out


def state(conn, model: str) -> dict[str, dict]:
    """Per-kind cache state for a status line: rows, and fresh/stale/missing."""
    out: dict[str, dict] = {}
    db_path = db_path_of(conn)
    for kind in _QUERIES:
        path = _paths(db_path, kind, model)[2] if db_path else None
        if db_path is None or not path or not path.is_file():
            out[kind] = {"rows": 0, "state": "missing"}
            continue
        try:
            meta = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            out[kind] = {"rows": 0, "state": "missing"}
            continue
        fresh_now = fresh(conn, kind, model) is not None
        out[kind] = {"rows": int(meta.get("n") or 0),
                     "state": "fresh" if fresh_now else "stale"}
    return out


def rebuild(conn, model: str) -> dict[str, int]:
    """Rebuild every kind's cache for `model`, returning {kind: rows}.

    Called at the end of `pha reindex`, inside the model lock: the pass has just
    changed the vectors, so paying the one-off build here keeps the next
    question fast instead of charging it a 60 s rebuild inside a search.
    """
    out: dict[str, int] = {}
    for kind in _QUERIES:
        try:
            out[kind] = len(build(conn, kind, model).ids)
        except CacheUnavailable:
            out[kind] = 0
    return out


def get(conn, kind: str, model: str) -> VectorIndex | None:
    """The index for (kind, model), building it when absent or stale.

    Returns None (rather than raising) when there is nothing to build, so the
    caller can fall back to the database and say so honestly.
    """
    return ensure(conn, kind, model)
