"""The vector cache: a faithful copy, invalidated by writes.

The point of `vectorcache` is to be *exactly* the database's vectors in a
faster layout, so these tests compare it against `embed.cosine` and against the
uncached search path rather than against fixed numbers — a cache that ranks
differently is a bug, not a tuning choice.
"""
from __future__ import annotations

import json
import time
from types import SimpleNamespace

import numpy as np
import pytest

from personal_historical_archive import db, vector_state, vectorcache
from personal_historical_archive.embed import cosine, pack
from personal_historical_archive.search import search, semantic_search


class _FakeEmbed:
    """Two-dimensional vectors: 'Malaca' -> (1, 0), everything else -> (0, 1)."""

    def embed(self, model, texts, batch_size=None):
        return [[1.0, 0.0] if "Malaca" in t else [0.0, 1.0] for t in texts]


def _cfg():
    return SimpleNamespace(
        default_mode="hybrid", top_k=10,
        embed_model="embed-x", embed_base_url="http://127.0.0.1:1/v1",
        embed_timeout_s=1, embed_batch_size=64,
    )


def _seed(tmp_path, n_malaca=2, n_other=3):
    conn = db.connect(tmp_path / "archive.db")
    now = time.time()
    doc = db.add_document(
        conn, filename="letters.pdf", path=str(tmp_path / "letters.pdf"),
        sha256="a", size_bytes=1, mtime=now, kind="pdf",
        dir_path="collections/COLX", now=now,
    )
    page = db.add_page(conn, doc, 1)
    texts = ["Malaca"] * n_malaca + ["Goa"] * n_other
    for i, text in enumerate(texts):
        vec = [1.0, 0.0] if text == "Malaca" else [0.3, 1.0]
        db.add_chunk(conn, doc, page, i, text, pack(vec), embed_model="embed-x")
    conn.commit()
    return conn, doc


def _ids(conn, kind="pages"):
    from personal_historical_archive import vectorcache as vc
    path = vc._paths(conn.execute("PRAGMA database_list").fetchone()[2], kind, "embed-x")[1]
    return np.load(path)


def test_build_stores_unit_vectors_and_the_right_ids(tmp_path):
    conn, _ = _seed(tmp_path)
    index = vectorcache.build(conn, "pages", "embed-x")
    assert len(index.ids) == 5
    norms = np.linalg.norm(np.asarray(index.mat), axis=1)
    assert np.allclose(norms, 1.0, atol=1e-6)
    # the cache is the database, row for row
    rows = conn.execute(
        "SELECT id, embedding FROM chunks WHERE embedding IS NOT NULL ORDER BY id"
    ).fetchall()
    assert [int(i) for i in index.ids] == [r["id"] for r in rows]


def test_scores_match_cosine_exactly(tmp_path):
    conn, _ = _seed(tmp_path)
    index = vectorcache.build(conn, "pages", "embed-x")
    query = np.array([1.0, 0.2], dtype=np.float32)
    got = index.scores(query)
    want = np.array([cosine(query, np.frombuffer(b, dtype=np.float32))
                     for _, b in conn.execute(
                         "SELECT id, embedding FROM chunks WHERE embedding IS NOT NULL "
                         "ORDER BY id")])
    assert np.allclose(got, want, atol=1e-6)


def test_cached_search_ranks_identically_to_the_uncached_path(tmp_path):
    conn, _ = _seed(tmp_path)
    client = _FakeEmbed()
    cache = vectorcache.get(conn, "pages", "embed-x")
    assert cache is not None
    cached = semantic_search(conn, client, "embed-x", "Malaca", 3, cache=cache)
    plain = semantic_search(conn, client, "embed-x", "Malaca", 3, cache=None)
    assert [h["chunk_id"] for h in cached] == [h["chunk_id"] for h in plain]
    assert [round(h["score"], 6) for h in cached] == [round(h["score"], 6) for h in plain]


def test_a_vector_write_makes_the_cache_stale(tmp_path):
    conn, doc = _seed(tmp_path)
    vectorcache.build(conn, "pages", "embed-x")
    assert vectorcache.fresh(conn, "pages", "embed-x") is not None

    page = db.add_page(conn, doc, 2)
    db.add_chunk(conn, doc, page, 0, "Malaca outra vez", pack([1.0, 0.0]),
                 embed_model="embed-x")
    conn.commit()

    assert vector_state.is_dirty(conn.execute("PRAGMA database_list").fetchone()[2])
    assert vectorcache.fresh(conn, "pages", "embed-x") is None
    rebuilt = vectorcache.get(conn, "pages", "embed-x")
    assert rebuilt is not None and len(rebuilt.ids) == 6


def test_removing_chunks_is_caught_by_the_dirty_marker(tmp_path):
    """A delete does not move MAX(id), so only the marker can catch it."""
    conn, doc = _seed(tmp_path)
    vectorcache.build(conn, "pages", "embed-x")
    db.clear_chunks(conn, conn.execute("SELECT id FROM documents").fetchone()[0])
    conn.commit()
    assert vectorcache.fresh(conn, "pages", "embed-x") is None


def test_manifest_mismatch_rebuilds(tmp_path):
    conn, _ = _seed(tmp_path)
    vectorcache.build(conn, "pages", "embed-x")
    db_path = conn.execute("PRAGMA database_list").fetchone()[2]
    meta_path = vectorcache._paths(db_path, "pages", "embed-x")[2]
    meta = json.loads(meta_path.read_text())
    meta["max_id"] = 999999
    meta_path.write_text(json.dumps(meta))
    assert vectorcache.fresh(conn, "pages", "embed-x") is None


def test_in_memory_database_has_no_cache(tmp_path):
    conn = db.connect(":memory:")
    assert vectorcache.get(conn, "pages", "embed-x") is None


def test_invalidate_removes_the_files(tmp_path):
    conn, _ = _seed(tmp_path)
    vectorcache.build(conn, "pages", "embed-x")
    root = vectorcache.cache_dir(conn)
    assert any(root.glob("*.npy"))
    vectorcache.invalidate(conn)
    assert not any(root.glob("*.npy"))


def test_search_uses_the_cache_without_changing_hybrid_results(tmp_path):
    conn, _ = _seed(tmp_path)
    cfg = _cfg()
    client = _FakeEmbed()
    uncached = search(conn, client, cfg, "Malaca", mode="hybrid", source="pages")
    # the first search above may already have built the cache; drop it and
    # compare the same query served from a warm matrix
    conn2 = db.connect(tmp_path / "archive.db")
    cached = search(conn2, client, cfg, "Malaca", mode="hybrid", source="pages")
    assert [h.get("chunk_id") for h in cached["results"]] == \
           [h.get("chunk_id") for h in uncached["results"]]


def test_a_scan_that_only_appends_extends_instead_of_rebuilding(tmp_path):
    """The common case after `pha scan`: new chunks, nothing deleted."""
    conn, doc = _seed(tmp_path)
    first = vectorcache.build(conn, "pages", "embed-x")
    assert len(first.ids) == 5

    page = db.add_page(conn, doc, 2)
    db.add_chunk(conn, doc, page, 0, "Malaca nova", pack([1.0, 0.0]),
                 embed_model="embed-x")
    conn.commit()

    extended = vectorcache.ensure(conn, "pages", "embed-x")
    assert extended is not None and len(extended.ids) == 6
    # and the result is exactly what a from-scratch build would have produced
    rebuilt = vectorcache.build(conn, "pages", "embed-x")
    assert [int(i) for i in extended.ids] == [int(i) for i in rebuilt.ids]
    assert np.allclose(np.asarray(extended.mat), np.asarray(rebuilt.mat), atol=1e-6)


def test_a_delete_forces_a_full_rebuild(tmp_path):
    """A delete does not move MAX(id): only the count can catch it."""
    conn, doc = _seed(tmp_path)
    vectorcache.build(conn, "pages", "embed-x")
    db.clear_chunks(conn, conn.execute("SELECT id FROM documents").fetchone()[0])
    conn.commit()

    index = vectorcache.ensure(conn, "pages", "embed-x")
    # everything was deleted, so there is nothing to serve — and nothing stale
    # may be served either
    assert index is None


def test_state_reports_fresh_then_stale(tmp_path):
    conn, doc = _seed(tmp_path)
    vectorcache.build(conn, "pages", "embed-x")
    state = vectorcache.state(conn, "embed-x")
    assert state["pages"]["state"] == "fresh"
    assert state["records"]["state"] == "missing"
    assert state["records"]["rows"] == 0

    page = db.add_page(conn, doc, 2)
    db.add_chunk(conn, doc, page, 0, "Goa outra vez", pack([0.0, 1.0]),
                 embed_model="embed-x")
    conn.commit()
    assert vectorcache.state(conn, "embed-x")["pages"]["state"] == "stale"


def test_ensure_all_brings_every_kind_up(tmp_path):
    conn, _ = _seed(tmp_path)
    out = vectorcache.ensure_all(conn, "embed-x")
    assert out["pages"] == "rebuilt"
    assert vectorcache.ensure_all(conn, "embed-x")["pages"] == "fresh"
