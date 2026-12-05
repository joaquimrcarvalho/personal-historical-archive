from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path

from . import vector_state

SCHEMA = """
CREATE TABLE IF NOT EXISTS documents (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    filename TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    sha256 TEXT NOT NULL,
    size_bytes INTEGER,
    mtime REAL,
    kind TEXT,
    page_count INTEGER,
    status TEXT NOT NULL DEFAULT 'pending',
    prompt_source TEXT,
    dir_path TEXT,
    palaeographer TEXT,
    library_slug TEXT,
    error TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_no INTEGER NOT NULL,
    raw_text TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    error TEXT,
    UNIQUE (document_id, page_no)
);
CREATE TABLE IF NOT EXISTS chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
    chunk_no INTEGER NOT NULL,
    text TEXT NOT NULL,
    embedding BLOB,
    variant TEXT NOT NULL DEFAULT 'raw',
    embed_model TEXT,
    UNIQUE (page_id, chunk_no, variant)
);
CREATE TABLE IF NOT EXISTS page_edits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    page_id INTEGER NOT NULL REFERENCES pages(id) ON DELETE CASCADE,
    editor TEXT NOT NULL,
    text TEXT,
    raw_sha TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    error TEXT,
    updated_at REAL,
    UNIQUE (page_id, editor)
);
CREATE VIRTUAL TABLE IF NOT EXISTS chunks_fts USING fts5(text);
CREATE TABLE IF NOT EXISTS records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    document_id INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    encoder TEXT NOT NULL,
    kind TEXT,
    data TEXT NOT NULL,
    source TEXT,
    created_at REAL,
    search_text TEXT
);
CREATE VIRTUAL TABLE IF NOT EXISTS records_fts USING fts5(text);
CREATE TABLE IF NOT EXISTS record_embeddings (
    record_id   INTEGER PRIMARY KEY REFERENCES records(id) ON DELETE CASCADE,
    embedding   BLOB NOT NULL,
    embed_model TEXT,
    updated_at  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    path TEXT NOT NULL,
    title TEXT,
    mtime REAL,
    size_bytes INTEGER,
    sha256 TEXT,
    text TEXT NOT NULL,
    embedding BLOB,
    embed_model TEXT,
    updated_at REAL NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS notes_fts USING fts5(text);
-- One row per embedded CHUNK of a note. A note is often far longer than the
-- embedding model's window (the shipped nomic is served with a 2048-token
-- context), and the endpoint truncates an over-long input silently, so a note
-- embedded whole only represents its first few thousand characters. Chunking
-- keeps the whole note semantically searchable; `notes.embedding` keeps the
-- FIRST chunk's vector as the cheap "this note is embedded" marker.
CREATE TABLE IF NOT EXISTS note_chunks (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    note_id INTEGER NOT NULL REFERENCES notes(id) ON DELETE CASCADE,
    chunk_no INTEGER NOT NULL,
    text TEXT NOT NULL,
    embedding BLOB,
    embed_model TEXT,
    UNIQUE (note_id, chunk_no)
);
CREATE TABLE IF NOT EXISTS document_bibliography (
    document_id   INTEGER PRIMARY KEY REFERENCES documents(id) ON DELETE CASCADE,
    sidecar_path  TEXT,
    sidecar_sha   TEXT,
    source_format TEXT,
    citation      TEXT,
    parsed_json   TEXT,
    record_origin TEXT,
    updated_at    REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pages_doc ON pages(document_id);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON chunks(document_id);
CREATE INDEX IF NOT EXISTS idx_edits_page ON page_edits(page_id);
CREATE INDEX IF NOT EXISTS idx_records_doc ON records(document_id);
"""

# Performance-only index, kept OUT of SCHEMA so it can be created best-effort:
# counting embedded chunks (`embedding IS NOT NULL`) otherwise scans the whole
# chunks table, i.e. every embedding blob — the most expensive part of
# `pha status` on a large archive. A read-only archive simply keeps the slower
# plan instead of failing to open.
_OPTIONAL_INDEXES = (
    "CREATE INDEX IF NOT EXISTS idx_chunks_embedded "
    "ON chunks(document_id) WHERE embedding IS NOT NULL",
    # Which model produced each stored vector. Without it, counting the chunks
    # per embed model has to visit every row of the (blob-bearing) chunks table
    # — tens of seconds on a large archive. `pha status` and the semantic
    # search's stale-model note are read-only commands, so they cannot create
    # this index themselves; any write command does, once.
    "CREATE INDEX IF NOT EXISTS idx_chunks_embed_model "
    "ON chunks(embed_model) WHERE embedding IS NOT NULL",
    "CREATE INDEX IF NOT EXISTS idx_note_chunks_model "
    "ON note_chunks(embed_model) WHERE embedding IS NOT NULL",
)


def _ensure_optional_indexes(conn: sqlite3.Connection) -> None:
    for ddl in _OPTIONAL_INDEXES:
        try:
            conn.execute(ddl)
        except sqlite3.OperationalError:
            pass  # read-only / no space: fall back to the slow plan


def connect(db_path: Path, readonly: bool = False) -> sqlite3.Connection:
    """Open the archive database.

    ``readonly=True`` is for QUERY-ONLY commands. Opening a connection normally
    runs DDL (`executescript(SCHEMA)`, `migrate()`, `_ensure_optional_indexes()`),
    which needs a write lock — that is what refused a plain `pha config --doc N`
    with "the archive database is busy" while a long `pha scan` was writing
    (measured 2026-09-21, gap G6). A read-only connection skips all of it and
    sets `PRAGMA query_only=ON`, so a query never waits on a writer and an
    accidental write fails loudly instead of stalling.

    A database with no schema yet is still initialised normally (a fresh archive
    must work), and `serve` reaches the same end with `mode=ro`/`immutable=1`.
    """
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=20000")
    conn.execute("PRAGMA foreign_keys=ON")
    if readonly:
        fresh = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='documents'"
        ).fetchone() is None
        if not fresh:
            conn.execute("PRAGMA query_only=ON")
            return conn
        # no schema yet: fall through and create it (nothing can be writing)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    migrate(conn)
    _ensure_optional_indexes(conn)
    _backfill_records_index(conn)
    conn.commit()
    return conn


def migrate(conn: sqlite3.Connection) -> None:
    """Add columns introduced after the first release, if missing.

    DDL needs an exclusive lock; retry in case a watcher/scan is mid-write.
    """
    cols = [r[1] for r in conn.execute("PRAGMA table_info(documents)")]
    statements = []
    if "dir_path" not in cols:
        statements.append("ALTER TABLE documents ADD COLUMN dir_path TEXT")
    if "palaeographer" not in cols:
        statements.append("ALTER TABLE documents ADD COLUMN palaeographer TEXT")
    if "editor" not in cols:
        statements.append("ALTER TABLE documents ADD COLUMN editor TEXT")
    if "encoder" not in cols:
        statements.append("ALTER TABLE documents ADD COLUMN encoder TEXT")
    if "palaeographer_model" not in cols:
        statements.append("ALTER TABLE documents ADD COLUMN palaeographer_model TEXT")
    if "editor_model" not in cols:
        statements.append("ALTER TABLE documents ADD COLUMN editor_model TEXT")
    # library_slug: the document's library FOLDER name, stored once instead of
    # recomputed from `created_at` on every call. `_doc_slug()` used to render
    # that timestamp in the machine's current timezone, so a machine that
    # changed zone looked for (and wrote) a folder under a different date than
    # the one on disk — the same document ended up in two folders and a filter
    # reading the variant saw none. NULL on rows written before this column:
    # they fall back to the computed name and are stamped on the next write.
    if "library_slug" not in cols:
        statements.append("ALTER TABLE documents ADD COLUMN library_slug TEXT")
    if statements:
        import time

        last_err: Exception | None = None
        for attempt in range(15):
            try:
                for stmt in statements:
                    conn.execute(stmt)
                break
            except sqlite3.OperationalError as e:
                last_err = e
                time.sleep(3)
        else:
            raise last_err or RuntimeError("migration failed")
    ccols = [r[1] for r in conn.execute("PRAGMA table_info(chunks)")]
    if "variant" not in ccols:
        for attempt in range(15):
            try:
                conn.execute("ALTER TABLE chunks ADD COLUMN variant TEXT NOT NULL DEFAULT 'raw'")
                break
            except sqlite3.OperationalError as e:
                if attempt >= 14:
                    raise
                time.sleep(3)
    # embed_model: WHICH embedding model produced this vector. `index_document`
    # reuses a stored vector only when the chunk text is unchanged AND this
    # column names the model it is about to embed with, so an incremental
    # reindex can never mix vectors from two models. NULL on rows written before
    # this column existed (unknown provenance) — those are never reused, so the
    # first reindex after the upgrade re-embeds them once and stamps the model.
    if "embed_model" not in ccols:
        for attempt in range(15):
            try:
                conn.execute("ALTER TABLE chunks ADD COLUMN embed_model TEXT")
                break
            except sqlite3.OperationalError as e:
                if attempt >= 14:
                    raise
                time.sleep(3)
    # pages may carry the source image stem (for directory-of-images documents)
    # so transcription/edited files can be named after the source file.
    pcols = [r[1] for r in conn.execute("PRAGMA table_info(pages)")]
    if "source_name" not in pcols:
        conn.execute("ALTER TABLE pages ADD COLUMN source_name TEXT")
    # reviewed: a human has corrected this page; later re-scans must not
    # silently overwrite it. reviewed_at is the import time.
    if "reviewed_at" not in pcols:
        conn.execute("ALTER TABLE pages ADD COLUMN reviewed_at REAL")
    # exported_at: when pha last wrote (or imported) this page's library file.
    # A file whose mtime is NEWER than exported_at was edited by a human and
    # is pending `pha review`. NULL on legacy rows (content-compare fallback).
    if "exported_at" not in pcols:
        conn.execute("ALTER TABLE pages ADD COLUMN exported_at REAL")
    ecols = [r[1] for r in conn.execute("PRAGMA table_info(page_edits)")]
    if "reviewed_at" not in ecols:
        conn.execute("ALTER TABLE page_edits ADD COLUMN reviewed_at REAL")
    if "exported_at" not in ecols:
        conn.execute("ALTER TABLE page_edits ADD COLUMN exported_at REAL")
    # filters: JSON list of the stage filters that produced this page/edit
    # ({name, params, sha}). Staleness compares it to the filters configured
    # NOW, so editing a filter's script/manifest or its params (or removing the
    # filter) re-runs exactly that stage — no mtime guesswork.
    if "filters" not in pcols:
        conn.execute("ALTER TABLE pages ADD COLUMN filters TEXT")
    # Per-page reading provenance for a targeted re-read (`pha scan --page N`):
    # which palaeographer/model read THIS page, overriding the document-level
    # pair, and when it was pinned. NULL = the document's pair (every bulk-read
    # page, so no backfill). A pinned page is a deliberate reading that a later
    # bulk scan / --reprocess / changed collection config must not discard.
    if "palaeographer" not in pcols:
        conn.execute("ALTER TABLE pages ADD COLUMN palaeographer TEXT")
    if "palaeographer_model" not in pcols:
        conn.execute("ALTER TABLE pages ADD COLUMN palaeographer_model TEXT")
    if "pinned_at" not in pcols:
        conn.execute("ALTER TABLE pages ADD COLUMN pinned_at REAL")
    if "filters" not in ecols:
        conn.execute("ALTER TABLE page_edits ADD COLUMN filters TEXT")
    # Per-page edit provenance for a targeted re-edit (`pha edit --page N
    # --editor X --model Y`), the EDIT-stage twin of pages.palaeographer/
    # palaeographer_model/pinned_at. `editor_model` is the resolved model
    # interface that produced THIS page's edit (the variant folder names it for
    # a whole pass; a per-page override needs it per row); `pinned_at` marks a
    # deliberate reading a later bulk `pha edit` must not discard. NULL on every
    # existing row = the document-level pair, so no backfill is needed.
    if "editor_model" not in ecols:
        conn.execute("ALTER TABLE page_edits ADD COLUMN editor_model TEXT")
    if "pinned_at" not in ecols:
        conn.execute("ALTER TABLE page_edits ADD COLUMN pinned_at REAL")
    rcols = [r[1] for r in conn.execute("PRAGMA table_info(records)")]
    if "filters" not in rcols:
        # the filter chain that produced this encoder run (same signature as
        # pages/page_edits), so editing an encoder filter re-encodes
        conn.execute("ALTER TABLE records ADD COLUMN filters TEXT")
    if "search_text" not in rcols:
        # derived full-text projection of records.data, used by records_fts.
        # It is safe to backfill from the existing data on the next writer
        # connection (see _backfill_records_index).
        conn.execute("ALTER TABLE records ADD COLUMN search_text TEXT")
    # A pinned record is a deliberate per-page extraction (`pha encode --page N`)
    # that a later bulk encode must not discard — the record-stage twin of
    # pages.pinned_at / page_edits.pinned_at. NULL = an ordinary bulk record, so
    # no backfill is needed. `encoder_model` records which model produced THIS
    # record (provenance parity with pages.palaeographer_model).
    if "pinned_at" not in rcols:
        conn.execute("ALTER TABLE records ADD COLUMN pinned_at REAL")
    if "encoder_model" not in rcols:
        conn.execute("ALTER TABLE records ADD COLUMN encoder_model TEXT")
    # page status vocabulary: failed pages are 'waiting' (retried on next scan).
    # Only writes when rows need converting, so normal connections stay read-only.
    if conn.execute("SELECT COUNT(*) AS n FROM pages WHERE status = 'error'").fetchone()["n"]:
        _write(conn, "UPDATE pages SET status = 'waiting' WHERE status = 'error'")
        conn.commit()
    # dir_path is a POSIX-style collection key: _dir_clause matches it with '/'
    # patterns (pha search --collection, the MCP/plugin collection filters) and
    # addresses.py builds stable page slugs from it. A build that ran on Windows
    # before that was enforced stored native separators ("collections\\COLX"),
    # which no '/' filter can match; repair such rows in place, once.
    # Only writes when a row needs it, so ordinary connections stay read-only —
    # and a database we may not write to (a read-only mount, a file owned by
    # another user) must still CONNECT: skip the repair there rather than fail
    # every command, the way the archive-doc refresh does.
    try:
        if conn.execute(
            r"SELECT COUNT(*) AS n FROM documents WHERE instr(dir_path, '\') > 0"
        ).fetchone()["n"]:
            _write(conn, r"UPDATE documents SET dir_path = replace(dir_path, '\', '/')")
            conn.commit()
    except sqlite3.DatabaseError:
        pass


# --------------------------------------------------------------------------- documents

def get_document_by_path(conn: sqlite3.Connection, path: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM documents WHERE path = ?", (path,)).fetchone()


def get_document(conn: sqlite3.Connection, doc_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM documents WHERE id = ?", (doc_id,)).fetchone()


def find_documents_by_filename(conn: sqlite3.Connection, needle: str) -> list[sqlite3.Row]:
    """Every document whose filename contains `needle` (case-insensitive).

    Substring matching is what `pha rm <name>` and `pha mv <name> <dir>` use to
    name a document without knowing its id. LIKE's wildcards in the needle are
    escaped so a filename containing `%` or `_` cannot accidentally match
    something else; ranked newest-first to match `list_documents`.
    """
    escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return conn.execute(
        "SELECT * FROM documents WHERE filename LIKE ? ESCAPE '\\' "
        "ORDER BY updated_at DESC",
        (f"%{escaped}%",),
    ).fetchall()


def add_document(
    conn: sqlite3.Connection,
    *,
    filename: str,
    path: str,
    sha256: str,
    size_bytes: int,
    mtime: float,
    kind: str,
    now: str,
    dir_path: str = "",
    palaeographer: str | None = None,
    editor: str | None = None,
    palaeographer_model: str | None = None,
    editor_model: str | None = None,
    library_slug: str | None = None,
) -> int:
    cur = _write(
        conn,
        """INSERT INTO documents (filename, path, sha256, size_bytes, mtime, kind, dir_path, palaeographer, editor, palaeographer_model, editor_model, library_slug, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (filename, path, sha256, size_bytes, mtime, kind, dir_path, palaeographer, editor,
         palaeographer_model, editor_model, library_slug, now, now),
    )
    return int(cur.lastrowid)


def backfill_dir_path(conn: sqlite3.Connection, dropbox: Path) -> None:
    """Fill dir_path for rows created before the column existed."""
    rows = conn.execute("SELECT id, path FROM documents WHERE dir_path IS NULL").fetchall()
    if not rows:
        return
    root = str(Path(dropbox).resolve())
    for r in rows:
        p = Path(r["path"])
        try:
            # POSIX separators: dir_path is a collection KEY (see _dir_clause and
            # the migrate() repair), not a filesystem path to hand to the OS.
            rel = p.parent.relative_to(root).as_posix() if str(p.parent) != root else ""
        except ValueError:
            rel = ""
        conn.execute("UPDATE documents SET dir_path = ? WHERE id = ?", (rel, r["id"]))
    conn.commit()


def set_library_slug(conn: sqlite3.Connection, doc_id: int, slug: str) -> None:
    """Freeze a document's library folder name, without touching `updated_at`.

    Deliberately NOT `update_document(..., library_slug=...)`: that bumps
    `updated_at`, and this runs from inside a scan/edit/encode pass. Moving
    `updated_at` forward would make a prompt/config file edited BEFORE the pass
    look no longer newer (`_prompt_newer_than`), hiding a pending re-extraction —
    the same reason `backfill_dir_path` and `move_document_path` leave the
    timestamp alone. Only fills a missing value: an already-stored name is
    authoritative and is never rewritten.
    """
    _write(
        conn,
        "UPDATE documents SET library_slug = ? WHERE id = ? "
        "AND (library_slug IS NULL OR library_slug = '')",
        (slug, doc_id),
    )


def update_document(conn: sqlite3.Connection, doc_id: int, **fields) -> None:
    if not fields:
        return
    keys = ", ".join(f"{k} = ?" for k in fields)
    _write(conn, f"UPDATE documents SET {keys}, updated_at = ? WHERE id = ?",
           (*fields.values(), _now(), doc_id))


def move_document_path(
    conn: sqlite3.Connection,
    doc_id: int,
    *,
    path: str,
    dir_path: str,
    filename: str,
) -> None:
    """Rewrite a document's location after a dropbox move.

    Deliberately does NOT touch `updated_at`: a move is not a re-process, and
    bumping the timestamp would hide a config/prompt change that was already
    pending (`_prompt_newer_than` compares the prompt mtime against it). Pages,
    chunks, edits, records, the bibliography snapshot and the render cache are
    all keyed on the document id or the content sha, so none of them move.
    """
    _write(
        conn,
        "UPDATE documents SET path = ?, dir_path = ?, filename = ? WHERE id = ?",
        (path, dir_path, filename, doc_id),
    )


def touch_document(conn: sqlite3.Connection, doc_id: int) -> None:
    """Per-page heartbeat so interrupted runs are detectable."""
    _write(conn, "UPDATE documents SET updated_at = ? WHERE id = ?", (_now(), doc_id))


def set_document_status(
    conn: sqlite3.Connection,
    doc_id: int,
    status: str,
    error: str | None = None,
    prompt_source: str | None = None,
) -> None:
    _write(
        conn,
        "UPDATE documents SET status = ?, error = ?, prompt_source = COALESCE(?, prompt_source), updated_at = ? WHERE id = ?",
        (status, error, prompt_source, _now(), doc_id),
    )


def delete_document(conn: sqlite3.Connection, doc_id: int) -> None:
    conn.execute("DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE document_id = ?)", (doc_id,))
    conn.execute("DELETE FROM record_embeddings WHERE record_id IN (SELECT id FROM records WHERE document_id = ?)", (doc_id,))
    conn.execute("DELETE FROM records_fts WHERE rowid IN (SELECT id FROM records WHERE document_id = ?)", (doc_id,))
    conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))


def _dir_clause(value: str | None, alias: str = "d") -> tuple[str, list]:
    """SQL fragment matching documents under a collection/dir.

    'documents' matches the documents/ tree; 'COLX' matches collections/COLX
    (bare names are resolved against the collections/ prefix too);
    'collections/COLX' and nested paths match exactly or as a prefix.
    """
    if not value:
        return "", []
    col = "dir_path" if not alias else f"{alias}.dir_path"
    parts = [value]
    if "/" not in value:
        parts.append("collections/" + value)
    clauses, params = [], []
    for p in parts:
        clauses.append(f"({col} = ? OR {col} LIKE ?)")
        params += [p, p + "/%"]
    return " AND (" + " OR ".join(clauses) + ")", params


def list_documents(
    conn: sqlite3.Connection,
    status: str | None = None,
    limit: int = 100,
    collection: str | None = None,
) -> list[sqlite3.Row]:
    clause, params = _dir_clause(collection, alias="")
    where = []
    if status:
        where.append("status = ?")
        params.append(status)
    if clause:
        where.append(clause.lstrip(" AND "))
    sql = "SELECT * FROM documents"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY updated_at DESC LIMIT ?"
    params.append(limit)
    return conn.execute(sql, params).fetchall()


def summary(conn: sqlite3.Connection, chunk_stats: dict | None = None) -> dict:
    """Archive-wide totals for `pha status` / `pha_extraction_status`.

    `chunk_stats` is the result of `chunk_stats(conn)` when the caller already
    has it: the chunk totals are then derived from that one grouped scan
    instead of counting `chunks` again. Either way the embedded count is served
    by the partial `idx_chunks_embedded` index, never a scan of the blobs.

    `chunk_models` splits the embedded chunks by the model that produced their
    vector. A single-model archive reports one entry; more than one means part
    of the page index is invisible to semantic search (see
    `semantic_search`) until `pha reindex` unifies it.
    """
    docs = conn.execute("SELECT status, COUNT(*) n FROM documents GROUP BY status").fetchall()
    pages = conn.execute("SELECT COUNT(*) n FROM pages WHERE status = 'done'").fetchone()["n"]
    if chunk_stats is None:
        chunks = conn.execute("SELECT COUNT(*) n FROM chunks").fetchone()["n"]
        embedded = conn.execute(
            "SELECT COUNT(*) n FROM chunks WHERE embedding IS NOT NULL").fetchone()["n"]
    else:
        # chunks.document_id is NOT NULL, so the per-document sums are exact.
        chunks = sum(v["chunks"] for v in chunk_stats.values())
        embedded = sum(v["embedded"] for v in chunk_stats.values())
    return {
        "documents": {r["status"]: r["n"] for r in docs},
        "pages_done": pages,
        "chunks": chunks,
        "chunks_embedded": embedded,
        "chunk_models": embedding_model_counts(conn),
        # Encoder output: how much exists and how much is semantically indexed.
        # `pha status` and `pha_extraction_status` surface this, so "was this
        # archive encoded, and is it searchable?" no longer needs SQL.
        "records": record_stats(conn),
    }


def schema(conn: sqlite3.Connection) -> dict:
    """Introspect the archive tables: columns + foreign keys + indexes.

    Returned as a dict so an agent (or the `pha_schema` MCP tool) can read the
    REAL column names instead of guessing them (e.g. pages has `document_id`,
    NOT `doc_id`; `path`/`sha256` live on documents, not pages).
    """
    # skip sqlite internals and the FTS5 shadow tables (chunks_fts_data,
    # notes_fts_idx, …): they are storage, not a schema an agent should query.
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
        "AND name NOT LIKE '%_fts_%'"
    ).fetchall()]
    out: dict = {"tables": {}, "relations": []}
    for t in tables:
        cols = [
            {"name": r[1], "type": r[2], "notnull": bool(r[3]),
             "pk": bool(r[5]), "default": r[4]}
            for r in conn.execute(f"PRAGMA table_info({t})").fetchall()
        ]
        out["tables"][t] = {"columns": cols}
    # foreign keys -> the joins an agent needs to pull related data
    for t in tables:
        for r in conn.execute(f"PRAGMA foreign_key_list({t})").fetchall():
            out["relations"].append(
                f"{t}.{r['from']} -> {r['table']}.{r['to']}"
            )
    return out


# --------------------------------------------------------------------------- pages

def add_page(conn: sqlite3.Connection, doc_id: int, page_no: int, source_name: str | None = None) -> int:
    _write(
        conn,
        "INSERT OR IGNORE INTO pages (document_id, page_no) VALUES (?, ?)",
        (doc_id, page_no),
    )
    # INSERT OR IGNORE leaves lastrowid stale when the row already exists
    # (it returns the previous insert's rowid), so always look the row up.
    row = conn.execute(
        "SELECT id FROM pages WHERE document_id = ? AND page_no = ?", (doc_id, page_no)
    ).fetchone()
    if row is None:
        raise RuntimeError(f"failed to create/read page {page_no} of document {doc_id}")
    if source_name is not None:
        _write(conn, "UPDATE pages SET source_name = ? WHERE id = ?", (source_name, row["id"]))
    return int(row["id"])


def set_page_result(
    conn: sqlite3.Connection, page_id: int, raw_text: str | None = None, error: str | None = None,
    filters: str | None = None,
) -> None:
    if error is not None:
        # 'waiting': the page will be retried on the next scan; the message
        # stays in the error column for diagnostics only.
        _write(conn, "UPDATE pages SET error = ?, status = 'waiting' WHERE id = ?", (error, page_id))
    else:
        _write(
            conn,
            "UPDATE pages SET raw_text = ?, error = NULL, status = 'done', filters = ? WHERE id = ?",
            (raw_text, filters, page_id),
        )


def set_page_provenance(
    conn: sqlite3.Connection,
    page_id: int,
    palaeographer: str | None = None,
    model: str | None = None,
    pinned: bool | None = None,
) -> None:
    """Record which palaeographer/model read THIS page, and optionally pin it.

    Written by a targeted page re-read (`pha scan --page N`). `pinned=None`
    leaves the existing pin untouched, so provenance can be updated without
    changing the page's protection."""
    sets = ["palaeographer = ?", "palaeographer_model = ?"]
    params: list = [palaeographer, model]
    if pinned is not None:
        sets.append("pinned_at = ?")
        params.append(_now() if pinned else None)
    params.append(page_id)
    _write(conn, f"UPDATE pages SET {', '.join(sets)} WHERE id = ?", tuple(params))


def clear_page_pins(conn: sqlite3.Connection, doc_id: int, page_no: int | None = None) -> int:
    """Clear the PIN on a document's pages (all, or one page). The text and the
    recorded provenance are kept — `--unpin` releases the protection only."""
    if page_no is not None:
        cur = _write(
            conn,
            "UPDATE pages SET pinned_at = NULL WHERE document_id = ? AND page_no = ? "
            "AND pinned_at IS NOT NULL",
            (doc_id, page_no),
        )
    else:
        cur = _write(
            conn,
            "UPDATE pages SET pinned_at = NULL WHERE document_id = ? AND pinned_at IS NOT NULL",
            (doc_id,),
        )
    return int(cur.rowcount or 0)


def pinned_counts(conn: sqlite3.Connection) -> dict[int, int]:
    """{document_id: number of pinned pages} — for the `pha status` summary.

    `{}` on an archive whose DB predates the pin column (read-only commands run
    no migration)."""
    if not has_column(conn, "pages", "pinned_at"):
        return {}
    return {int(r["document_id"]): int(r["n"]) for r in conn.execute(
        "SELECT document_id, COUNT(*) n FROM pages WHERE pinned_at IS NOT NULL "
        "GROUP BY document_id"
    )}


def mark_page_reviewed(conn: sqlite3.Connection, page_id: int, raw_text: str) -> None:
    """A human corrected this page's transcription; store it and stamp it as
    reviewed so later re-scans do not silently overwrite it.

    The `filters` provenance is cleared: the stored text is now the human's,
    not the output of the configured filter chain.
    """
    _write(
        conn,
        "UPDATE pages SET raw_text = ?, status = 'done', reviewed_at = ?, exported_at = ?, "
        "filters = NULL WHERE id = ?",
        (raw_text, _now(), _now(), page_id),
    )


def mark_edit_reviewed(conn: sqlite3.Connection, page_id: int, editor: str, text: str) -> None:
    """A human corrected this page's edited text; store it and stamp it as
    reviewed so later edit passes do not silently overwrite it. Like
    `mark_page_reviewed`, the filter provenance is cleared (the text is now
    the human's)."""
    _write(
        conn,
        "UPDATE page_edits SET text = ?, status = 'done', reviewed_at = ?, exported_at = ?, "
        "updated_at = ?, filters = NULL WHERE page_id = ? AND editor = ?",
        (text, _now(), _now(), _now(), page_id, editor),
    )


def clear_page_reviewed(conn: sqlite3.Connection, doc_id: int | None = None,
                        page_no: int | None = None) -> int:
    """Drop the `reviewed_at` stamp from transcription pages (undo a review).

    The page text is KEPT — only the protection is lifted, so the page becomes
    eligible for re-scan/re-edit again. `exported_at` is left alone: the stamp
    records when pha last imported the file, so a corrected file does not read
    as "pending" again after the undo. Scoped by document (and optionally one
    page). Returns the number of stamps cleared.
    """
    where, params = ["reviewed_at IS NOT NULL"], []
    if doc_id is not None:
        where.append("document_id = ?")
        params.append(int(doc_id))
    if page_no is not None:
        where.append("page_no = ?")
        params.append(int(page_no))
    cur = conn.execute(
        f"UPDATE pages SET reviewed_at = NULL WHERE {' AND '.join(where)}", params)
    return cur.rowcount or 0


def clear_edit_reviewed(conn: sqlite3.Connection, doc_id: int | None = None,
                        page_no: int | None = None) -> int:
    """Drop the `reviewed_at` stamp from page edits (undo a review).

    Scoped like `clear_page_reviewed`; joined through `pages` to reach the
    document/page. All editors of a selected page are cleared.
    """
    where, params = ["pe.reviewed_at IS NOT NULL"], []
    if doc_id is not None:
        where.append("p.document_id = ?")
        params.append(int(doc_id))
    if page_no is not None:
        where.append("p.page_no = ?")
        params.append(int(page_no))
    cur = conn.execute(
        "UPDATE page_edits SET reviewed_at = NULL WHERE id IN "
        f"(SELECT pe.id FROM page_edits pe JOIN pages p ON p.id = pe.page_id "
        f"WHERE {' AND '.join(where)})", params)
    return cur.rowcount or 0


def get_pages(conn: sqlite3.Connection, doc_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM pages WHERE document_id = ? ORDER BY page_no", (doc_id,)
    ).fetchall()


def document_pages(conn: sqlite3.Connection, doc_id: int) -> list[sqlite3.Row]:
    return get_pages(conn, doc_id)


# --------------------------------------------------------------------------- page edits (editors)

# Sentinel for "the caller did not mention this column" (see set_edit_provenance).
_UNSET = object()


def row_get(row, key: str, default=None):
    """`row[key]`, or `default` when the column is absent from the result.

    A READ-ONLY connection deliberately runs no migration (gap G6), so a query
    command must never assume a column that a newer pha adds is already present
    in an archive whose last write pass predates it. Without this, `pha status`
    failed with "no such column: pe.pinned_at" on every not-yet-migrated
    archive (0.34.0 regression).
    """
    try:
        return row[key]
    except (IndexError, KeyError):
        return default


def has_column(conn: sqlite3.Connection, table: str, column: str) -> bool:
    """Does `table` have `column` in THIS database? (Schema queries only.)"""
    return any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})"))


def get_page_edit(
    conn: sqlite3.Connection, page_id: int, editor: str
) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM page_edits WHERE page_id = ? AND editor = ?", (page_id, editor)
    ).fetchone()


def set_page_edit(
    conn: sqlite3.Connection,
    page_id: int,
    editor: str,
    text: str | None = None,
    error: str | None = None,
    raw_sha: str | None = None,
    filters: str | None = None,
    editor_model: str | None = None,
    pinned: bool | None = None,
) -> None:
    """Store one page's edit for `editor`.

    ``editor_model`` records which model interface produced the row (written by
    a targeted re-edit; NULL for a whole-pass row, whose model the variant
    folder names). ``pinned=None`` leaves an existing pin alone — the error path
    must not release the protection on a page that merely failed this pass.
    """
    import time as _t

    if error is not None:
        _write(
            conn,
            """INSERT INTO page_edits (page_id, editor, text, raw_sha, status, error, updated_at, filters, editor_model)
               VALUES (?, ?, NULL, ?, 'waiting', ?, ?, ?, ?)
               ON CONFLICT(page_id, editor) DO UPDATE SET
                 text = NULL, raw_sha = ?, status = 'waiting', error = ?, updated_at = ?, filters = ?""",
            (page_id, editor, raw_sha, error, _t.time(), filters, editor_model,
             raw_sha, error, _t.time(), filters),
        )
    else:
        _write(
            conn,
            """INSERT INTO page_edits (page_id, editor, text, raw_sha, status, error, updated_at, filters, editor_model)
               VALUES (?, ?, ?, ?, 'done', NULL, ?, ?, ?)
               ON CONFLICT(page_id, editor) DO UPDATE SET
                 text = ?, raw_sha = ?, status = 'done', error = NULL, updated_at = ?, filters = ?, editor_model = ?""",
            (page_id, editor, text, raw_sha, _t.time(), filters, editor_model,
             text, raw_sha, _t.time(), filters, editor_model),
        )
    if pinned is not None:
        set_edit_provenance(conn, page_id, editor, pinned=pinned)


def set_edit_provenance(
    conn: sqlite3.Connection,
    page_id: int,
    editor: str,
    editor_model=_UNSET,
    pinned: bool | None = None,
) -> None:
    """Record the model that produced a page edit and optionally pin it.

    The EDIT-stage twin of `set_page_provenance`. `editor_model` defaults to
    "leave the stored value alone"; `pinned=None` likewise leaves the pin."""
    sets: list[str] = []
    params: list = []
    if editor_model is not _UNSET:
        sets.append("editor_model = ?")
        params.append(editor_model)
    if pinned is not None:
        sets.append("pinned_at = ?")
        params.append(_now() if pinned else None)
    if not sets:
        return
    params.extend([page_id, editor])
    _write(conn, f"UPDATE page_edits SET {', '.join(sets)} "
                 "WHERE page_id = ? AND editor = ?", tuple(params))


def pinned_edit_for_page(conn: sqlite3.Connection, page_id: int) -> sqlite3.Row | None:
    """The page's pinned edit row, newest pin first, or None.

    A page carries at most one deliberate per-page reading; picking the newest
    pin keeps the answer deterministic if a page was pinned, unpinned in text
    only, and pinned again. None on an archive whose DB predates the pin column
    (a read-only command runs no migration — there are no pins there)."""
    if not has_column(conn, "page_edits", "pinned_at"):
        return None
    return conn.execute(
        "SELECT * FROM page_edits WHERE page_id = ? AND pinned_at IS NOT NULL "
        "ORDER BY pinned_at DESC LIMIT 1", (page_id,)).fetchone()


def reviewed_edit_for_page(conn: sqlite3.Connection, page_id: int) -> sqlite3.Row | None:
    """The page's human-reviewed edit row (any editor), or None.

    None on an archive whose DB predates the review column: a read-only query
    command runs no migration, so the caller must not assume the column exists.
    """
    if not has_column(conn, "page_edits", "reviewed_at"):
        return None
    return conn.execute(
        "SELECT * FROM page_edits WHERE page_id = ? AND reviewed_at IS NOT NULL "
        "ORDER BY reviewed_at DESC LIMIT 1", (page_id,)).fetchone()


def effective_edit_for_page(
    conn: sqlite3.Connection, page_id: int, editor: str | None
) -> sqlite3.Row | None:
    """The edit the archive SERVES for this page.

    Priority: a human's reading (``reviewed_at``, any editor) → a deliberate
    per-page override (``pinned_at``, any editor) → the row of the document's
    configured ``editor``. This is what the library page file must show and what
    `pha review` must import into, or a per-page override would be invisible (or
    a later machine pass could shadow a human correction).
    """
    return (reviewed_edit_for_page(conn, page_id)
            or pinned_edit_for_page(conn, page_id)
            or (get_page_edit(conn, page_id, editor) if editor else None))


def effective_edits_for_document(
    conn: sqlite3.Connection, doc_id: int, editor: str | None
) -> list[sqlite3.Row]:
    """One row per page of `doc_id` that has any edit, best reading first.

    `effective_edit_for_page`'s rule applied to a whole document, in one pass:
    for each page take the reviewed row, else the pinned row, else the row for
    `editor`. Pages with no edit at all are absent (they get no library file).
    """
    rows = conn.execute(
        """SELECT pe.*, p.page_no FROM page_edits pe JOIN pages p ON p.id = pe.page_id
           WHERE p.document_id = ?""", (doc_id,)).fetchall()
    by_page: dict[int, list[sqlite3.Row]] = {}
    for r in rows:
        by_page.setdefault(int(r["page_id"]), []).append(r)
    out: list[sqlite3.Row] = []
    for page_id, group in by_page.items():
        reviewed = [r for r in group if row_get(r, "reviewed_at") is not None]
        pinned = [r for r in group if row_get(r, "pinned_at") is not None]
        chosen = None
        if reviewed:
            chosen = max(reviewed, key=lambda r: (row_get(r, "reviewed_at"), r["updated_at"] or 0))
        elif pinned:
            chosen = max(pinned, key=lambda r: (row_get(r, "pinned_at"), r["updated_at"] or 0))
        else:
            chosen = next((r for r in group if r["editor"] == editor), None)
        if chosen is not None:
            out.append(chosen)
    out.sort(key=lambda r: int(r["page_no"]))
    return out


def clear_edit_pins(conn: sqlite3.Connection, doc_id: int, page_no: int | None = None,
                    editor: str | None = None) -> int:
    """Clear the PIN on a document's page edits (all, or one page; optionally one
    editor). The text and the recorded provenance are kept — `pha edit --unpin`
    releases the protection only."""
    where = ["pe.pinned_at IS NOT NULL", "p.document_id = ?"]
    params: list = [int(doc_id)]
    if page_no is not None:
        where.append("p.page_no = ?")
        params.append(int(page_no))
    if editor is not None:
        where.append("pe.editor = ?")
        params.append(editor)
    cur = _write(
        conn,
        "UPDATE page_edits SET pinned_at = NULL WHERE id IN "
        f"(SELECT pe.id FROM page_edits pe JOIN pages p ON p.id = pe.page_id "
        f"WHERE {' AND '.join(where)})",
        tuple(params),
    )
    return int(cur.rowcount or 0)


def pinned_edit_counts(conn: sqlite3.Connection) -> dict[int, int]:
    """{document_id: number of pinned page edits} — for the `pha status` summary.

    `{}` on an archive whose DB predates the pin column (read-only commands run
    no migration), so `pha status` still answers instead of raising."""
    if not has_column(conn, "page_edits", "pinned_at"):
        return {}
    return {int(r["document_id"]): int(r["n"]) for r in conn.execute(
        "SELECT p.document_id, COUNT(*) n FROM page_edits pe JOIN pages p ON p.id = pe.page_id "
        "WHERE pe.pinned_at IS NOT NULL GROUP BY p.document_id"
    )}


def edits_for_document(
    conn: sqlite3.Connection, doc_id: int, editor: str
) -> list[sqlite3.Row]:
    return conn.execute(
        """SELECT pe.* FROM page_edits pe JOIN pages p ON p.id = pe.page_id
           WHERE p.document_id = ? AND pe.editor = ?""",
        (doc_id, editor),
    ).fetchall()


def clear_page_edits(conn: sqlite3.Connection, doc_id: int, editor: str) -> None:
    _write(
        conn,
        """DELETE FROM page_edits WHERE editor = ? AND page_id IN
           (SELECT id FROM pages WHERE document_id = ?)""",
        (editor, doc_id),
    )


# --------------------------------------------------------------------------- chunks

def clear_chunks(conn: sqlite3.Connection, doc_id: int) -> None:
    vector_state.mark_dirty(conn)
    _write(
        conn,
        "DELETE FROM chunks_fts WHERE rowid IN (SELECT id FROM chunks WHERE document_id = ?)",
        (doc_id,),
    )
    _write(conn, "DELETE FROM chunks WHERE document_id = ?", (doc_id,))


def clear_chunks_for_pages(conn: sqlite3.Connection, doc_id: int, page_ids) -> None:
    """Drop the chunks of JUST these pages — the page-scoped counterpart of
    `clear_chunks`, used by `pha reindex --doc N --page P` so the document's
    other pages keep their rows, their vectors and their ids untouched."""
    vector_state.mark_dirty(conn)
    page_ids = list(page_ids)
    if not page_ids:
        return
    marks = ",".join("?" * len(page_ids))
    _write(
        conn,
        f"DELETE FROM chunks_fts WHERE rowid IN "
        f"(SELECT id FROM chunks WHERE document_id = ? AND page_id IN ({marks}))",
        (doc_id, *page_ids),
    )
    _write(conn, f"DELETE FROM chunks WHERE document_id = ? AND page_id IN ({marks})",
           (doc_id, *page_ids))


def existing_chunks(conn: sqlite3.Connection, doc_id: int, page_ids=None) -> list[sqlite3.Row]:
    """The document's stored chunks (`page_id`, `chunk_no`, `variant`, `text`,
    `embedding`, `embed_model`), optionally only those of some pages.

    Used by `index_document` to find the vectors it can reuse instead of
    re-embedding an unchanged chunk."""
    if page_ids is None:
        return conn.execute(
            "SELECT page_id, chunk_no, variant, text, embedding, embed_model "
            "FROM chunks WHERE document_id = ?", (doc_id,)
        ).fetchall()
    page_ids = list(page_ids)
    if not page_ids:
        return []
    marks = ",".join("?" * len(page_ids))
    return conn.execute(
        f"SELECT page_id, chunk_no, variant, text, embedding, embed_model "
        f"FROM chunks WHERE document_id = ? AND page_id IN ({marks})",
        (doc_id, *page_ids),
    ).fetchall()


def any_embedded_chunk(conn: sqlite3.Connection, doc_id: int, page_ids=None) -> bool:
    """Would replacing these chunks also destroy a stored vector?

    The cheap existence test `index_document` uses when it is about to re-embed
    everything anyway (`--force`): it must not read every vector blob just to
    decide whether a failure would lose something.
    """
    if page_ids is None:
        return conn.execute(
            "SELECT 1 FROM chunks WHERE document_id = ? AND embedding IS NOT NULL LIMIT 1",
            (doc_id,),
        ).fetchone() is not None
    page_ids = list(page_ids)
    if not page_ids:
        return False
    marks = ",".join("?" * len(page_ids))
    return conn.execute(
        f"SELECT 1 FROM chunks WHERE document_id = ? AND page_id IN ({marks}) "
        f"AND embedding IS NOT NULL LIMIT 1",
        (doc_id, *page_ids),
    ).fetchone() is not None


def add_chunk(
    conn: sqlite3.Connection,
    doc_id: int,
    page_id: int,
    chunk_no: int,
    text: str,
    embedding: bytes | None,
    variant: str = "raw",
    embed_model: str | None = None,
) -> None:
    vector_state.mark_dirty(conn)
    cur = _write(
        conn,
        "INSERT INTO chunks (document_id, page_id, chunk_no, text, embedding, variant, embed_model) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (doc_id, page_id, chunk_no, text, embedding, variant, embed_model),
    )
    _write(conn, "INSERT INTO chunks_fts (rowid, text) VALUES (?, ?)", (cur.lastrowid, text))


def chunk_stats(conn: sqlite3.Connection, doc_id: int | None = None) -> dict:
    """Per-document chunk counts: {document_id: {"chunks": n, "embedded": m}}.

    `embedded` counts chunks with a stored vector (`embedding IS NOT NULL`).
    A document whose `embedded` < `chunks` is indexed text-only (the embed
    endpoint was unreachable when it was indexed) and needs `pha reindex` to
    gain semantic search. With `doc_id` given, only that document is included.

    Counted in two index-only passes (all chunks; embedded chunks via the
    partial `idx_chunks_embedded`) rather than one grouped scan that has to
    read every embedding blob.
    """
    where, params = (" WHERE document_id = ?", (doc_id,)) if doc_id is not None else ("", ())
    totals = {r["document_id"]: r["n"] for r in conn.execute(
        "SELECT document_id, COUNT(*) n FROM chunks" + where + " GROUP BY document_id", params)}
    embedded = {r["document_id"]: r["e"] for r in conn.execute(
        "SELECT document_id, COUNT(*) e FROM chunks" + where
        + (" AND " if where else " WHERE ") + "embedding IS NOT NULL GROUP BY document_id", params)}
    return {d: {"chunks": n, "embedded": embedded.get(d, 0)} for d, n in totals.items()}


def chunk_ids_in_collection(conn: sqlite3.Connection, collection: str | None) -> set[int]:
    """Chunk ids under a collection/dir — the mask a cached vector search needs.

    The cache holds every vector in one matrix, so a collection-scoped query
    cannot ask the database to restrict the scan; it intersects the cache with
    these ids instead.
    """
    clause, params = _dir_clause(collection)
    if not clause:
        return {row[0] for row in conn.execute(
            "SELECT id FROM chunks WHERE embedding IS NOT NULL")}
    sql = ("SELECT c.id FROM chunks c JOIN documents d ON d.id = c.document_id "
           "WHERE c.embedding IS NOT NULL" + clause)
    return {row[0] for row in conn.execute(sql, params)}


def record_rows_by_ids(conn: sqlite3.Connection, record_ids: list[int]) -> dict[int, sqlite3.Row]:
    """The decoration rows for record ids a cached search chose."""
    if not record_ids:
        return {}
    marks = ",".join("?" * len(record_ids))
    sql = ("SELECT re.record_id, re.embedding, r.document_id, r.encoder, "
           "r.kind AS record_kind, r.source, r.data, d.filename, d.dir_path "
           "FROM record_embeddings re "
           "JOIN records r ON r.id = re.record_id "
           "JOIN documents d ON d.id = r.document_id "
           f"WHERE re.record_id IN ({marks})")
    return {row["record_id"]: row for row in conn.execute(sql, list(record_ids))}


def all_embeddings(
    conn: sqlite3.Connection, collection: str | None = None,
    embed_model: str | None = None,
) -> list[tuple[int, bytes]]:
    """Every stored chunk vector, optionally only those of one embed model.

    Two vectors can be compared only when the SAME model produced them, so a
    semantic search passes the model it embeds the query with: scoring a
    q4_k_s query against q4_k_m vectors (a different quantization of the same
    base model, hence the same dimension) does not error — it silently ranks
    the other model's chunks out of the top results. Omitting `embed_model`
    keeps the old "everything" behaviour for callers that only count rows.
    """
    clause, params = _dir_clause(collection)
    sql = (
        "SELECT c.id, c.embedding FROM chunks c "
        "JOIN documents d ON d.id = c.document_id "
        "WHERE c.embedding IS NOT NULL"
    )
    if embed_model is not None:
        sql += " AND c.embed_model = ?"
        params.append(embed_model)
    if clause:
        sql += clause
    return conn.execute(sql, params).fetchall()


def _has_index(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'index' AND name = ? LIMIT 1",
        (name,),
    ).fetchone() is not None


def embedding_model_counts(conn: sqlite3.Connection,
                            with_documents: bool = True) -> list[dict]:
    """Stored chunk vectors grouped by the model that produced them.

    Needs `idx_chunks_embed_model`: without it this visits every row of the
    blob-bearing `chunks` table (tens of seconds on a large archive), and the
    commands that read it (`pha status`, `pha search`) are read-only and cannot
    create the index themselves. Returns `[]` when the index is absent, so a
    read-only archive keeps a fast status instead of blocking on a full scan —
    any write command creates the index once, after which the split is shown.
    """
    if not _has_index(conn, "idx_chunks_embed_model"):
        return []
    # `COUNT(DISTINCT document_id)` cannot be answered from the embed_model
    # index (document_id is not in it), so it scans the blob-bearing table. A
    # search only needs the per-model CHUNK split, and paying that scan on every
    # semantic query cost 72 s on a 529k-chunk archive for the answer "nothing
    # is stale", so callers that do not report documents turn it off.
    documents = (", COUNT(DISTINCT document_id) AS documents"
                 if with_documents else "")
    rows = conn.execute(
        "SELECT IFNULL(embed_model, '') AS model, COUNT(*) AS chunks"
        + documents +
        " FROM chunks WHERE embedding IS NOT NULL GROUP BY embed_model "
        "ORDER BY chunks DESC"
    ).fetchall()
    return [{"model": r["model"] or None, "chunks": r["chunks"],
             "documents": (r["documents"] if with_documents else None)}
            for r in rows]


def stale_embedding_stats(conn: sqlite3.Connection,
                          embed_model: str | None) -> dict:
    """Chunks whose stored vector came from a DIFFERENT model than `embed_model`.

    These are the vectors a semantic search cannot score with a query embedded
    by `embed_model`, so a mixed index silently covers only part of the archive.
    `documents` counts distinct documents (the per-model sums would double-count
    a document that is itself split across two models). Zeros when the model
    index is absent (see `embedding_model_counts`).
    """
    counts = embedding_model_counts(conn, with_documents=False)
    if not counts:
        return {"chunks": 0, "documents": 0, "models": []}
    current = embed_model or ""
    models = [
        (r["model"] or None, r["chunks"])
        for r in counts
        if (r["model"] or "") != current
    ]
    other_chunks = sum(n for _m, n in models)
    if not other_chunks:
        # The common case: the whole index is one model's. Derive it from the
        # per-model counts (a covering index scan) and stop — the COUNT(DISTINCT
        # document_id) below is a full scan of the blob-bearing chunks table,
        # measured at 72 s on a 529k-chunk archive, and it was being paid on
        # EVERY semantic query just to say "nothing is stale".
        return {"chunks": 0, "documents": 0, "models": []}
    row = conn.execute(
        "SELECT COUNT(DISTINCT document_id) AS documents "
        "FROM chunks WHERE embedding IS NOT NULL AND IFNULL(embed_model, '') != ?",
        (current,),
    ).fetchone()
    return {"chunks": other_chunks, "documents": row["documents"],
            "models": models}


def get_chunk_text(conn: sqlite3.Connection, chunk_id: int) -> str | None:
    row = conn.execute("SELECT text FROM chunks WHERE id = ?", (chunk_id,)).fetchone()
    return row["text"] if row else None


# --------------------------------------------------------------------------- search

def build_fts_query(query: str) -> str:
    """Wrap each term in quotes so FTS5 treats it literally; supports "phrases"."""
    tokens = re.findall(r'"[^"]+"|\S+', query)
    parts = []
    for t in tokens:
        if t.startswith('"') and t.endswith('"') and len(t) > 2:
            parts.append(t)
        else:
            parts.append('"' + t.replace('"', "") + '"')
    return " AND ".join(parts) or '""'


def keyword_search(
    conn: sqlite3.Connection, query: str, limit: int = 10, collection: str | None = None
) -> list[sqlite3.Row]:
    fts_q = build_fts_query(query)
    clause, params = _dir_clause(collection)
    return conn.execute(
        """SELECT c.id AS chunk_id, c.document_id, c.page_id, p.page_no, c.chunk_no, c.text, c.variant,
                  d.dir_path,
                  -bm25(chunks_fts) AS bm,
                  snippet(chunks_fts, 0, '…', '…', '…', 28) AS snippet
           FROM chunks_fts
           JOIN chunks c ON c.id = chunks_fts.rowid
           JOIN pages p ON p.id = c.page_id
           JOIN documents d ON d.id = c.document_id
           WHERE chunks_fts MATCH ?"""
        + clause
        + """
           ORDER BY bm25(chunks_fts)
           LIMIT ?""",
        (fts_q, *params, limit),
    ).fetchall()


# --------------------------------------------------------------------------- misc

def _now() -> float:
    import time

    return time.time()


def _write(conn: sqlite3.Connection, sql: str, params=()):
    """Execute a write, retrying through transient 'database is locked'
    (watcher + manual scans + monitor queries share the DB)."""
    import time as _t

    for attempt in range(6):
        try:
            return conn.execute(sql, params)
        except sqlite3.OperationalError as e:
            if "locked" not in str(e).lower() or attempt >= 5:
                raise
            _t.sleep(1 + attempt * 2)


# --------------------------------------------------------------------------- records (encoders)

RECORD_START_PAGE_KEYS = ("page_start", "page", "start_page", "source_page")


def _as_record_dict(data) -> dict:
    """Best-effort parse of a record payload for derived indexing."""
    if isinstance(data, dict):
        return data
    if not isinstance(data, str):
        return {}
    try:
        parsed = json.loads(data)
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def record_start_page(rec: dict) -> object | None:
    """Return the record's starting PDF page using the encoders' spellings.

    The current archive has two live spellings: `page_start` (Documenta
    Indica / letters / apparatus) and `page` (the older letters encoder and
    the sample archive). New encoders should emit `page_start`; the others
    remain accepted aliases so existing records keep working.
    """
    for key in RECORD_START_PAGE_KEYS:
        value = rec.get(key)
        if value is None or value == "":
            continue
        if isinstance(value, (str, int, float)):
            return value
    return None


def record_search_text(rec: dict) -> str:
    """Deterministic searchable projection of one record's JSON object.

    Scalar leaves are rendered as `key: value`, one per line, preserving JSON
    insertion order. Keys are included deliberately: they make vocabulary such
    as `from` / `to` / `place` searchable in a stable way without indexing the
    raw JSON punctuation.
    """
    if not isinstance(rec, dict):
        return ""
    lines: list[str] = []
    for key, value in rec.items():
        if not isinstance(key, str):
            continue
        if isinstance(value, bool):
            lines.append(f"{key}: {'true' if value else 'false'}")
        elif isinstance(value, (str, int, float)):
            text = str(value).strip()
            if text:
                lines.append(f"{key}: {text}")
    return "\n".join(lines)


def _backfill_records_index(conn: sqlite3.Connection) -> None:
    """Backfill derived record search columns/FTS rows on a writer connect.

    Existing archives predate `records.search_text` and `records_fts`; add
    the missing pieces idempotently. This is a writer-only path (connect()
    skips it for read-only query commands).
    """
    if not records_fts_exists(conn):
        return
    rows = conn.execute(
        "SELECT id, data, search_text, source FROM records "
        "WHERE search_text IS NULL OR search_text = '' "
        "OR source IS NULL OR source = ''"
    ).fetchall()
    for row in rows:
        rec = _as_record_dict(row["data"])
        text = record_search_text(rec)
        page = record_start_page(rec)
        if row["search_text"] is None or row["search_text"] == "":
            _write(conn, "UPDATE records SET search_text = ? WHERE id = ?", (text, row["id"]))
        if (row["source"] is None or row["source"] == "") and page is not None:
            _write(conn, "UPDATE records SET source = ? WHERE id = ?", (str(page), row["id"]))
    missing = conn.execute(
        "SELECT r.id, r.search_text FROM records r "
        "WHERE r.search_text IS NOT NULL AND r.search_text <> '' "
        "AND r.id NOT IN (SELECT rowid FROM records_fts)"
    ).fetchall()
    for row in missing:
        _write(conn, "INSERT INTO records_fts (rowid, text) VALUES (?, ?)",
               (row["id"], row["search_text"]))


def records_fts_exists(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'records_fts'"
    ).fetchone()
    return row is not None


def record_embeddings_exist(conn: sqlite3.Connection) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'record_embeddings'"
    ).fetchone()
    return row is not None


def set_record_embedding(conn: sqlite3.Connection, record_id: int,
                         embedding: bytes, embed_model: str | None) -> None:
    import time as _t
    vector_state.mark_dirty(conn)

    _write(
        conn,
        "INSERT INTO record_embeddings (record_id, embedding, embed_model, updated_at) "
        "VALUES (?, ?, ?, ?) "
        "ON CONFLICT(record_id) DO UPDATE SET "
        "embedding = excluded.embedding, embed_model = excluded.embed_model, "
        "updated_at = excluded.updated_at",
        (record_id, embedding, embed_model, _t.time()),
    )


def clear_record_embeddings(conn: sqlite3.Connection, doc_id: int) -> None:
    vector_state.mark_dirty(conn)
    conn.execute(
        "DELETE FROM record_embeddings WHERE record_id IN "
        "(SELECT id FROM records WHERE document_id = ?)",
        (doc_id,),
    )


def all_record_embeddings(
    conn: sqlite3.Connection,
    collection: str | None = None,
    encoder: str | None = None,
    record_kind: str | None = None,
    embed_model: str | None = None,
    fields: dict | None = None,
    ignore_case: bool = False,
) -> list[sqlite3.Row]:
    if not record_embeddings_exist(conn):
        return []
    clause, params = _dir_clause(collection)
    where = []
    if clause:
        where.append(clause.lstrip(" AND "))
    if encoder:
        where.append("r.encoder = ?")
        params.append(encoder)
    if record_kind:
        where.append("r.kind = ?")
        params.append(record_kind)
    if embed_model:
        where.append("re.embed_model = ?")
        params.append(embed_model)
    field_sql, field_params = record_field_clause(fields, ignore_case=ignore_case)
    if field_sql:
        where.append(field_sql.lstrip(" AND "))
        params.extend(field_params)
    sql = (
        "SELECT re.record_id, re.embedding, r.document_id, r.encoder, "
        "r.kind AS record_kind, r.source, r.data, d.filename, d.dir_path "
        "FROM record_embeddings re "
        "JOIN records r ON r.id = re.record_id "
        "JOIN documents d ON d.id = r.document_id"
    )
    if where:
        sql += " WHERE " + " AND ".join(where)
    return conn.execute(sql, params).fetchall()


def record_embedding_stats(conn: sqlite3.Connection, doc_id: int | None = None) -> dict:
    if not record_embeddings_exist(conn):
        return {}
    where = ""
    params: list = []
    if doc_id is not None:
        where = " WHERE r.document_id = ?"
        params = [doc_id]
    rows = conn.execute(
        "SELECT r.document_id, COUNT(*) n FROM record_embeddings re "
        "JOIN records r ON r.id = re.record_id" + where + " GROUP BY r.document_id",
        params,
    ).fetchall()
    return {r["document_id"]: r["n"] for r in rows}


def stale_record_embedding_stats(conn: sqlite3.Connection,
                                 embed_model: str | None) -> dict:
    """Record vectors produced by a DIFFERENT model than `embed_model`.

    The record semantic arm filters by model (comparing two models' vectors is
    meaningless), so these records are invisible to it until
    `pha reindex --source records` re-embeds them. The table is small, so this
    needs no index.
    """
    if not record_embeddings_exist(conn):
        return {"records": 0, "documents": 0, "models": []}
    row = conn.execute(
        "SELECT COUNT(*) AS records, COUNT(DISTINCT r.document_id) AS documents "
        "FROM record_embeddings re JOIN records r ON r.id = re.record_id "
        "WHERE IFNULL(re.embed_model, '') != ?",
        (embed_model or "",),
    ).fetchone()
    models = [
        r["model"] for r in conn.execute(
            "SELECT DISTINCT IFNULL(embed_model, '') AS model FROM record_embeddings "
            "WHERE IFNULL(embed_model, '') != ?", (embed_model or "",))
    ]
    return {"records": row["records"], "documents": row["documents"],
            "models": models}


def clear_records(conn: sqlite3.Connection, doc_id: int, encoder: str,
                  keep_pinned: bool = True) -> int:
    """Delete a document's records for one encoder; pinned rows survive.

    A pinned record was extracted deliberately from one named page
    (`pha encode --page N`), so a bulk `pha encode` / `--reprocess` must not
    discard it. Its FTS row and its vector are kept with it — deleting those
    would leave a record that is not findable, which is the only thing a record
    is for. `pha encode --unpin` is how a pin is released so the next bulk pass
    may overwrite it. Returns the number of records deleted.
    """
    scope = "document_id = ? AND encoder = ?"
    params: tuple = (doc_id, encoder)
    if keep_pinned:
        scope += " AND pinned_at IS NULL"
    conn.execute(
        f"DELETE FROM record_embeddings WHERE record_id IN "
        f"(SELECT id FROM records WHERE {scope})", params,
    )
    conn.execute(
        f"DELETE FROM records_fts WHERE rowid IN "
        f"(SELECT id FROM records WHERE {scope})", params,
    )
    cur = _write(conn, f"DELETE FROM records WHERE {scope}", params)
    return int(cur.rowcount or 0)


def delete_records(conn: sqlite3.Connection, record_ids) -> int:
    """Delete specific records (with their FTS row and vector). Returns the count.

    `pha encode --page N` uses this to replace the records that started on the
    page it re-encoded, and (`--replace`) the superseded record on another page;
    a scoped `clear_records` cannot express either.
    """
    ids = [int(r) for r in (record_ids or [])]
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    conn.execute(f"DELETE FROM record_embeddings WHERE record_id IN ({marks})", ids)
    conn.execute(f"DELETE FROM records_fts WHERE rowid IN ({marks})", ids)
    cur = _write(conn, f"DELETE FROM records WHERE id IN ({marks})", ids)
    return int(cur.rowcount or 0)


def add_record(
    conn: sqlite3.Connection,
    doc_id: int,
    encoder: str,
    kind: str | None,
    data: str,
    source: str | None = None,
    filters: str | None = None,
    *,
    pinned: bool = False,
    encoder_model: str | None = None,
) -> int:
    """Insert one record (and its FTS row). Returns the new record id.

    `pinned` marks a deliberate per-page extraction that a later bulk encode
    must keep; `encoder_model` is the resolved model interface that produced it
    (NULL for rows written before this was recorded).
    """
    import time as _t

    rec = _as_record_dict(data)
    search_text = record_search_text(rec)
    if not source:
        page = record_start_page(rec)
        source = str(page) if page is not None else ""
    cur = _write(
        conn,
        "INSERT INTO records (document_id, encoder, kind, data, source, created_at, "
        "filters, search_text, pinned_at, encoder_model) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (doc_id, encoder, kind, data, source, _t.time(), filters, search_text,
         _now() if pinned else None, encoder_model),
    )
    _write(conn, "INSERT INTO records_fts (rowid, text) VALUES (?, ?)",
           (cur.lastrowid, search_text))
    return int(cur.lastrowid)


def set_record_pins(conn: sqlite3.Connection, record_ids, pinned: bool = True) -> int:
    """Pin (or release) specific record rows. Returns the rows changed."""
    ids = [int(r) for r in (record_ids or [])]
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    cur = _write(conn, f"UPDATE records SET pinned_at = ? WHERE id IN ({marks})",
                 tuple([_now() if pinned else None] + ids))
    return int(cur.rowcount or 0)


def clear_record_pins(conn: sqlite3.Connection, doc_id: int,
                      page_no: int | None = None) -> int:
    """Release the pins on a document's records (all, or those starting on one
    page). The records and their provenance are kept — `--unpin` only lifts the
    protection, exactly like the page/edition pins."""
    sql = ("UPDATE records SET pinned_at = NULL WHERE document_id = ? "
           "AND pinned_at IS NOT NULL")
    params: tuple = (doc_id,)
    if page_no is not None:
        sql += " AND CAST(source AS INTEGER) = ?"
        params = (doc_id, int(page_no))
    cur = _write(conn, sql, params)
    return int(cur.rowcount or 0)


def pinned_record_counts(conn: sqlite3.Connection) -> dict[int, int]:
    """{document_id: pinned record count} for `pha status`.

    `{}` on an archive whose DB predates the pin column (read-only commands run
    no migration), like `pinned_counts` for pages."""
    if not has_column(conn, "records", "pinned_at"):
        return {}
    return {int(r["document_id"]): int(r["n"]) for r in conn.execute(
        "SELECT document_id, COUNT(*) n FROM records "
        "WHERE pinned_at IS NOT NULL GROUP BY document_id")}


_RECORD_FIELD_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def record_field_clause(fields: dict | None, alias: str = "r",
                        ignore_case: bool = False) -> tuple[str, list]:
    """SQL fragment filtering records by exact JSON field value.

    Field names are restricted to a simple identifier pattern and the value is
    always parameterised, so this cannot be used for SQL injection. The JSON
    value is cast to text so "69" matches a numeric page field as well.
    `ignore_case` uses SQLite NOCASE for ASCII case-insensitivity.
    """
    clauses: list[str] = []
    params: list = []
    for name, value in (fields or {}).items():
        name = str(name)
        if not _RECORD_FIELD_RE.fullmatch(name):
            raise ValueError(
                f"invalid record field name {name}; "
                "use letters, digits and underscores, starting with a letter or underscore"
            )
        expr = f"CAST(json_extract({alias}.data, '$.{name}') AS TEXT)"
        if ignore_case:
            expr += " COLLATE NOCASE"
        clauses.append(f"{expr} = ?")
        params.append(str(value))
    if not clauses:
        return "", []
    return " AND " + " AND ".join(clauses), params


def _record_filter_where(
    document_id: int | None = None,
    collection: str | None = None,
    encoder: str | None = None,
    record_kind: str | None = None,
    fields: dict | None = None,
    ignore_case: bool = False,
    page: int | None = None,
) -> tuple[str, list]:
    """Shared WHERE fragment for record listings (`r` = records, `d` = documents)."""
    where: list[str] = []
    params: list = []
    if document_id is not None:
        where.append("r.document_id = ?")
        params.append(int(document_id))
    if page is not None:
        # `records.source` is the normalised START page (written by add_record
        # from page_start/page/start_page/source_page). A record spanning
        # several pages is still found only on the page it starts on.
        where.append("r.source = ?")
        params.append(str(int(page)))
    clause, dir_params = _dir_clause(collection, alias="d")
    if clause:
        where.append(clause.lstrip(" AND "))
        params.extend(dir_params)
    if encoder:
        where.append("r.encoder = ?")
        params.append(encoder)
    if record_kind:
        where.append("r.kind = ?")
        params.append(record_kind)
    field_sql, field_params = record_field_clause(
        fields, alias="r", ignore_case=ignore_case)
    if field_sql:
        where.append(field_sql.lstrip(" AND "))
        params.extend(field_params)
    return (" WHERE " + " AND ".join(where)) if where else "", params


def record_field_search(
    conn: sqlite3.Connection,
    limit: int = 10,
    collection: str | None = None,
    encoder: str | None = None,
    record_kind: str | None = None,
    fields: dict | None = None,
    ignore_case: bool = False,
    document_id: int | None = None,
    offset: int = 0,
    page: int | None = None,
) -> list[sqlite3.Row]:
    """List records matching exact JSON field filters, without a text query.

    `document_id` scopes the listing to one document, `page` to records that
    START on that page, and `offset` paginates a large set; the order
    (document, record source page, record id) is stable, so consecutive pages
    neither overlap nor skip. Returns [] on an archive whose DB predates the
    `records` table, like the rest of the read helpers.
    """
    # Build the filter first: an invalid --field name is a usage error on every
    # archive, including one whose DB has no records table yet.
    where, params = _record_filter_where(
        document_id=document_id, collection=collection, encoder=encoder,
        record_kind=record_kind, fields=fields, ignore_case=ignore_case,
        page=page,
    )
    if not _table_exists(conn, "records"):
        return []
    # The pin/provenance columns are optional: a read-only command runs no
    # migration, so an archive opened before this schema must still list.
    extra = ""
    if has_column(conn, "records", "pinned_at"):
        extra += ", r.pinned_at"
    if has_column(conn, "records", "encoder_model"):
        extra += ", r.encoder_model"
    sql = (
        "SELECT r.id AS record_id, r.document_id, r.encoder, "
        "r.kind AS record_kind, r.source, r.data, r.created_at, "
        "d.filename, d.dir_path, d.path, "
        "0.0 AS bm, '' AS snippet" + extra + " "
        "FROM records r JOIN documents d ON d.id = r.document_id"
    )
    sql += where
    sql += (" ORDER BY r.document_id, CAST(r.source AS INTEGER), r.id "
            "LIMIT ? OFFSET ?")
    params += [int(limit), int(offset)]
    return conn.execute(sql, params).fetchall()


def count_records(
    conn: sqlite3.Connection,
    *,
    document_id: int | None = None,
    collection: str | None = None,
    encoder: str | None = None,
    record_kind: str | None = None,
    fields: dict | None = None,
    ignore_case: bool = False,
    page: int | None = None,
) -> int:
    """Number of records matching the same filters as `record_field_search`."""
    where, params = _record_filter_where(
        document_id=document_id, collection=collection, encoder=encoder,
        record_kind=record_kind, fields=fields, ignore_case=ignore_case,
        page=page,
    )
    if not _table_exists(conn, "records"):
        return 0
    return conn.execute(
        "SELECT COUNT(*) AS n FROM records r "
        "JOIN documents d ON d.id = r.document_id" + where,
        params,
    ).fetchone()["n"]


def record_listing(
    conn: sqlite3.Connection,
    limit: int = 20,
    offset: int = 0,
    *,
    document_id: int | None = None,
    collection: str | None = None,
    encoder: str | None = None,
    record_kind: str | None = None,
    fields: dict | None = None,
    ignore_case: bool = False,
    page: int | None = None,
) -> dict:
    """One page of records plus the total matching the filters.

    The read side of `pha records`: no text query and no FTS, so it works on
    an archive whose record index was never built, and it never calls a model.
    """
    limit = max(1, int(limit))
    offset = max(0, int(offset))
    total = count_records(
        conn, document_id=document_id, collection=collection,
        encoder=encoder, record_kind=record_kind, fields=fields,
        ignore_case=ignore_case, page=page,
    )
    records = record_field_search(
        conn, limit=limit, collection=collection, encoder=encoder,
        record_kind=record_kind, fields=fields, ignore_case=ignore_case,
        document_id=document_id, offset=offset, page=page,
    )
    return {"total": total, "limit": limit, "offset": offset, "records": records}


def record_public(row) -> dict:
    """The public projection of one records row.

    `row` must come from `record_field_search` / `record_listing` (the `id` is
    aliased `record_id` and the document join supplies filename/dir_path/path).
    Keeping this in one place is what will stop `pha records --json` and the
    served endpoints/view from drifting apart; `pha records` uses it today.
    """
    data = _as_record_dict(row["data"])
    return {
        "id": row["record_id"],
        "document_id": row["document_id"],
        "filename": row["filename"],
        "collection": row["dir_path"] or "(root)",
        "path": row["path"],
        "page_no": record_start_page(data),
        "encoder": row["encoder"],
        "kind": row["record_kind"],
        "created_at": row["created_at"],
        # A pinned record was extracted deliberately from one page
        # (`pha encode --page N`); `encoder_model` says which model produced it.
        "pinned": bool(row_get(row, "pinned_at")),
        "encoder_model": row_get(row, "encoder_model"),
        "data": data,
    }


def page_records(conn: sqlite3.Connection, document_id: int, page_no: int) -> list[dict]:
    """Records whose START page is `page_no`, in the per-page public shape.

    Start-page semantics: `records.source` is normalised by `add_record`, so a
    record spanning several pages is listed only on the page it starts on.
    `data` is the parsed record object (never the raw JSON string). Returns []
    on an archive whose DB predates the `records` table.
    """
    if not _table_exists(conn, "records"):
        return []
    extra = ""
    if has_column(conn, "records", "pinned_at"):
        extra += ", pinned_at"
    if has_column(conn, "records", "encoder_model"):
        extra += ", encoder_model"
    rows = conn.execute(
        f"SELECT id, encoder, kind, data{extra} FROM records "
        "WHERE document_id = ? AND source = ? ORDER BY id",
        (int(document_id), str(int(page_no))),
    ).fetchall()
    return [{"id": r["id"], "encoder": r["encoder"], "kind": r["kind"],
             "pinned": bool(row_get(r, "pinned_at")),
             "encoder_model": row_get(r, "encoder_model"),
             "data": _as_record_dict(r["data"])} for r in rows]


def record_encoders_for_document(conn: sqlite3.Connection, document_id: int) -> list[str]:
    """Encoder ids that have rows for one document, sorted (used by export)."""
    if not _table_exists(conn, "records"):
        return []
    return [r["encoder"] for r in conn.execute(
        "SELECT DISTINCT encoder FROM records WHERE document_id = ? "
        "ORDER BY encoder", (int(document_id),))]


def record_stats(conn: sqlite3.Connection) -> dict:
    """Archive-wide record totals for `pha status` / `pha_extraction_status`.

    Returns zeros (never an error) on an archive whose DB predates encoder
    records, so status keeps working there.
    """
    if not _table_exists(conn, "records"):
        return {"total": 0, "documents": 0, "embedded": 0, "by_encoder": {}}
    row = conn.execute(
        "SELECT COUNT(*) AS total, COUNT(DISTINCT document_id) AS documents "
        "FROM records"
    ).fetchone()
    embedded = 0
    if record_embeddings_exist(conn):
        embedded = conn.execute(
            "SELECT COUNT(*) AS n FROM record_embeddings").fetchone()["n"]
    by_encoder = {
        r["encoder"]: r["n"] for r in conn.execute(
            "SELECT encoder, COUNT(*) AS n FROM records "
            "GROUP BY encoder ORDER BY n DESC, encoder")
    }
    return {"total": row["total"], "documents": row["documents"],
            "embedded": embedded, "by_encoder": by_encoder}


def record_counts_by_document(conn: sqlite3.Connection) -> dict[int, int]:
    """{document_id: record count} for the per-document `pha status` lines."""
    if not _table_exists(conn, "records"):
        return {}
    return {
        r["document_id"]: r["n"] for r in conn.execute(
            "SELECT document_id, COUNT(*) AS n FROM records GROUP BY document_id")
    }


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone() is not None


def record_keyword_search(
    conn: sqlite3.Connection,
    query: str,
    limit: int = 10,
    collection: str | None = None,
    encoder: str | None = None,
    record_kind: str | None = None,
    fields: dict | None = None,
    ignore_case: bool = False,
) -> list[sqlite3.Row]:
    """FTS5 search over the derived record search text.

    Returns [] when the archive has not been migrated yet (an older DB opened
    by a read-only query command), so callers can degrade with a note instead
    of failing.
    """
    if not records_fts_exists(conn):
        return []
    fts_q = build_fts_query(query)
    clause, params = _dir_clause(collection)
    if encoder:
        clause += " AND r.encoder = ?"
        params.append(encoder)
    if record_kind:
        clause += " AND r.kind = ?"
        params.append(record_kind)
    field_sql, field_params = record_field_clause(fields, ignore_case=ignore_case)
    clause += field_sql
    params += field_params
    return conn.execute(
        """SELECT r.id AS record_id, r.document_id, r.encoder,
                  r.kind AS record_kind, r.source, r.data,
                  d.filename, d.dir_path,
                  -bm25(records_fts) AS bm,
                  snippet(records_fts, 0, '...', '...', '...', 28) AS snippet
           FROM records_fts
           JOIN records r ON r.id = records_fts.rowid
           JOIN documents d ON d.id = r.document_id
           WHERE records_fts MATCH ?"""
        + clause
        + """
           ORDER BY bm25(records_fts)
           LIMIT ?""",
        (fts_q, *params, limit),
    ).fetchall()


def rebuild_records_index(
    conn: sqlite3.Connection,
    doc_ids: list[int] | None = None,
    force: bool = False,
) -> int:
    """Rebuild records.search_text and records_fts for a scope.

    `force` recomputes every selected row; otherwise only rows whose
    search_text is missing are recomputed, but the FTS rows are always
    rebuilt for the scope so stale entries cannot survive. Returns the
    number of records touched.
    """
    if not records_fts_exists(conn):
        return 0
    where = ""
    params: list = []
    if doc_ids:
        marks = ",".join("?" * len(doc_ids))
        where = f" WHERE document_id IN ({marks})"
        params = list(doc_ids)
    rows = conn.execute(
        "SELECT id, data, search_text, source FROM records" + where, params
    ).fetchall()
    if doc_ids:
        conn.execute(
            "DELETE FROM records_fts WHERE rowid IN "
            "(SELECT id FROM records WHERE document_id IN (" + ",".join("?" * len(doc_ids)) + "))",
            list(doc_ids),
        )
    else:
        conn.execute("DELETE FROM records_fts")
    for row in rows:
        rec = _as_record_dict(row["data"])
        text = row["search_text"]
        if force or not text:
            text = record_search_text(rec)
            _write(conn, "UPDATE records SET search_text = ? WHERE id = ?", (text, row["id"]))
        page = record_start_page(rec)
        if (row["source"] is None or row["source"] == "") and page is not None:
            _write(conn, "UPDATE records SET source = ? WHERE id = ?", (str(page), row["id"]))
        if text:
            _write(conn, "INSERT INTO records_fts (rowid, text) VALUES (?, ?)", (row["id"], text))
    return len(rows)


def records_for_document(conn: sqlite3.Connection, doc_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM records WHERE document_id = ? ORDER BY id", (doc_id,)
    ).fetchall()


# --------------------------------------------------------------------------- notes (memory)

def notes_table_exists(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='notes'"
    ).fetchone() is not None


def notes_fts_exists(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='notes_fts'"
    ).fetchone() is not None


def note_chunks_table_exists(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='note_chunks'"
    ).fetchone() is not None


def all_notes(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """Every indexed note, `name`-ordered. [] when the index was never built."""
    if not notes_table_exists(conn):
        return []
    return conn.execute("SELECT * FROM notes ORDER BY name").fetchall()


def get_note(conn: sqlite3.Connection, note_id: int | None = None,
             name: str | None = None) -> sqlite3.Row | None:
    if not notes_table_exists(conn):
        return None
    if note_id is not None:
        return conn.execute("SELECT * FROM notes WHERE id = ?", (int(note_id),)).fetchone()
    return conn.execute("SELECT * FROM notes WHERE name = ?", (name,)).fetchone()


def delete_note(conn: sqlite3.Connection, note_id: int) -> None:
    if notes_fts_exists(conn):
        _write(conn, "DELETE FROM notes_fts WHERE rowid = ?", (int(note_id),))
    # Explicit rather than relying on ON DELETE CASCADE: not every connection
    # (e.g. an older archive opened by a read-only path) enforces foreign keys.
    if note_chunks_table_exists(conn):
        _write(conn, "DELETE FROM note_chunks WHERE note_id = ?", (int(note_id),))
    _write(conn, "DELETE FROM notes WHERE id = ?", (int(note_id),))


def upsert_note(
    conn: sqlite3.Connection,
    *,
    name: str,
    path: str,
    title: str | None,
    mtime: float | None,
    size_bytes: int | None,
    sha256: str | None,
    text: str,
    embedding: bytes | None = None,
    embed_model: str | None = None,
    fts_text: str | None = None,
) -> int:
    """Insert or update one note, keeping `notes_fts` in step. Returns the id.

    The FTS row is keyed by the note's own id (the table is standalone, not an
    external-content table), so replacing a note deletes its old FTS row first —
    otherwise a corrected note would keep matching its withdrawn wording.
    `fts_text` is what goes into the index when it should differ from the stored
    file text (`notes.search_text`: title, prose, then front matter — so a hit
    yields a prose snippet instead of a screen of YAML).
    """
    indexed_text = text if fts_text is None else fts_text
    row = conn.execute("SELECT id FROM notes WHERE name = ?", (name,)).fetchone()
    now = _now()
    if row is None:
        cur = _write(
            conn,
            "INSERT INTO notes (name, path, title, mtime, size_bytes, sha256, text, "
            "embedding, embed_model, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (name, path, title, mtime, size_bytes, sha256, text, embedding,
             embed_model, now),
        )
        note_id = int(cur.lastrowid)
    else:
        note_id = int(row["id"])
        _write(
            conn,
            "UPDATE notes SET path=?, title=?, mtime=?, size_bytes=?, sha256=?, "
            "text=?, embedding=?, embed_model=?, updated_at=? WHERE id=?",
            (path, title, mtime, size_bytes, sha256, text, embedding,
             embed_model, now, note_id),
        )
    if notes_fts_exists(conn):
        _write(conn, "DELETE FROM notes_fts WHERE rowid = ?", (note_id,))
        if indexed_text:
            _write(conn, "INSERT INTO notes_fts (rowid, text) VALUES (?, ?)",
                   (note_id, indexed_text))
    return note_id


def set_note_embedding(conn: sqlite3.Connection, note_id: int, embedding: bytes,
                       embed_model: str | None) -> None:
    if notes_table_exists(conn):
        _write(conn, "UPDATE notes SET embedding = ?, embed_model = ? WHERE id = ?",
               (embedding, embed_model, int(note_id)))


def replace_note_chunks(conn: sqlite3.Connection, note_id: int,
                        chunks: list[tuple[int, str, bytes | None, str | None]]) -> int:
    vector_state.mark_dirty(conn)
    """Replace a note's chunk rows with `(chunk_no, text, embedding, model)`.

    Empty `chunks` clears them, which is what a note whose text changed but
    whose re-embed failed must do: keeping the old chunks would leave vectors
    pointing at withdrawn wording.
    """
    if not note_chunks_table_exists(conn):
        return 0
    _write(conn, "DELETE FROM note_chunks WHERE note_id = ?", (int(note_id),))
    for chunk_no, text, blob, model in chunks:
        _write(
            conn,
            "INSERT INTO note_chunks (note_id, chunk_no, text, embedding, embed_model) "
            "VALUES (?, ?, ?, ?, ?)",
            (int(note_id), int(chunk_no), text, blob, model),
        )
    return len(chunks)


def notes_missing_embeddings(conn: sqlite3.Connection,
                             embed_model: str | None) -> list[sqlite3.Row]:
    """Notes that need (re)embedding: no vector, another model's vector, or no chunks.

    A note embedded whole by an older pha has `notes.embedding` but no
    `note_chunks` rows; it is reported here so the next indexing pass chunks it
    (that is the upgrade path — the vector it has covers only the note's head).
    """
    if not notes_table_exists(conn):
        return []
    if not note_chunks_table_exists(conn):
        # No chunk table yet (a pha older than chunked notes, or a read-only
        # connection that has not run the DDL): the stored vector is a
        # whole-note one and covers only the note's head, so EVERY note with
        # text needs (re)chunking. Returning only notes with a NULL vector here
        # made the upgrade silently invisible: `pha search` saw nothing to do
        # and answered without the notes.
        return conn.execute(
            "SELECT id, name, text FROM notes WHERE TRIM(text) != '' ORDER BY id"
        ).fetchall()
    return conn.execute(
        "SELECT n.id, n.name, n.text FROM notes n "
        "WHERE TRIM(n.text) != '' AND ("
        "  n.embedding IS NULL OR IFNULL(n.embed_model, '') != ?"
        "  OR NOT EXISTS (SELECT 1 FROM note_chunks nc WHERE nc.note_id = n.id)"
        ") ORDER BY n.id",
        (embed_model or "",),
    ).fetchall()


def all_note_chunk_embeddings(conn: sqlite3.Connection,
                              embed_model: str | None = None) -> list[sqlite3.Row]:
    """Every embedded note chunk: rows of (note_id, embedding).

    Semantic note search scores chunks and keeps a note's BEST chunk, because a
    note is a unit of meaning but its representation is now several vectors.
    """
    if not (notes_table_exists(conn) and note_chunks_table_exists(conn)):
        return []
    if embed_model:
        return conn.execute(
            "SELECT note_id, embedding FROM note_chunks WHERE embedding IS NOT NULL "
            "AND embed_model = ?", (embed_model,),
        ).fetchall()
    return conn.execute(
        "SELECT note_id, embedding FROM note_chunks WHERE embedding IS NOT NULL"
    ).fetchall()


def all_note_embeddings(conn: sqlite3.Connection,
                        embed_model: str | None = None) -> list[sqlite3.Row]:
    """LEGACY: the whole-note vector in `notes.embedding` (see note_chunks)."""
    if not notes_table_exists(conn):
        return []
    if embed_model:
        return conn.execute(
            "SELECT id, embedding FROM notes WHERE embedding IS NOT NULL "
            "AND embed_model = ?", (embed_model,),
        ).fetchall()
    return conn.execute(
        "SELECT id, embedding FROM notes WHERE embedding IS NOT NULL"
    ).fetchall()


def notes_keyword_search(conn: sqlite3.Connection, query: str,
                         limit: int = 10) -> list[sqlite3.Row]:
    """FTS5 over notes. [] when the notes index was never built."""
    if not (notes_table_exists(conn) and notes_fts_exists(conn)):
        return []
    return conn.execute(
        """SELECT n.id AS note_id, n.name, n.title, n.path, n.text, n.mtime,
                  -bm25(notes_fts) AS bm,
                  snippet(notes_fts, 0, '…', '…', '…', 28) AS snippet
           FROM notes_fts
           JOIN notes n ON n.id = notes_fts.rowid
           WHERE notes_fts MATCH ?
           ORDER BY bm25(notes_fts)
           LIMIT ?""",
        (build_fts_query(query), limit),
    ).fetchall()


def notes_stats(conn: sqlite3.Connection) -> dict:
    """Index-side totals: notes stored, notes with at least one chunk vector,
    and how many chunk vectors exist in total.

    `embedded` counts NOTES (the unit a search returns), so an archive whose
    notes were embedded whole by an older pha reports 0 here until they are
    re-chunked: their single vector covers only the head of the note and must
    not be presented as fully indexed.
    """
    if not notes_table_exists(conn):
        return {"indexed": 0, "embedded": 0, "chunks": 0}
    if not note_chunks_table_exists(conn):
        # Same reasoning as `notes_missing_embeddings`: without chunk rows there
        # is no chunk vector, and a whole-note vector must not be reported as
        # fully indexed. 0 here is what surfaces the re-chunking hint in
        # `pha status` on an archive upgraded from a pre-chunking pha.
        row = conn.execute("SELECT COUNT(*) n FROM notes").fetchone()
        return {"indexed": int(row["n"] or 0), "embedded": 0, "chunks": 0}
    row = conn.execute(
        "SELECT (SELECT COUNT(*) FROM notes) n, "
        "       (SELECT COUNT(DISTINCT note_id) FROM note_chunks "
        "        WHERE embedding IS NOT NULL) e, "
        "       (SELECT COUNT(*) FROM note_chunks WHERE embedding IS NOT NULL) c"
    ).fetchone()
    return {"indexed": int(row["n"] or 0), "embedded": int(row["e"] or 0),
            "chunks": int(row["c"] or 0)}


# --------------------------------------------------------------------------- bibliography

def set_bibliography(
    conn: sqlite3.Connection,
    doc_id: int,
    *,
    sidecar_path: str | None,
    sidecar_sha: str | None,
    source_format: str | None,
    citation: str | None,
    parsed_json: str | None,
    record_origin: str | None,
) -> None:
    """Store (or replace) a document's bibliographic reference snapshot.

    The snapshot exists so `pha serve`, the MCP tools and the public mirror can
    read a reference with one SQL query instead of touching the filesystem per
    request. It is derived data: the sidecar on disk is the source of truth, and
    `sidecar_sha` is what decides whether the snapshot is stale.
    """
    _write(
        conn,
        "INSERT INTO document_bibliography "
        "(document_id, sidecar_path, sidecar_sha, source_format, citation, "
        " parsed_json, record_origin, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(document_id) DO UPDATE SET "
        "sidecar_path=excluded.sidecar_path, sidecar_sha=excluded.sidecar_sha, "
        "source_format=excluded.source_format, citation=excluded.citation, "
        "parsed_json=excluded.parsed_json, record_origin=excluded.record_origin, "
        "updated_at=excluded.updated_at",
        (doc_id, sidecar_path, sidecar_sha, source_format, citation,
         parsed_json, record_origin, _now()),
    )


def clear_bibliography(conn: sqlite3.Connection, doc_id: int) -> None:
    """Drop a document's reference (its sidecar was removed)."""
    _write(conn, "DELETE FROM document_bibliography WHERE document_id = ?", (doc_id,))


def set_bibliography_sidecar_path(conn: sqlite3.Connection, doc_id: int, sidecar_path: str) -> None:
    """Repoint a stored reference at its (moved) sidecar file.

    Only the path changes: `sidecar_sha` still identifies the content, so a
    later scan does not re-parse the file merely because it moved.
    """
    _write(
        conn,
        "UPDATE document_bibliography SET sidecar_path = ? WHERE document_id = ?",
        (sidecar_path, doc_id),
    )


def get_bibliography(conn: sqlite3.Connection, doc_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM document_bibliography WHERE document_id = ?", (doc_id,)
    ).fetchone()


def bibliography_for_documents(conn: sqlite3.Connection) -> dict[int, sqlite3.Row]:
    """Every stored reference, keyed by document id (for index-style reads)."""
    return {
        r["document_id"]: r
        for r in conn.execute("SELECT * FROM document_bibliography").fetchall()
    }
