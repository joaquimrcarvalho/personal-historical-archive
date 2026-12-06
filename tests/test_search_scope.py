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
    conn = db.connect(cfg.db_path, readonly=True)
    try:
        return search(conn, _NoEmbed(), cfg, kwargs.pop("query", "estrangeiros"),
                      **kwargs)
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
