"""The text a historian reads: citation first, snippet under it, ties marked.

The old layout wrapped four lines per hit and put the full collection path
before the document. These tests pin the shape, not the exact spacing.
"""
from __future__ import annotations

import time
from types import SimpleNamespace

from personal_historical_archive import cli, db
from personal_historical_archive import notes as notes_memory
from personal_historical_archive.config import Config

TEXT = "chegaram estrangeiros da Provincia do Norte"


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
        for name, coll, page in (
            ("rodrigues-t1-v1.pdf",
             "collections/reference-works/francisco-rodrigues-hcjap", 622),
            ("schutte.pdf", "collections/jesuit-catalogues", 1089),
        ):
            doc = db.add_document(
                conn, filename=name, path=str(cfg.dropbox / name),
                sha256=name, size_bytes=1, mtime=1, kind="pdf",
                dir_path=coll, now=time.time(),
            )
            page_id = db.add_page(conn, doc, page)
            db.set_page_result(conn, page_id, raw_text=TEXT)
            db.add_chunk(conn, doc, page_id, 0, TEXT, None, "raw")
        conn.commit()
    finally:
        conn.close()
    (cfg.notes / "norte.md").write_text("# Norte\n\nOs estrangeiros do Norte.\n",
                                        encoding="utf-8")
    conn = db.connect(cfg.db_path)
    try:
        notes_memory.index_notes(cfg, conn)
    finally:
        conn.close()


def _args(**kw):
    base = dict(query="estrangeiros", mode="keyword", limit=10, collection=None,
                source="all", json=False, field_filters=None, encoder=None,
                record_kind=None, ignore_case=False, force=False, verbose=False)
    base.update(kw)
    return SimpleNamespace(**base)


def test_the_header_names_the_query_mode_and_scope(cfg_and_capsys):
    cfg, capsys = cfg_and_capsys
    cli.cmd_search(cfg, _args(collection="collections/reference-works",
                              source="pages"))
    out = capsys.readouterr().out
    assert 'query: "estrangeiros"' in out
    assert "mode: keyword" in out
    assert "source: pages" in out
    assert "collection: collections/reference-works" in out


def test_each_hit_leads_with_the_citation(cfg_and_capsys):
    cfg, capsys = cfg_and_capsys
    cli.cmd_search(cfg, _args())
    out = capsys.readouterr().out
    # the document + page on the hit line, and the exact command under it
    assert "rodrigues-t1-v1.pdf" in out
    assert "doc 1" in out and "p.622" in out
    assert "pha page 1 622" in out
    # the collection is shortened, not the full path
    assert "reference-works/francisco-rodrigues-hcjap" in out
    assert "collections/reference-works" not in out


def test_equal_scores_are_marked_as_a_tie(cfg_and_capsys):
    cfg, capsys = cfg_and_capsys
    cli.cmd_search(cfg, _args())
    out = capsys.readouterr().out
    assert "=" in out, "two hits with the same score must be marked as a tie"


def test_a_note_points_at_the_note_not_at_a_page(cfg_and_capsys):
    cfg, capsys = cfg_and_capsys
    cli.cmd_search(cfg, _args())
    out = capsys.readouterr().out
    note_lines = [ln for ln in out.splitlines() if ln.strip().startswith("3")]
    assert note_lines and "note" in note_lines[0]
    assert "notes/norte.md" in out


## fixtures ---------------------------------------------------------------

import pytest


@pytest.fixture()
def cfg_and_capsys(tmp_path, capsys):
    cfg = _cfg(tmp_path)
    _seed(cfg)
    return cfg, capsys
