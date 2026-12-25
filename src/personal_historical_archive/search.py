from __future__ import annotations

import sqlite3

import numpy as np

from . import db
from . import locks
from . import notes as notes_memory
from . import vectorcache
from .config import Config
from .embed import cosine, prefixed, unpack
from .model_client import ModelClient, ModelError


# `pages` are the transcriptions (raw + edited), `records` the encoder output,
# `notes` the researcher's own conclusions about them — the archive's memory.
# `all` means all three: a query about Timor must be able to surface both the
# page that names it and the note that already identified it.
SEARCH_SOURCES = ("pages", "records", "notes", "all")

# How much a *semantic-only* note hit counts against a keyword-matched one.
NOTE_ARM_WEIGHT = 0.5


def _embed_query(client: ModelClient, model: str, query: str) -> np.ndarray | None:
    try:
        vecs = client.embed(model, [prefixed(model, query, "query")])
    except ModelError:
        return None
    if not vecs:
        return None
    return np.asarray(vecs[0], dtype=np.float32)


def _top_k(scores: np.ndarray, k: int) -> np.ndarray:
    """Positions of the k best scores, best first (argpartition, not a sort)."""
    k = max(1, min(int(k), len(scores)))
    if k >= len(scores):
        return np.argsort(-scores)
    part = np.argpartition(-scores, k - 1)[:k]
    return part[np.argsort(-scores[part])]


def _decorate(conn: sqlite3.Connection, chunk_id: int, row, source: str, score) -> dict | None:
    if row is None:
        row = conn.execute(
            "SELECT c.*, p.page_no FROM chunks c JOIN pages p ON p.id = c.page_id WHERE c.id = ?",
            (chunk_id,),
        ).fetchone()
        if row is None:
            return None
    doc = db.get_document(conn, row["document_id"])
    keys = row.keys()
    snippet = row["snippet"] if "snippet" in keys and row["snippet"] else (row["text"] or "")[:220]
    score = score if score is not None else (row["bm"] if "bm" in keys else None)
    return {
        "kind": "page",
        "chunk_id": chunk_id,
        "document_id": row["document_id"],
        "filename": doc["filename"] if doc else None,
        "collection": (doc["dir_path"] if doc and doc["dir_path"] else "(root)"),
        "path": doc["path"] if doc else None,
        "page_no": row["page_no"],
        "variant": row["variant"] if "variant" in keys else "raw",
        "text": row["text"],
        "snippet": snippet,
        "score": score,
        "source": source,
    }


def _record_page_no(value) -> int | str | None:
    if value is None or value == "":
        return None
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return str(value)


def _record_text(rec: dict, fallback: str = "") -> str:
    text = rec.get("text")
    if isinstance(text, str) and text.strip():
        return text
    return fallback or db.record_search_text(rec)


def _decorate_record(conn: sqlite3.Connection, row, source: str, score) -> dict | None:
    try:
        rec = db._as_record_dict(row["data"])
    except Exception:
        rec = {}
    doc = db.get_document(conn, row["document_id"])
    try:
        snippet = row["snippet"]
    except (IndexError, KeyError):
        snippet = None
    text = _record_text(rec)
    if not snippet:
        snippet = text[:220]
    score = score if score is not None else (row["bm"] if "bm" in row.keys() else None)
    return {
        "kind": "record",
        "record_id": row["record_id"],
        "document_id": row["document_id"],
        "filename": doc["filename"] if doc else None,
        "collection": (doc["dir_path"] if doc and doc["dir_path"] else "(root)"),
        "path": doc["path"] if doc else None,
        "page_no": _record_page_no(row["source"]),
        "encoder": row["encoder"],
        "record_kind": row["record_kind"],
        "text": text,
        "snippet": snippet,
        "score": score,
        "source": source,
        "data": rec,
    }


def _decorate_note(row, source: str, score) -> dict | None:
    """A note hit: the researcher's own conclusion, never mistaken for evidence.

    `text` is the note's whole body (one row per note — the point of a note is
    its context), capped at `notes.NOTE_TEXT_CHARS` for the payload; `path` is
    the file to read when the cap bites.
    """
    if row is None:
        return None
    keys = row.keys()
    text = row["text"] or ""
    cap = notes_memory.NOTE_TEXT_CHARS
    has_snippet = "snippet" in keys and bool(row["snippet"])
    snippet = (row["snippet"] if has_snippet
               else notes_memory.body_start(text))
    return {
        "kind": "note",
        "note_id": row["note_id"] if "note_id" in keys else row["id"],
        "note": row["name"],
        "title": row["title"] if "title" in keys else None,
        "path": row["path"] if "path" in keys else None,
        "text": text[:cap],
        "text_truncated": len(text) > cap,
        "snippet": snippet,
        "score": score if score is not None else (row["bm"] if "bm" in keys else None),
        "source": source,
    }


def keyword_search(conn: sqlite3.Connection, query: str, limit: int, collection: str | None = None) -> list[dict]:
    rows = db.keyword_search(conn, query, limit, collection=collection)
    out = []
    for r in rows:
        d = _decorate(conn, r["chunk_id"], r, "keyword", None)
        if d:
            out.append(d)
    return out


def semantic_search(
    conn: sqlite3.Connection,
    client: ModelClient,
    model: str,
    query: str,
    limit: int,
    collection: str | None = None,
    cache=None,
) -> list[dict]:
    q = _embed_query(client, model, query)
    if q is None:
        return []
    if cache is not None:
        # One BLAS matmul over the memory-mapped matrix. Stored rows are unit
        # vectors, so the dot product is the cosine: same ranking as the loop
        # below, at 0.47 s instead of 129 s for the archive.
        scores = cache.scores(q)
        ids = np.asarray(cache.ids)
        if collection:
            allowed = db.chunk_ids_in_collection(conn, collection)
            if not allowed:
                return []
            mask = np.isin(ids, np.fromiter(allowed, dtype=np.int64,
                                            count=len(allowed)))
            scores = np.where(mask, scores, -np.inf)
        out = []
        for pos in _top_k(scores, max(limit * 4, 40)):
            score = float(scores[pos])
            if not np.isfinite(score):
                continue
            hit = _decorate(conn, int(ids[pos]), None, "semantic", round(score, 5))
            if hit:
                out.append(hit)
            if len(out) >= limit:
                break
        return out
    # Score ONLY vectors this model produced. Cosine across two embedding
    # models is not meaningful; with a different quantization of the same base
    # model it does not error but quietly ranks the other model's chunks out,
    # so a mixed index made semantic search cover only part of the archive.
    embs = db.all_embeddings(conn, collection=collection, embed_model=model)
    if not embs:
        return []
    scored = [(cosine(q, unpack(b)), cid) for cid, b in embs]
    scored.sort(key=lambda t: t[0], reverse=True)
    out = []
    for score, chunk_id in scored[:limit]:
        d = _decorate(conn, chunk_id, None, "semantic", round(score, 5))
        if d:
            out.append(d)
    return out


def _join_notes(*notes: str | None) -> str | None:
    """Join the non-empty degradation notes a search arm produced."""
    parts = [n for n in notes if n]
    return " | ".join(parts) if parts else None


def _stale_embedding_note(conn: sqlite3.Connection, model: str | None) -> str | None:
    """Say so when the page index still holds vectors from another model.

    Those chunks are not scored (see `semantic_search`), so without this note a
    half-re-embedded archive looks like it simply has fewer results. `pha
    status` reports the same split; `pha reindex --source pages` repairs it.
    """
    stats = db.stale_embedding_stats(conn, model)
    if not stats["chunks"]:
        return None
    names = ", ".join(str(m or "(unknown)") for m, _n in stats["models"][:3])
    return (f"{stats['chunks']} page chunk(s) in {stats['documents']} document(s) "
            f"hold vectors from another embedding model ({names}) and are not "
            f"searched — run `pha reindex --source pages` to re-embed them")


def record_keyword_search(
    conn: sqlite3.Connection,
    query: str,
    limit: int,
    collection: str | None = None,
    encoder: str | None = None,
    record_kind: str | None = None,
    fields: dict | None = None,
    ignore_case: bool = False,
) -> list[dict]:
    if query.strip():
        rows = db.record_keyword_search(
            conn, query, limit, collection=collection,
            encoder=encoder, record_kind=record_kind, fields=fields,
            ignore_case=ignore_case,
        )
    else:
        rows = db.record_field_search(
            conn, limit, collection=collection,
            encoder=encoder, record_kind=record_kind, fields=fields,
            ignore_case=ignore_case,
        )
    out = []
    for r in rows:
        d = _decorate_record(conn, r, "keyword", None)
        if d:
            out.append(d)
    return out


def _result_key(r: dict) -> tuple:
    """Identity for fusion: a page, a record and a note may share a number."""
    kind = r.get("kind")
    if kind == "record":
        return ("record", r.get("record_id"))
    if kind == "note":
        return ("note", r.get("note_id"))
    return ("page", r.get("chunk_id"))


def _rrf_merge_many(result_lists: list[list[dict]], limit: int, k: int = 60,
                    weights: list[float] | None = None) -> list[dict]:
    """RRF over page, record and/or note lists, keyed by (kind, id).

    `weights` (one per list, default 1.0) is how a weaker arm is expressed
    honestly instead of being silently trusted: a note found by the query's
    words is a stronger signal than one that merely sits near it in the
    vector space, so the semantic note arm carries a reduced weight.
    """
    scores: dict[tuple, float] = {}
    seen: dict[tuple, dict] = {}
    for i, lst in enumerate(result_lists):
        weight = 1.0 if not weights else (weights[i] if i < len(weights) else 1.0)
        for rank, r in enumerate(lst):
            key = _result_key(r)
            scores[key] = scores.get(key, 0.0) + weight / (k + rank + 1)
            seen.setdefault(key, r)
    order = sorted(scores.items(), key=lambda t: t[1], reverse=True)
    out = []
    for key, s in order[:limit]:
        r = dict(seen[key])
        r["score"] = round(s, 5)
        out.append(r)
    return out


def _rrf_merge(kw: list[dict], sem: list[dict], limit: int, k: int = 60) -> list[dict]:
    """Backward-compatible page-only RRF with the original source labels."""
    merged = _rrf_merge_many([kw, sem], limit, k=k)
    label = "hybrid" if (kw and sem) else ("semantic" if sem else "keyword")
    for r in merged:
        r["source"] = label
    return merged


def _embed_lock_note(cfg: Config, allow_embed: bool) -> str | None:
    """The honest note when a running model job owns the embed server."""
    embed_server = locks.embed_key(cfg)
    if allow_embed or not locks.job_running(cfg, embed_server):
        return None
    who = locks.holder_label(embed_server)
    subject = f"A model job ({who})" if who else "A model job"
    return (f"{subject} is using the embedding server; semantic search "
            "skipped so it keeps its model loaded. Keyword results only - "
            "re-run when it finishes, pass --force, or point "
            "embeddings.base_url at a separate server.")


def semantic_record_search(
    conn: sqlite3.Connection,
    client: ModelClient,
    model: str,
    query: str,
    limit: int,
    collection: str | None = None,
    encoder: str | None = None,
    record_kind: str | None = None,
    fields: dict | None = None,
    ignore_case: bool = False,
    cache=None,
) -> list[dict]:
    filters = bool(collection or encoder or record_kind or fields)
    if cache is not None and not filters:
        q = _embed_query(client, model, query)
        if q is None:
            return []
        scores = cache.scores(q)
        order = _top_k(scores, max(limit * 4, 40))
        rows = db.record_rows_by_ids(conn, [int(cache.ids[pos]) for pos in order])
        out = []
        for pos in order:
            row = rows.get(int(cache.ids[pos]))
            if row is None:
                continue
            hit = _decorate_record(conn, row, "semantic",
                                   round(float(scores[pos]), 5))
            if hit:
                out.append(hit)
            if len(out) >= limit:
                break
        return out
    rows = db.all_record_embeddings(
        conn, collection=collection, encoder=encoder,
        record_kind=record_kind, embed_model=model, fields=fields,
        ignore_case=ignore_case,
    )
    if not rows:
        return []
    q = _embed_query(client, model, query)
    if q is None:
        return []
    scored = [(cosine(q, unpack(row["embedding"])), row) for row in rows]
    scored.sort(key=lambda pair: pair[0], reverse=True)
    out = []
    for score, row in scored[:limit]:
        d = _decorate_record(conn, row, "semantic", round(score, 5))
        if d:
            out.append(d)
    return out


def _record_semantic_arm(
    conn: sqlite3.Connection,
    client: ModelClient,
    cfg: Config,
    query: str,
    limit: int,
    collection: str | None,
    encoder: str | None,
    record_kind: str | None,
    allow_embed: bool,
    fields: dict | None = None,
    ignore_case: bool = False,
) -> tuple[list[dict], str | None]:
    note = _embed_lock_note(cfg, allow_embed)
    if note is not None:
        return [], note
    hits = semantic_record_search(
        conn, client, cfg.embed_model, query, limit,
        collection=collection, encoder=encoder, record_kind=record_kind,
        fields=fields, ignore_case=ignore_case,
        cache=vectorcache.get(conn, "records", cfg.embed_model),
    )
    stale = db.stale_record_embedding_stats(conn, cfg.embed_model)
    stale_note = None
    if stale["records"]:
        names = ", ".join(str(m or "(unknown)") for m in stale["models"][:3])
        stale_note = (f"{stale['records']} record vector(s) in "
                      f"{stale['documents']} document(s) use another embedding "
                      f"model ({names}) and are not searched — run "
                      f"`pha reindex --source records` to re-embed them")
    if not hits:
        return [], _join_notes(
            "Record semantic search unavailable: embedding model unreachable, "
            "no record embeddings, or run pha reindex --source records.",
            stale_note,
        )
    return hits, stale_note


def _record_hybrid(
    conn: sqlite3.Connection,
    client: ModelClient,
    cfg: Config,
    query: str,
    limit: int,
    collection: str | None,
    encoder: str | None,
    record_kind: str | None,
    allow_embed: bool,
    fields: dict | None = None,
    ignore_case: bool = False,
) -> tuple[list[dict], str | None]:
    kw = record_keyword_search(
        conn, query, limit, collection=collection,
        encoder=encoder, record_kind=record_kind, fields=fields,
        ignore_case=ignore_case,
    )
    sem, note = _record_semantic_arm(
        conn, client, cfg, query, limit, collection, encoder,
        record_kind, allow_embed, fields=fields, ignore_case=ignore_case,
    )
    if not kw and not sem:
        return [], note or _record_index_note(conn, "records", 0)
    if not sem:
        for r in kw:
            r["source"] = "keyword"
        return kw, note
    if not kw:
        return sem, note
    merged = _rrf_merge_many([kw, sem], limit)
    for r in merged:
        r["source"] = "hybrid"
    return merged, note


# --------------------------------------------------------------------------- notes (memory)

def note_keyword_search(conn: sqlite3.Connection, query: str, limit: int) -> list[dict]:
    out = []
    for row in db.notes_keyword_search(conn, query, limit):
        hit = _decorate_note(row, "keyword", None)
        if hit:
            out.append(hit)
    return out


def note_semantic_search(conn: sqlite3.Connection, client: ModelClient, model: str,
                         query: str, limit: int, cache=None) -> list[dict]:
    # A note is embedded CHUNK by chunk (a long note does not fit the model's
    # context), so the note's score is its best-matching chunk. Taking the max
    # rather than summing keeps a very long note from outranking a short, more
    # focused one just by having more chunks.
    if cache is not None:
        q = _embed_query(client, model, query)
        if q is None:
            return []
        # A note counts by its BEST chunk, so the per-note max is the score.
        note_ids = np.asarray(cache.ids)
        uniq, inverse = np.unique(note_ids, return_inverse=True)
        best = np.full(len(uniq), -np.inf, dtype=np.float32)
        np.maximum.at(best, inverse, cache.scores(q))
        out = []
        for pos in _top_k(best, limit):
            hit = _decorate_note(db.get_note(conn, note_id=int(uniq[pos])),
                                 "semantic", round(float(best[pos]), 5))
            if hit:
                out.append(hit)
        return out
    rows = db.all_note_chunk_embeddings(conn, embed_model=model)
    if not rows or client is None:
        return []
    q = _embed_query(client, model, query)
    if q is None:
        return []
    best: dict[int, float] = {}
    for row in rows:
        note_id = int(row["note_id"])
        score = cosine(q, unpack(row["embedding"]))
        if score > best.get(note_id, float("-inf")):
            best[note_id] = score
    scored = sorted(best.items(), key=lambda pair: pair[1], reverse=True)
    out = []
    for note_id, score in scored[:limit]:
        hit = _decorate_note(db.get_note(conn, note_id=note_id), "semantic",
                             round(score, 5))
        if hit:
            out.append(hit)
    return out


def _note_index_note(conn: sqlite3.Connection, hits: int) -> str | None:
    if not db.notes_fts_exists(conn):
        return ("note index not built yet; run `pha notes index` "
                "(the next `pha search` also builds it)")
    if not hits:
        return "no note hits"
    return None


def _note_arms(conn: sqlite3.Connection, client: ModelClient, cfg: Config,
               query: str, mode: str, limit: int,
               allow_embed: bool,
               collection: str | None = None) -> tuple[list[dict], list[dict], str | None]:
    """The notes' two arms: (keyword hits, semantic hits, degradation note).

    Kept apart — rather than pre-fused — so the caller can weight them: a note
    whose text contains the query's terms is evidence the question was already
    addressed; a long note that merely lands near the query vector is a hint.
    Measured on the jesuit archive with the shipped nomic q4 embedder, an
    unrelated 40 kB note and the note that literally names Timor score 0.667
    vs 0.661, so the semantic arm is worth keeping for recall but must not
    outrank a lexical match (see `NOTE_ARM_WEIGHT`).
    """
    if collection:
        # A note lives in `notes/`, not in a collection: silently mixing the
        # archive's whole memory arm into a collection-scoped search made
        # "--collection collections/reference-works" return notes from every
        # corner of the archive, ahead of the works the caller asked for.
        return [], [], ("notes are not part of a collection and are excluded by "
                        "--collection; use --source notes to search them")
    kw: list[dict] = []
    if mode != "semantic":
        kw = note_keyword_search(conn, query, limit)
    note: str | None = None
    sem: list[dict] = []
    if mode != "keyword":
        note = _embed_lock_note(cfg, allow_embed)
        if note is None:
            sem = note_semantic_search(
                conn, client, cfg.embed_model, query, limit,
                cache=vectorcache.get(conn, "notes", cfg.embed_model))
    return kw, sem, note


def _note_search(
    conn: sqlite3.Connection,
    client: ModelClient,
    cfg: Config,
    query: str,
    mode: str,
    limit: int,
    allow_embed: bool,
    collection: str | None = None,
) -> dict:
    """Notes only — the archive's memory arm of the search."""
    kw, sem, note = _note_arms(conn, client, cfg, query, mode, limit,
                               allow_embed, collection)
    if mode == "keyword":
        return {"mode": mode, "query": query, "results": kw,
                "note": note or _note_index_note(conn, len(kw))}
    if mode == "semantic":
        if note is None and not sem:
            note = ("Note semantic search unavailable: embedding model unreachable "
                    "or notes not embedded yet (run `pha notes index`).")
        return {"mode": mode, "query": query, "results": sem, "note": note}
    if not sem:
        return {"mode": mode, "query": query, "results": kw,
                "note": note or _note_index_note(conn, len(kw))}
    if not kw:
        return {"mode": mode, "query": query, "results": sem, "note": note}
    merged = _rrf_merge_many([kw, sem], limit, weights=[1.0, NOTE_ARM_WEIGHT])
    for r in merged:
        r["source"] = "hybrid"
    return {"mode": mode, "query": query, "results": merged, "note": note}


def _page_search(
    conn: sqlite3.Connection,
    client: ModelClient,
    cfg: Config,
    query: str,
    mode: str,
    limit: int,
    collection: str | None,
    allow_embed: bool,
) -> dict:
    """The original page-only search path, unchanged in its result shape."""
    if mode == "keyword":
        return {
            "mode": mode, "query": query,
            "results": keyword_search(conn, query, limit, collection),
            "note": None,
        }

    note: str | None = None
    stale: str | None = None
    sem: list[dict] = []
    embed_server = locks.embed_key(cfg)
    if not allow_embed and locks.job_running(cfg, embed_server):
        who = locks.holder_label(embed_server)
        subject = f"A model job ({who})" if who else "A model job"
        note = (f"{subject} is using the embedding server; semantic search "
                "skipped so it keeps its model loaded. Keyword results only - "
                "re-run when it finishes, pass --force, or point "
                "embeddings.base_url at a separate server.")
    else:
        sem = semantic_search(
            conn, client, cfg.embed_model, query, limit, collection,
            cache=vectorcache.get(conn, "pages", cfg.embed_model))
        # Only meaningful when the embed ran: a skipped arm is already explained.
        stale = _stale_embedding_note(conn, cfg.embed_model)

    if mode == "semantic":
        if note is None and not sem:
            note = "Semantic search unavailable: embedding model unreachable or no embedded chunks."
        note = _join_notes(note, stale)
        return {"mode": mode, "query": query, "results": sem, "note": note}

    kw = keyword_search(conn, query, limit, collection)
    if note is None and not sem:
        note = "Embedding model unreachable or no embedded chunks; showing keyword results only."
    note = _join_notes(note, stale)
    merged = _rrf_merge(kw, sem, limit)
    return {"mode": mode, "query": query, "results": merged, "note": note}


def _record_index_note(conn: sqlite3.Connection, source: str, hits: int) -> str | None:
    if not db.records_fts_exists(conn):
        return ("record index not built yet; run pha encode or "
                "pha reindex --source all")
    if hits:
        return None
    if source == "records":
        return "no record hits"
    return None


def search(
    conn: sqlite3.Connection,
    client: ModelClient,
    cfg: Config,
    query: str,
    mode: str | None = None,
    limit: int | None = None,
    collection: str | None = None,
    allow_embed: bool = False,
    source: str = "all",
    encoder: str | None = None,
    record_kind: str | None = None,
    fields: dict | None = None,
    ignore_case: bool = False,
) -> dict:
    mode = (mode or cfg.default_mode).lower()
    limit = limit or cfg.top_k
    source = (source or "all").lower()
    query_text = (query or "").strip()
    if mode not in ("hybrid", "keyword", "semantic"):
        raise ValueError(f"Unknown search mode {mode}; use hybrid, keyword or semantic")
    if source not in SEARCH_SOURCES:
        raise ValueError(f"Unknown search source {source}; use pages, records, notes or all")
    if fields and source not in ("records", "all"):
        raise ValueError("--field only applies to record search (--source records or all)")
    if not query_text:
        if source in ("pages", "notes") or not fields:
            raise ValueError("a query is required unless --field is given with record search")
        recs = record_keyword_search(
            conn, "", limit, collection=collection,
            encoder=encoder, record_kind=record_kind, fields=fields,
            ignore_case=ignore_case,
        )
        return {"mode": mode, "query": query, "results": recs,
                "note": "no text query; records filtered by the given field(s)"}

    if source == "records":
        if mode == "keyword":
            recs = record_keyword_search(
                conn, query, limit, collection=collection,
                encoder=encoder, record_kind=record_kind, fields=fields,
                ignore_case=ignore_case,
            )
            return {"mode": mode, "query": query, "results": recs,
                    "note": _record_index_note(conn, source, len(recs))}
        if mode == "semantic":
            recs, note = _record_semantic_arm(
                conn, client, cfg, query, limit, collection,
                encoder, record_kind, allow_embed, fields=fields,
                ignore_case=ignore_case,
            )
            return {"mode": mode, "query": query, "results": recs, "note": note}
        recs, note = _record_hybrid(
            conn, client, cfg, query, limit, collection,
            encoder, record_kind, allow_embed, fields=fields,
            ignore_case=ignore_case,
        )
        return {"mode": mode, "query": query, "results": recs, "note": note}

    if source == "notes":
        return _note_search(conn, client, cfg, query, mode, limit, allow_embed, collection)

    page_res = _page_search(
        conn, client, cfg, query, mode, limit, collection, allow_embed,
    )

    if source == "pages":
        return page_res

    recs: list[dict] = []
    record_note: str | None = None
    if mode == "keyword":
        recs = record_keyword_search(
            conn, query, limit, collection=collection,
            encoder=encoder, record_kind=record_kind, fields=fields,
            ignore_case=ignore_case,
        )
        if db.records_fts_exists(conn):
            record_note = _record_index_note(conn, source, len(recs))
    elif mode == "semantic":
        recs, record_note = _record_semantic_arm(
            conn, client, cfg, query, limit, collection,
            encoder, record_kind, allow_embed, fields=fields,
            ignore_case=ignore_case,
        )
    else:
        recs, record_note = _record_hybrid(
            conn, client, cfg, query, limit, collection,
            encoder, record_kind, allow_embed, fields=fields,
            ignore_case=ignore_case,
        )

    # `all` also means the notes: what the researcher already concluded about
    # these sources is part of what the archive "has" on a question. Note hits
    # stay marked `kind: "note"` through the merge, so a caller can keep a
    # conclusion distinct from the page it rests on.
    note_kw: list[dict] = []
    note_sem: list[dict] = []
    if source == "all":
        note_kw, note_sem, _note_note = _note_arms(
            conn, client, cfg, query, mode, limit, allow_embed, collection)

    page_results = page_res.get("results") or []
    # `record_note` used to be assigned in this path and then dropped: a
    # degraded record arm (index missing, model unreachable) was reported only
    # when `--source records` was asked for, never in the default search.
    note_parts = [n for n in (page_res.get("note"), record_note, _note_note) if n]
    result_note = " | ".join(note_parts) if note_parts else None

    # Evidence first, memory after. The notes used to enter the same fusion as
    # the pages, and on a common term they took the top slots: `estrangeiros`
    # in the jesuit archive returned six notes before the first page, which is
    # the opposite of what the skill tells the agent (a note is a conclusion to
    # check, a page is the evidence). They are now merged on their own, capped
    # at a quarter of the result set, and appended after the pages/records.
    primary = [lst for lst in (page_results, recs) if lst]
    note_arms = [(lst, w) for lst, w in ((note_kw, 1.0), (note_sem, NOTE_ARM_WEIGHT)) if lst]
    if not primary and not note_arms:
        return {"mode": mode, "query": query, "results": [], "note": result_note}

    notes_cap = max(1, limit // 4) if limit >= 4 else 0
    note_hits: list[dict] = []
    reserved: list[dict] = []
    if note_arms and notes_cap:
        if len(note_arms) > 1:
            note_hits = _rrf_merge_many([l for l, _ in note_arms], notes_cap,
                                        weights=[w for _, w in note_arms])
        else:
            note_hits = list(note_arms[0][0][:notes_cap])

        # A seat for the notes is worked out BEFORE the evidence is cut, and
        # taken out of the page/record budget — not left over after it. The
        # old order merged pages up to the full `limit` and then looked for
        # `room`, which was zero: in hybrid mode the semantic page arm returns
        # `limit` chunks for any query (no score floor), so a default search
        # never returned a note at all.
        #
        # Whose seat is it? Only a note the query's own words match. A note
        # that merely lands near the query vector is a hint: it may fill a
        # seat the evidence leaves, never take one from a page. `--mode
        # semantic` is the exception — meaning is what was asked for there.
        if mode == "semantic":
            reserved = list(note_hits[:notes_cap])
        else:
            kw_ids = {h.get("note_id") for h in note_kw}
            reserved = [h for h in note_hits if h.get("note_id") in kw_ids][:notes_cap]

    merged: list[dict] = []
    primary_limit = max(0, limit - len(reserved))
    if primary and primary_limit:
        merged = (_rrf_merge_many(primary, primary_limit) if len(primary) > 1
                  else list(primary[0][:primary_limit]))
    merged = merged + reserved

    # A short evidence list leaves room: the other note hits (in fused order)
    # fill it, up to the notes' cap.
    room = limit - len(merged)
    if room > 0 and note_hits:
        shown = {h.get("note_id") for h in merged if h.get("kind") == "note"}
        rest = [h for h in note_hits if h.get("note_id") not in shown]
        merged = merged + rest[:room]

    # Never drop a note hit in silence: "no notes" and "notes were cut" must
    # look different to the caller, because the skill tells an agent that a
    # default search includes the notes.
    candidate_ids = ({h.get("note_id") for h in note_kw}
                     | {h.get("note_id") for h in note_sem})
    shown_ids = {h.get("note_id") for h in merged if h.get("kind") == "note"}
    omitted = len(candidate_ids - shown_ids)
    if omitted:
        if notes_cap:
            more = (f"{omitted} more note hit(s) not shown: notes take at most "
                    f"{notes_cap} of the {limit} places and the evidence comes "
                    f"first; use `pha search --source notes` to see them")
        else:
            more = (f"{omitted} note hit(s) not shown: a limit below 4 leaves "
                    f"no room for notes; use `pha search --source notes` or a "
                    f"higher --limit")
        result_note = f"{result_note} | {more}" if result_note else more

    return {"mode": mode, "query": query, "results": merged[:limit],
            "note": result_note}
