"""Search scope and ranking: a collection means pages, and evidence outranks memory.

Two properties the replay of a real question broke:

- `--collection` used to return *notes* too. A note lives in `notes/`, not in a
  collection, so scoping to `collections/reference-works` quietly mixed the
  whole archive's memory arm into a search the caller had narrowed to a shelf.
- Notes used to enter the same fusion as pages, and on a common term they took
  the top slots — six notes before the first page for `estrangeiros`. The skill
  tells the agent that a note is a conclusion to check and a page is the
  evidence, so the order must say the same thing.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

from personal_historical_archive import db
from personal_historical_archive import notes as notes_memory
from personal_historical_archive.config import Config
from personal_historical_archive.model_client import ModelError
from personal_historical_archive.search import search

TEXT = "chegaram estrangeiros da Provincia do Norte"


class _NoEmbed:
    """No embed server: the keyword arms are enough to test scope and order."""

    def embed(self, model, texts, batch_size=None):
        raise ModelError("no model in this test")


def _cfg(tmp_path) -> Config:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "config.yaml").write_text(
        f"paths:\n  archive_dir: {root / 'archive'}\n"
        "  dropbox: dropbox\n  inbox: inbox\n  library: library\n  renders: renders\n"
        "  notes: notes\n  palaeographers: palaeographers\n  editors: editors\n"
        "  encoders: encoders\n  models: models\n  prompts: prompts\n  db: archive.db\n"
    )
    cfg = Config.load(root)
    cfg.ensure_dirs()
    return cfg


def _seed(cfg):
    conn = db.connect(cfg.db_path)
    try:
        for name, collection in (
            ("refworks.pdf", "collections/REFWORKS"),
            ("other.pdf", "collections/OTHER"),
        ):
            doc = db.add_document(
                conn, filename=name, path=str(cfg.dropbox / name),
                sha256=name, size_bytes=1, mtime=1, kind="pdf",
                dir_path=collection, now=time.time(),
            )
            page = db.add_page(conn, doc, 1)
            db.set_page_result(conn, page, raw_text=TEXT)
            db.add_chunk(conn, doc, page, 0, TEXT, None, "raw")
        conn.commit()
    finally:
        conn.close()
    (cfg.notes / "norte.md").write_text(
        "# Norte\n\nOs estrangeiros do Norte davam trabalho na Provincia.\n",
        encoding="utf-8")
    conn = db.connect(cfg.db_path)
    try:
        notes_memory.index_notes(cfg, conn)   # text only, no vectors
    finally:
        conn.close()


def _search(cfg, **kwargs):
    client = kwargs.pop("client", None) or _NoEmbed()
    conn = db.connect(cfg.db_path, readonly=True)
    try:
        return search(conn, client, cfg, kwargs.pop("query", "estrangeiros"),
                      **kwargs)
    finally:
        conn.close()


class _FixedEmbed:
    """Every text gets the same vector: semantic always returns `limit` hits."""

    def embed(self, model, texts, batch_size=None):
        return [[1.0, 0.0, 0.0] for _ in texts]


def _add_pages(cfg, n, text=TEXT, embedded=False):
    """n more matching pages, one document each (so the chunk ids are distinct)."""
    from personal_historical_archive.embed import pack

    conn = db.connect(cfg.db_path)
    try:
        for i in range(n):
            doc = db.add_document(
                conn, filename=f"extra{i}.pdf",
                path=str(cfg.dropbox / f"extra{i}.pdf"), sha256=f"extra{i}",
                size_bytes=1, mtime=1, kind="pdf", dir_path="collections/MANY",
                now=time.time())
            page = db.add_page(conn, doc, 1)
            db.set_page_result(conn, page, raw_text=text)
            db.add_chunk(conn, doc, page, 0, text,
                         pack([0.0, 1.0, 0.0]) if embedded else None, "raw",
                         embed_model=cfg.embed_model if embedded else None)
        conn.commit()
    finally:
        conn.close()


def test_a_collection_scope_returns_no_notes(tmp_path):
    cfg = _cfg(tmp_path)
    _seed(cfg)
    res = _search(cfg, mode="keyword", source="all",
                  collection="collections/REFWORKS", limit=10)
    kinds = [h["kind"] for h in res["results"]]
    assert "note" not in kinds, kinds
    assert res["results"], "the page in that collection must still be found"
    assert all(h.get("collection") == "collections/REFWORKS"
               for h in res["results"])
    assert "not part of a collection" in (res["note"] or "")


def test_notes_only_with_a_collection_says_why_it_is_empty(tmp_path):
    cfg = _cfg(tmp_path)
    _seed(cfg)
    res = _search(cfg, mode="keyword", source="notes",
                  collection="collections/REFWORKS", limit=10)
    assert res["results"] == []
    assert "not part of a collection" in (res["note"] or "")


def test_without_a_collection_notes_are_still_returned(tmp_path):
    cfg = _cfg(tmp_path)
    _seed(cfg)
    res = _search(cfg, mode="keyword", source="all", limit=10)
    assert any(h["kind"] == "note" for h in res["results"])


def test_pages_come_before_notes_and_notes_are_capped(tmp_path):
    cfg = _cfg(tmp_path)
    _seed(cfg)
    res = _search(cfg, mode="keyword", source="all", limit=4)
    kinds = [h["kind"] for h in res["results"]]
    # limit 4 -> at most one note, and always after the evidence
    assert kinds.count("note") <= 1, kinds
    if "note" in kinds:
        assert kinds.index("note") == len(kinds) - 1, kinds


def test_a_limit_too_small_for_notes_keeps_the_pages(tmp_path):
    cfg = _cfg(tmp_path)
    _seed(cfg)
    res = _search(cfg, mode="keyword", source="all", limit=2)
    assert res["results"], "pages must survive a small limit"
    assert all(h["kind"] != "note" for h in res["results"])


def test_a_full_page_limit_does_not_hide_a_keyword_matched_note(tmp_path):
    """The report's case: 12 matching pages fill `limit=10`, and the one note
    whose text contains the word must still come back, after the evidence."""
    cfg = _cfg(tmp_path)
    _seed(cfg)            # 2 matching pages + notes/norte.md
    _add_pages(cfg, 10)   # 12 matching pages in all
    res = _search(cfg, mode="keyword", source="all", limit=10)
    kinds = [h["kind"] for h in res["results"]]
    assert len(res["results"]) == 10
    assert "note" in kinds, kinds
    assert kinds[-1] == "note", "evidence first, then the note"
    assert kinds.count("note") <= 10 // 4


def test_a_full_limit_does_not_hide_a_keyword_matched_note_in_hybrid(tmp_path):
    """Hybrid is the normal case of the bug: the semantic page arm returns
    `limit` chunks for ANY query (there is no score floor), so the page list
    always fills the limit. The note the query names must keep its seat."""
    cfg = _cfg(tmp_path)
    conn = db.connect(cfg.db_path)
    try:
        for i in range(12):
            doc = db.add_document(
                conn, filename=f"h{i}.pdf", path=str(cfg.dropbox / f"h{i}.pdf"),
                sha256=f"h{i}", size_bytes=1, mtime=1, kind="pdf",
                dir_path="collections/HLY", now=time.time())
            page = db.add_page(conn, doc, 1)
            text = f"pagina {i} sobre outra coisa qualquer"
            db.set_page_result(conn, page, raw_text=text)
            from personal_historical_archive.embed import pack
            db.add_chunk(conn, doc, page, 0, text, pack([0.0, 1.0, 0.0]),
                         "raw", embed_model=cfg.embed_model)
        conn.commit()
    finally:
        conn.close()
    (cfg.notes / "norte.md").write_text(
        "# Norte\n\nOs estrangeiros do Norte davam trabalho na Provincia.\n",
        encoding="utf-8")
    conn = db.connect(cfg.db_path)
    try:
        notes_memory.index_notes(cfg, conn, embed_client=_FixedEmbed())
    finally:
        conn.close()

    res = _search(cfg, mode="hybrid", source="all", limit=10,
                  client=_FixedEmbed())
    kinds = [h["kind"] for h in res["results"]]
    assert len(res["results"]) == 10
    assert "note" in kinds, kinds
    assert kinds[-1] == "note"


def test_when_no_note_matches_the_pages_still_fill_the_limit(tmp_path):
    cfg = _cfg(tmp_path)
    _seed(cfg)
    _add_pages(cfg, 10)
    res = _search(cfg, mode="keyword", source="all", limit=10, query="inexistente")
    assert len(res["results"]) == 0 or all(
        h["kind"] != "note" for h in res["results"])


def test_omitted_note_hits_are_reported_not_silent(tmp_path):
    """Notes are capped at a quarter of the limit. When that cap cuts hits the
    result says so, so "no notes" can be told from "notes were not shown"."""
    cfg = _cfg(tmp_path)
    _seed(cfg)
    for i in range(3):
        (cfg.notes / f"outra{i}.md").write_text(
            f"# Outra {i}\n\nOs estrangeiros de outra nota {i}.\n",
            encoding="utf-8")
    conn = db.connect(cfg.db_path)
    try:
        notes_memory.index_notes(cfg, conn)
    finally:
        conn.close()
    res = _search(cfg, mode="keyword", source="all", limit=8)   # cap = 2 notes
    kinds = [h["kind"] for h in res["results"]]
    assert kinds.count("note") == 2
    assert res["note"] and "note" in res["note"].lower()
    assert "--source notes" in res["note"]


def test_a_meaning_only_note_does_not_displace_a_page_in_hybrid(tmp_path):
    """A note that only sits near the query vector is a hint, not a reserved
    seat: with the limit full of pages it is left out — and said so."""
    cfg = _cfg(tmp_path)
    conn = db.connect(cfg.db_path)
    try:
        for i in range(12):
            doc = db.add_document(
                conn, filename=f"m{i}.pdf", path=str(cfg.dropbox / f"m{i}.pdf"),
                sha256=f"m{i}", size_bytes=1, mtime=1, kind="pdf",
                dir_path="collections/MLY", now=time.time())
            page = db.add_page(conn, doc, 1)
            text = f"pagina {i} sobre outra coisa qualquer"
            db.set_page_result(conn, page, raw_text=text)
            from personal_historical_archive.embed import pack
            db.add_chunk(conn, doc, page, 0, text, pack([0.0, 1.0, 0.0]),
                         "raw", embed_model=cfg.embed_model)
        conn.commit()
    finally:
        conn.close()
    (cfg.notes / "so-por-significado.md").write_text(
        "# Só por significado\n\nUma conclusão sem as palavras da pergunta.\n",
        encoding="utf-8")
    conn = db.connect(cfg.db_path)
    try:
        notes_memory.index_notes(cfg, conn, embed_client=_FixedEmbed())
    finally:
        conn.close()
    res = _search(cfg, mode="hybrid", source="all", limit=10,
                  client=_FixedEmbed(), query="estrangeiros")
    kinds = [h["kind"] for h in res["results"]]
    assert "note" not in kinds, "a meaning-only note must not displace evidence"
    assert res["note"], "the omitted note hit must be mentioned"


def test_without_note_hits_the_pages_fill_the_limit_and_the_note_is_silent(tmp_path):
    cfg = _cfg(tmp_path)
    _seed(cfg)
    _add_pages(cfg, 10)
    res = _search(cfg, mode="keyword", source="all", limit=10, query="chegaram")
    assert len(res["results"]) == 10
    assert all(h["kind"] == "page" for h in res["results"])
    assert res["note"] is None, "no note hit means nothing to report"


def test_semantic_mode_reserves_a_seat_for_a_meaning_matched_note(tmp_path):
    """In `--mode semantic` meaning was what the caller asked for: the notes'
    semantic arm is the only note signal there is, so it keeps a seat."""
    from personal_historical_archive.embed import pack

    cfg = _cfg(tmp_path)
    conn = db.connect(cfg.db_path)
    try:
        for i in range(12):
            doc = db.add_document(
                conn, filename=f"s{i}.pdf", path=str(cfg.dropbox / f"s{i}.pdf"),
                sha256=f"s{i}", size_bytes=1, mtime=1, kind="pdf",
                dir_path="collections/SLY", now=time.time())
            page = db.add_page(conn, doc, 1)
            text = f"pagina {i} sobre outra coisa qualquer"
            db.set_page_result(conn, page, raw_text=text)
            db.add_chunk(conn, doc, page, 0, text, pack([0.0, 1.0, 0.0]),
                         "raw", embed_model=cfg.embed_model)
        conn.commit()
    finally:
        conn.close()
    (cfg.notes / "sentido.md").write_text(
        "# Sentido\n\nUma conclusão que só se encontra pelo sentido.\n",
        encoding="utf-8")
    conn = db.connect(cfg.db_path)
    try:
        notes_memory.index_notes(cfg, conn, embed_client=_FixedEmbed())
    finally:
        conn.close()

    res = _search(cfg, mode="semantic", source="all", limit=10,
                  client=_FixedEmbed(), query="qualquer")
    kinds = [h["kind"] for h in res["results"]]
    assert "note" in kinds, kinds
    assert kinds[-1] == "note"


def test_the_record_arms_degradation_note_is_not_lost_in_a_default_search(tmp_path):
    """The report's §8: in the source=all path the record arm's note was
    assigned and never added to the response."""
    cfg = _cfg(tmp_path)
    _seed(cfg)
    res = _search(cfg, mode="semantic", source="all", limit=10)
    assert res["note"] and "Record semantic search unavailable" in res["note"], res["note"]
