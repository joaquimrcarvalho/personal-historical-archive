"""The notes index: the archive's memory, searchable beside its sources.

Notes are not documents. These tests pin the two properties that make the
feature safe as well as useful: a note is found by a query (keyword, semantic
and hybrid), and a note hit is *marked* as a conclusion, never fused into a
page or record — no document id, no page number, its own `kind`.
"""
from __future__ import annotations

import json
import time

import pytest
from types import SimpleNamespace

from personal_historical_archive import cli
from personal_historical_archive import db
from personal_historical_archive import notes as notes_memory
from personal_historical_archive.config import Config
from personal_historical_archive.search import search


class _OfflineEmbed:
    """A model client with no server and nothing to probe.

    The CLI paths under test create a real ModelClient; against a dead endpoint
    its window discovery retries for seconds. This fails instantly, so the
    pass degrades to text-only exactly as it would with the server down.
    """

    def embed(self, *a, **k):
        from personal_historical_archive.model_client import ModelError

        raise ModelError("embedding server offline")

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _offline_embed(monkeypatch):
    monkeypatch.setattr(cli, "_client", lambda *a, **k: _OfflineEmbed())


def _make_cfg(tmp_path) -> Config:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "config.yaml").write_text(
        f"paths:\n  archive_dir: {root / 'archive'}\n"
        "  dropbox: dropbox\n  inbox: inbox\n  library: library\n  renders: renders\n"
        "  notes: notes\n"
        "  palaeographers: palaeographers\n  editors: editors\n  encoders: encoders\n"
        "  models: models\n  prompts: prompts\n  db: archive.db\n"
        # A dead embedding endpoint: the CLI paths under test must never reach
        # a real LM Studio (the assertions do not depend on vectors), and a
        # cold model load would make the suite take seconds per test.
        "embeddings:\n  base_url: http://127.0.0.1:1/v1\n"
        "  model: embed-x\n  timeout_s: 1\n"
    )
    cfg = Config.load(root)
    cfg.ensure_dirs()
    return cfg


def _write_note(cfg, name: str, body: str) -> None:
    (cfg.notes / f"{name}.md").write_text(body, encoding="utf-8")


def _seed_page(cfg, text="Zumbae in Missione insulae Sumba"):
    """One document + one page chunk, so pages and notes can be told apart."""
    conn = db.connect(cfg.db_path)
    doc = db.add_document(
        conn, filename="schutte.pdf", path=str(cfg.dropbox / "schutte.pdf"),
        sha256="a", size_bytes=1, mtime=1, kind="pdf",
        dir_path="collections/SCHUTTE", now=time.time(),
    )
    page_id = db.add_page(conn, doc, 1089)
    db.set_page_result(conn, page_id, raw_text=text)
    db.add_chunk(conn, doc, page_id, 0, text, None, "raw")
    conn.commit()
    conn.close()


def _index(cfg, embed_client=None, force=False):
    conn = db.connect(cfg.db_path)
    try:
        return notes_memory.index_notes(cfg, conn, embed_client=embed_client, force=force)
    finally:
        conn.close()


class _FakeEmbed:
    """Stands in for the embed server: a deterministic vector per text."""

    def __init__(self, fail=False):
        self.fail = fail
        self.calls = []

    def embed(self, model, texts, batch_size=None):
        from personal_historical_archive.model_client import ModelError

        self.calls.append(list(texts))
        if self.fail:
            raise ModelError("model not loaded")
        return [[float((hash(t) % 97) + 1), 1.0, 0.5] for t in texts]


def _cfg_ns(cfg):
    return SimpleNamespace(
        default_mode="keyword", top_k=10, embed_model=cfg.embed_model,
        embed_base_url=cfg.embed_base_url, embed_timeout_s=1,
    )


# --------------------------------------------------------------- indexing

def test_index_creates_rows_and_excludes_the_readme(tmp_path):
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "zumbae", "---\ntitle: \"Zumbae = Sumba\"\n---\n\n# Heading\n\nBody text.\n")
    _write_note(cfg, "plain", "# A plain heading\n\nAnother body.\n")
    _write_note(cfg, "_draft", "template, not a note\n")
    assert (cfg.notes / "README.md").exists(), "ensure_dirs seeds the notes README"

    res = _index(cfg)
    assert res["changed"] == 2 and res["removed"] == 0

    conn = db.connect(cfg.db_path)
    try:
        rows = {r["name"]: r for r in db.all_notes(conn)}
        assert set(rows) == {"zumbae", "plain"}
        assert rows["zumbae"]["title"] == "Zumbae = Sumba"
        assert rows["plain"]["title"] == "A plain heading"
        assert rows["zumbae"]["sha256"]
        fts = conn.execute("SELECT COUNT(*) n FROM notes_fts").fetchone()["n"]
        assert fts == 2
    finally:
        conn.close()


def test_indexing_is_incremental_and_tracks_edits_and_deletions(tmp_path):
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "one", "# One\n\nfirst\n")
    _write_note(cfg, "two", "# Two\n\nsecond\n")
    assert _index(cfg)["changed"] == 2

    # Nothing changed: a second pass writes nothing at all.
    again = _index(cfg)
    assert again["changed"] == 0 and again["unchanged"] == 2

    # A touched mtime with identical content is not a change (backups, syncs).
    (cfg.notes / "one.md").touch()
    assert _index(cfg)["changed"] == 0

    # Edited content is re-indexed, and the OLD wording stops matching.
    _write_note(cfg, "one", "# One\n\nrewritten about Timor\n")
    assert _index(cfg)["changed"] == 1
    conn = db.connect(cfg.db_path)
    try:
        assert db.notes_keyword_search(conn, "first") == []
        assert len(db.notes_keyword_search(conn, "Timor")) == 1
    finally:
        conn.close()

    # A deleted note disappears from the index.
    (cfg.notes / "two.md").unlink()
    assert _index(cfg)["removed"] == 1
    conn = db.connect(cfg.db_path)
    try:
        assert [r["name"] for r in db.all_notes(conn)] == ["one"]
    finally:
        conn.close()


def test_unreadable_note_is_skipped_not_fatal(tmp_path):
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "good", "# Good\n\nbody\n")
    bad = cfg.notes / "bad.md"
    bad.write_text("# Bad\n\nbody\n")
    bad.chmod(0o000)
    try:
        res = _index(cfg)
    finally:
        bad.chmod(0o644)
    assert res["changed"] == 1, "one unreadable file must not fail the pass"


def test_embed_failure_indexes_text_only_then_fills_vectors(tmp_path):
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "one", "# One\n\nabout Timor\n")
    failing = _FakeEmbed(fail=True)
    res = _index(cfg, embed_client=failing)
    assert res["changed"] == 1 and res["embedded"] == 0
    assert "model not loaded" in (res["error"] or "")
    conn = db.connect(cfg.db_path)
    try:
        row = db.all_notes(conn)[0]
        assert row["text"] and row["embedding"] is None
    finally:
        conn.close()

    # A later pass with a working embedder fills the missing vector in place.
    good = _FakeEmbed()
    res = _index(cfg, embed_client=good)
    assert res["changed"] == 0 and res["embedded"] == 1
    conn = db.connect(cfg.db_path)
    try:
        assert db.all_notes(conn)[0]["embedding"] is not None
    finally:
        conn.close()


def test_ensure_indexed_probes_read_only_then_indexes(tmp_path):
    cfg = _make_cfg(tmp_path)
    assert notes_memory.ensure_indexed(cfg) is None, "nothing to do on an empty notes/"

    _write_note(cfg, "new", "# New\n\nsomething\n")
    res = notes_memory.ensure_indexed(cfg)
    assert res and res["changed"] == 1
    assert notes_memory.ensure_indexed(cfg) is None, "a current index writes nothing"


# --------------------------------------------------------------- search

def test_source_scoping_keeps_pages_and_notes_apart(tmp_path):
    cfg = _make_cfg(tmp_path)
    _seed_page(cfg)
    _write_note(cfg, "zumbae", "# Zumbae\n\nZumbae is Sumba, per the catalogue.\n")
    _index(cfg)

    conn = db.connect(cfg.db_path)
    try:
        notes_only = search(conn, None, _cfg_ns(cfg), "Zumbae", mode="keyword",
                            source="notes")
        assert [r["kind"] for r in notes_only["results"]] == ["note"]

        pages_only = search(conn, None, _cfg_ns(cfg), "Zumbae", mode="keyword",
                            source="pages")
        assert pages_only["results"], "the page matches too"
        assert all(r["kind"] == "page" for r in pages_only["results"])

        both = search(conn, None, _cfg_ns(cfg), "Zumbae", mode="keyword", source="all")
        kinds = [r["kind"] for r in both["results"]]
        assert "note" in kinds and "page" in kinds
    finally:
        conn.close()


def test_note_hit_shape_is_marked_as_a_conclusion(tmp_path):
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "zumbae", "---\ntitle: Zumbae = Sumba\n---\n\nBody about Zumbae.\n")
    _index(cfg)
    conn = db.connect(cfg.db_path)
    try:
        hit = search(conn, None, _cfg_ns(cfg), "Zumbae", mode="keyword",
                     source="notes")["results"][0]
        assert hit["kind"] == "note"
        assert hit["note"] == "zumbae"
        assert hit["title"] == "Zumbae = Sumba"
        assert hit["path"].endswith("zumbae.md")
        assert "Zumbae" in hit["text"]
        assert hit["text_truncated"] is False
        assert hit["snippet"]
        # It is not a page and must not pretend to be one.
        assert "document_id" not in hit and "page_no" not in hit
    finally:
        conn.close()


def test_fusion_keeps_a_note_and_a_chunk_with_the_same_number(tmp_path):
    """A note id of 1 must not swallow chunk 1: fusion keys on (kind, id)."""
    cfg = _make_cfg(tmp_path)
    _seed_page(cfg)
    _write_note(cfg, "zumbae", "# Zumbae\n\nZumbae is Sumba.\n")
    _index(cfg)

    conn = db.connect(cfg.db_path)
    try:
        assert conn.execute("SELECT MIN(id) FROM notes").fetchone()[0] == 1
        assert conn.execute("SELECT MIN(id) FROM chunks").fetchone()[0] == 1
        hits = search(conn, None, _cfg_ns(cfg), "Zumbae", mode="keyword",
                      source="all")["results"]
        keys = {(h["kind"], h.get("note_id") or h.get("chunk_id")) for h in hits}
        assert ("note", 1) in keys and ("page", 1) in keys
        assert len(hits) == 2
    finally:
        conn.close()


def test_semantic_note_search_uses_the_shared_embedding_model(tmp_path):
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "zumbae", "# Zumbae\n\nZumbae is Sumba.\n")
    client = _FakeEmbed()
    _index(cfg, embed_client=client)
    conn = db.connect(cfg.db_path)
    try:
        res = search(conn, client, _cfg_ns(cfg), "Sumba", mode="semantic",
                     source="notes")
        assert [r["kind"] for r in res["results"]] == ["note"]
        assert res["results"][0]["source"] == "semantic"
    finally:
        conn.close()


def test_notes_source_rejects_record_field_filters(tmp_path):
    cfg = _make_cfg(tmp_path)
    conn = db.connect(cfg.db_path)
    try:
        try:
            search(conn, None, _cfg_ns(cfg), "x", source="notes",
                   fields={"from": "Xavier"})
        except ValueError as e:
            assert "--field" in str(e)
        else:
            raise AssertionError("--field with --source notes must be refused")
    finally:
        conn.close()


# --------------------------------------------------------------- surfaces

def _search_args(**kw):
    base = dict(query="Zumbae", mode="keyword", limit=10, collection=None,
                source="notes", encoder=None, record_kind=None,
                field_filters=None, ignore_case=False, force=False,
                verbose=False, json=True)
    base.update(kw)
    return SimpleNamespace(**base)


def test_cli_search_prints_and_json_encodes_note_hits(tmp_path, capsys):
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "zumbae", "---\ntitle: Zumbae = Sumba\n---\n\nBody.\n")

    cli.cmd_search(cfg, _search_args())
    data = json.loads(capsys.readouterr().out)
    assert data["results"][0]["kind"] == "note"
    assert data["results"][0]["note_file"].endswith("zumbae.md")
    assert data["results"][0]["page_file"] is None

    cli.cmd_search(cfg, _search_args(json=False))
    out = capsys.readouterr().out
    # The hit line names the kind and the note; the path is the note's, not a
    # page's (the printer no longer prints a bracketed "[note]" tag).
    assert " note " in out and "zumbae" in out
    assert "Sumba" in out
    assert "notes/zumbae.md" in out


def test_cli_notes_list_index_and_show(tmp_path, capsys):
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "zumbae", "---\ntitle: Zumbae = Sumba\n---\n\nBody text.\n")

    cli.cmd_notes(cfg, SimpleNamespace(notes_cmd="index", force=False, json=False))
    assert "1 indexed" in capsys.readouterr().out

    cli.cmd_notes(cfg, SimpleNamespace(notes_cmd=None, json=False))
    out = capsys.readouterr().out
    assert "zumbae" in out and "Zumbae = Sumba" in out

    cli.cmd_notes(cfg, SimpleNamespace(notes_cmd="show", name="zumbae"))
    assert "Body text." in capsys.readouterr().out


def test_status_reports_the_notes_index(tmp_path, capsys):
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "zumbae", "# Zumbae\n\nbody\n")
    _index(cfg)
    cli.cmd_status(cfg, SimpleNamespace(json=True))
    data = json.loads(capsys.readouterr().out)
    assert data["notes"]["files"] == 1
    assert data["notes"]["indexed"] == 1
    assert data["notes"]["stale"] == 0


# --------------------------------------------------------------- chunking

class _KeywordEmbed:
    """Deterministic vectors that make ONE word decisive, so a chunk's content
    (not a hash) decides which vector wins."""

    def embed(self, model, texts, batch_size=None):
        return [[1.0, 0.0, 0.0] if "tailword" in t.lower() else [0.0, 1.0, 0.0]
                for t in texts]


def test_a_long_note_is_embedded_in_chunks_and_its_tail_is_searchable(tmp_path):
    """The window is 2048 tokens; a note is often longer. Embedded whole, only
    its head got a vector (144 of 171 notes on the Jesuit archive are over the
    window). Every chunk must be indexed, or the tail is invisible to semantic
    search."""
    cfg = _make_cfg(tmp_path)
    body = "# Long\n\n" + ("filler prose. " * 400) + "\ntailword appears only here.\n"
    _write_note(cfg, "long", body)
    client = _KeywordEmbed()

    res = _index(cfg, embed_client=client)

    assert res["chunks"] >= 2, "a 5 kB note must need more than one chunk"
    conn = db.connect(cfg.db_path)
    try:
        note = db.all_notes(conn)[0]
        rows = conn.execute(
            "SELECT chunk_no, text, embedding FROM note_chunks WHERE note_id=? "
            "ORDER BY chunk_no", (note["id"],)).fetchall()
        assert len(rows) == res["chunks"]
        assert note["embedding"] is not None, "the marker vector is the first chunk"
        assert any("tailword" in r["text"] for r in rows), "the tail got a chunk"
        assert all(len(r["text"]) <= 2000 for r in rows)
        hits = search(conn, client, _cfg_ns(cfg), "tailword", mode="semantic",
                      source="notes")["results"]
        assert [h["note"] for h in hits] == ["long"]
    finally:
        conn.close()


def test_a_whole_note_vector_from_an_older_pha_is_rechunked(tmp_path):
    """Upgrade path: a note with `notes.embedding` but no chunk rows must be
    reported as needing work and chunked, without the file changing."""
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "old", "# Old\n\n" + ("text " * 700) + "tailword\n")
    conn = db.connect(cfg.db_path)
    try:
        notes_memory.index_notes(cfg, conn)  # text only
        conn.execute("UPDATE notes SET embedding = ?, embed_model = ?",
                     (b"\0" * 12, cfg.embed_model))
        conn.commit()
        assert db.notes_missing_embeddings(conn, cfg.embed_model), \
            "a whole-note vector with no chunks must be flagged"
    finally:
        conn.close()

    res = _index(cfg, embed_client=_KeywordEmbed())

    assert res["changed"] == 0 and res["embedded"] == 1
    assert res["chunks"] >= 2
    conn = db.connect(cfg.db_path)
    try:
        note = db.all_notes(conn)[0]
        stored = conn.execute(
            "SELECT embedding FROM note_chunks WHERE note_id=?",
            (note["id"],)).fetchall()
        assert len(stored) == res["chunks"]
    finally:
        conn.close()


def test_deleting_a_note_deletes_its_chunks(tmp_path):
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "gone", "# Gone\n\n" + ("text " * 500) + "end\n")
    _index(cfg, embed_client=_KeywordEmbed())
    conn = db.connect(cfg.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) FROM note_chunks").fetchone()[0] > 1
        note_id = db.all_notes(conn)[0]["id"]
        db.delete_note(conn, note_id)
        conn.commit()
        assert conn.execute("SELECT COUNT(*) FROM note_chunks").fetchone()[0] == 0
    finally:
        conn.close()


def test_notes_stats_counts_embedded_notes_and_chunks(tmp_path):
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "one", "# One\n\n" + ("text " * 500) + "\n")
    _index(cfg, embed_client=_KeywordEmbed())
    conn = db.connect(cfg.db_path)
    try:
        stats = db.notes_stats(conn)
        assert stats["indexed"] == 1
        assert stats["embedded"] == 1
        assert stats["chunks"] >= 2
    finally:
        conn.close()


def test_an_archive_from_before_chunking_is_reported_as_needing_chunks(tmp_path):
    """A DB with no `note_chunks` table (an older pha) must not claim its
    whole-note vectors are a complete index: `pha status` says 0 embedded and
    the next index pass chunks every note."""
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "a", "# A\n\nbody\n")
    _index(cfg)
    conn = db.connect(cfg.db_path)
    try:
        conn.execute("DROP TABLE note_chunks")
        conn.commit()
        assert db.notes_stats(conn)["embedded"] == 0
        flagged = db.notes_missing_embeddings(conn, cfg.embed_model)
        assert [r["name"] for r in flagged] == ["a"]
    finally:
        conn.close()

    # The next index pass recreates the table and chunks the note.
    res = _index(cfg, embed_client=_KeywordEmbed())
    assert res["embedded"] == 1 and res["chunks"] >= 1
    conn = db.connect(cfg.db_path)
    try:
        assert db.notes_stats(conn)["embedded"] == 1
    finally:
        conn.close()


# --------------------------------------------------------------- automatic indexing

def test_index_notes_can_be_limited_to_named_notes(tmp_path):
    """An agent that just wrote one note indexes that note, not the folder."""
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "one", "# One\n\nfirst\n")
    _write_note(cfg, "two", "# Two\n\nsecond\n")
    conn = db.connect(cfg.db_path)
    try:
        res = notes_memory.index_notes(cfg, conn, only=["one"])
        assert res["changed"] == 1
        assert [r["name"] for r in db.all_notes(conn)] == ["one"]
        # the other note is still pending, not silently considered done
        assert notes_memory.stats(cfg, conn)["stale"] == 1
    finally:
        conn.close()


def test_indexing_a_named_note_that_vanished_removes_it(tmp_path):
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "gone", "# Gone\n\nbody\n")
    _index(cfg)
    (cfg.notes / "gone.md").unlink()
    conn = db.connect(cfg.db_path)
    try:
        res = notes_memory.index_notes(cfg, conn, only=["gone"])
        assert res["removed"] == 1
        assert db.all_notes(conn) == []
    finally:
        conn.close()


def test_pages_only_search_still_indexes_notes(tmp_path, capsys):
    """The regression: the refresh used to be tied to `--source` including
    notes, so a researcher who always searched one collection (or only pages)
    never indexed a note at all."""
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "fresh", "# Fresh\n\nA conclusion written this morning.\n")

    cli.cmd_search(cfg, _search_args(query="Fresh", source="pages"))
    data = json.loads(capsys.readouterr().out)
    assert "1 note(s) indexed" in (data["note"] or "")

    conn = db.connect(cfg.db_path)
    try:
        assert [r["name"] for r in db.all_notes(conn)] == ["fresh"]
    finally:
        conn.close()


def test_cli_notes_index_accepts_names(tmp_path, capsys):
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "one", "# One\n\nfirst\n")
    _write_note(cfg, "two", "# Two\n\nsecond\n")

    cli.cmd_notes(cfg, SimpleNamespace(notes_cmd="index", names=["one"], force=False,
                                      json=False))
    assert "1 indexed" in capsys.readouterr().out
    conn = db.connect(cfg.db_path)
    try:
        assert [r["name"] for r in db.all_notes(conn)] == ["one"]
    finally:
        conn.close()


def test_cli_notes_index_rejects_an_unknown_name(tmp_path, capsys):
    cfg = _make_cfg(tmp_path)
    _write_note(cfg, "one", "# One\n\nfirst\n")
    with pytest.raises(SystemExit) as exc:
        cli.cmd_notes(cfg, SimpleNamespace(notes_cmd="index", names=["nope"],
                                          force=False, json=False))
    assert exc.value.code == 2
    assert "no note named 'nope'" in capsys.readouterr().err
    conn = db.connect(cfg.db_path)
    try:
        assert db.all_notes(conn) == []
    finally:
        conn.close()


def test_the_watcher_indexes_a_saved_note(tmp_path):
    from personal_historical_archive.ingest import _NotesWatchHandler

    cfg = _make_cfg(tmp_path)
    handler = _NotesWatchHandler(cfg)
    _write_note(cfg, "watched", "# Watched\n\nSaved while watching.\n")
    handler._run()
    conn = db.connect(cfg.db_path)
    try:
        assert [r["name"] for r in db.all_notes(conn)] == ["watched"]
    finally:
        conn.close()


def test_the_watcher_ignores_subfolders_and_templates(tmp_path):
    from personal_historical_archive.ingest import _NotesWatchHandler

    cfg = _make_cfg(tmp_path)
    handler = _NotesWatchHandler(cfg)

    class _Event:
        is_directory = False

        def __init__(self, path):
            self.src_path = str(path)

    for path in (cfg.notes / "sub" / "tool.md",        # subfolder: tool state
                 cfg.notes / "_draft.md",              # template
                 cfg.notes / "README.md",              # instructions
                 cfg.notes / "note.txt"):              # not markdown
        handler.on_any_event(_Event(path))
        assert handler._timer is None, f"{path} must not schedule an index pass"

    handler.on_any_event(_Event(cfg.notes / "real.md"))
    assert handler._timer is not None
    handler._timer.cancel()
