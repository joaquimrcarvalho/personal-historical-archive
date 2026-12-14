"""Tests for the MCP server's report tools (pha_collection_status, etc.)."""

from __future__ import annotations

import json
from pathlib import Path

import personal_historical_archive.config as c
from personal_historical_archive.config import Config
from personal_historical_archive import db
from personal_historical_archive import mcp_server


def _make_config(tmp_path: Path) -> Config:
    root = tmp_path / "proj"
    root.mkdir(exist_ok=True)
    (root / "config.yaml").write_text(
        "paths:\n  dropbox: dropbox\n  palaeographers: palaeographers\n"
        "  editors: editors\n  encoders: encoders\n  prompts: prompts\n"
    )
    return Config.load(root)


def _seed(cfg: Config) -> dict:
    """Create a collection with one doc + a palaeographer/editor and an
    encoder selection, and populate the DB with a couple of done pages."""
    drop = cfg.dropbox
    col = drop / "collections" / "testcol"
    col.mkdir(parents=True)
    src = col / "doc.pdf"
    src.write_bytes(b"%PDF-1.4 fake")
    (col / "palaeographer").write_text("qwen-local")
    (col / "editor").write_text("generic")
    enc = col / "encoders"
    enc.mkdir()
    (enc / "letters.md").write_text("---\ndescription: x\n---\n")
    # encoders are opt-in: the folder is a library, so the collection names one
    (col / "pha.yaml").write_text(
        "encoders:\n  - rules: letters\n    model: default\n", encoding="utf-8")
    # a bare root doc with no config
    rootdoc = drop / "root.pdf"
    rootdoc.write_bytes(b"%PDF bare")

    conn = db.connect(cfg.db_path)
    try:
        doc1 = db.add_document(conn, filename="doc.pdf", path=str(src), sha256="a",
                               size_bytes=10, mtime=1, kind="pdf",
                               dir_path="collections/testcol", now="2026-01-01")
        doc2 = db.add_document(conn, filename="root.pdf", path=str(rootdoc), sha256="b",
                               size_bytes=10, mtime=1, kind="pdf",
                               dir_path="", now="2026-01-01")
        for p in (1, 2):
            pid = db.add_page(conn, doc1, p)
            db.set_page_result(conn, pid, raw_text="text")
        # one text-only chunk -> keyword-only index for doc1
        p1 = conn.execute(
            "SELECT id FROM pages WHERE document_id=? AND page_no=1", (doc1,)
        ).fetchone()["id"]
        db.add_chunk(conn, doc1, p1, 0, "text chunk", None)
        db.update_document(conn, doc1, palaeographer="qwen-local", editor="generic")
        conn.commit()
    finally:
        conn.close()
    return {"doc1": doc1, "doc2": doc2}


def test_pha_search_returns_the_full_result_dict(tmp_path):
    """`pha_search` returns {mode, query, results, note} — matching
    `pha search --json` — so an MCP agent can tell hybrid results from a
    keyword-only degrade. It used to return a bare list and threw the note away
    (which already lost the pre-existing 'embedding model unreachable' note)."""
    cfg = _make_config(tmp_path)
    _seed(cfg)
    mcp = mcp_server.make_server(cfg)
    search_fn = None
    import asyncio
    for t in asyncio.run(mcp.list_tools()):
        if t.name == "pha_search":
            search_fn = t.fn
    assert search_fn is not None, "pha_search tool not registered"

    # keyword mode: no embed model is touched, so no network is involved
    res = search_fn(query="text", mode="keyword")
    assert isinstance(res, dict)
    assert set(res) == {"mode", "query", "results", "note"}
    assert res["mode"] == "keyword"
    assert res["query"] == "text"
    assert res["note"] is None
    assert res["results"], "the seeded chunk is a keyword hit"


def test_collection_status_shape(tmp_path):
    cfg = _make_config(tmp_path)
    _seed(cfg)
    mcp = mcp_server.make_server(cfg)
    # resolve the tool function directly
    status_fn = None
    import asyncio
    for t in asyncio.run(mcp.list_tools()):
        if t.name == "pha_collection_status":
            status_fn = t.fn
    assert status_fn is not None, "pha_collection_status tool not registered"

    report = status_fn()
    # find the testcol group
    colgroup = next((g for g in report if g["collection"] == "collections/testcol"), None)
    assert colgroup is not None, f"testcol missing from {[g['collection'] for g in report]}"
    doc = colgroup["documents"][0]
    # progress
    assert doc["progress"]["pages_done"] == 2
    assert doc["progress"]["pages_total"] == 2 if doc["progress"]["pages_total"] else True
    # recorded config
    assert doc["config_recorded"]["palaeographer"] == "qwen-local"
    assert doc["config_recorded"]["editor"] == "generic"
    # resolved (from selection files)
    assert doc["config_resolved"]["palaeographer"] == "qwen-local"
    assert doc["config_resolved"]["editor"] == "generic"
    assert "letters" in doc["config_resolved"]["encoders"]
    # stage: transcribed + edited
    assert "transcribed" in doc["stage"]
    assert "edited" in doc["stage"]
    # per-document index stats: text-only chunk -> no embeddings yet
    assert doc["index"]["chunks"] == 1
    assert doc["index"]["embedded"] == 0
    assert "embedded" not in doc["stage"]


def test_collection_status_embedded_stage(tmp_path):
    """A document whose chunks all carry vectors reports the embedded stage."""
    cfg = _make_config(tmp_path)
    seed = _seed(cfg)
    conn = db.connect(cfg.db_path)
    try:
        conn.execute("UPDATE chunks SET embedding = x'01' WHERE document_id = ?",
                     (seed["doc1"],))
        conn.commit()
    finally:
        conn.close()
    import asyncio
    mcp = mcp_server.make_server(cfg)
    status_fn = None
    for t in asyncio.run(mcp.list_tools()):
        if t.name == "pha_collection_status":
            status_fn = t.fn
    report = status_fn()
    colgroup = next((g for g in report if g["collection"] == "collections/testcol"), None)
    doc = colgroup["documents"][0]
    assert doc["index"]["chunks"] == 1
    assert doc["index"]["embedded"] == 1
    assert "embedded" in doc["stage"]


def test_collection_status_default_palaeographer(tmp_path):
    """A doc with no selection file falls back to the effective default."""
    cfg = _make_config(tmp_path)
    _seed(cfg)
    import asyncio
    import personal_historical_archive.config as c
    # set a known default so the fallback is deterministic
    cfg.active_palaeographer = "qwen-local"
    mcp = mcp_server.make_server(cfg)
    status_fn = None
    for t in asyncio.run(mcp.list_tools()):
        if t.name == "pha_collection_status":
            status_fn = t.fn
    report = status_fn()
    # the bare root doc has no selection file -> effective default
    rootgroup = next((g for g in report if g["collection"] == "(root)"), None)
    assert rootgroup is not None
    doc = rootgroup["documents"][0]
    assert doc["config_resolved"]["palaeographer"] == "qwen-local"
    assert "default" in (doc["config_resolved"]["palaeographer_source"] or "")


def test_get_page_versions(tmp_path):
    """pha_get_page returns transcribed, edited and encoded versions of a page."""
    cfg = _make_config(tmp_path)
    seed = _seed(cfg)
    doc_id = seed["doc1"]
    conn = db.connect(cfg.db_path)
    try:
        # an edited version + an encoded record on page 1
        pg = conn.execute("SELECT id FROM pages WHERE document_id=? AND page_no=1",
                          (doc_id,)).fetchone()
        db.set_page_edit(conn, pg["id"], "generic", text="EDITED TEXT")
        db.add_record(conn, doc_id, "letters", "letter",
                      '{"letter": "x", "letter_attributes": {"from": "a"}}', "1")
        conn.commit()
    finally:
        conn.close()

    import asyncio
    mcp = mcp_server.make_server(cfg)
    fns = {t.name: t.fn for t in asyncio.run(mcp.list_tools())}
    r = fns["pha_get_page"](doc_id, 1)
    assert r["transcribed"] == "text"           # raw_text set in _seed
    assert r["edited"] == {"generic": "EDITED TEXT"}
    assert len(r["encoded"]) == 1
    assert r["encoded"][0]["kind"] == "letter"
    # `data` is the parsed record object, not the raw JSON string
    assert r["encoded"][0]["data"] == {
        "letter": "x", "letter_attributes": {"from": "a"}}
    # always a list, even when the page has no encoder output
    assert fns["pha_get_page"](doc_id, 2)["encoded"] == []
    assert r["records_url"].endswith("/records.json?page=1")


def _sidecar_cfg(tmp_path: Path) -> Config:
    """A project whose collection is configured by a pha.yaml sidecar pointing at
    real definitions, with a STALE legacy selection file beside it (the sidecar
    must win)."""
    cfg = _make_config(tmp_path)
    cfg.palaeographers_dir.mkdir(parents=True, exist_ok=True)
    cfg.editors_dir.mkdir(parents=True, exist_ok=True)
    cfg.models_dir.mkdir(parents=True, exist_ok=True)
    (cfg.palaeographers_dir / "ocr.md").write_text(
        "---\ndescription: OCR pass\n---\nTranscribe with a local OCR engine.\n")
    (cfg.editors_dir / "modern-pt.md").write_text(
        "---\ndescription: modernise\n---\nModernise the spelling.\n")
    (cfg.models_dir / "liteparse.md").write_text(
        "---\ndescription: LiteParse local OCR\nengine: liteparse\n"
        "liteparse_lang: por\n---\n")
    cfg = Config.load(cfg.root)          # pick the new definitions up
    _seed(cfg)
    (cfg.dropbox / "collections" / "testcol" / "pha.yaml").write_text(
        "palaeographer:\n  rules: ocr\n  model: liteparse\n"
        "editor:\n  rules: modern-pt\n  model: default\n"
        # encoders are opt-in: the folder beside the document is a library,
        # so the collection NAMES the one it wants (see extract.encoder_files_for)
        "encoders:\n  - rules: letters\n    model: default\n", encoding="utf-8")
    return cfg


def test_collection_status_honours_pha_yaml_sidecar(tmp_path):
    """A collection configured by a pha.yaml sidecar is reported with the
    sidecar's rules + model, even with a stale legacy selection file beside it.

    Regression test: pha_collection_status used to resolve the live config with
    the legacy `palaeographer` / `editor` resolvers only, so every
    sidecar-configured collection was reported as the configured default
    palaeographer with no editor — disagreeing with the CLI and the pipeline
    (sidecar.resolve_stages).
    """
    cfg = _sidecar_cfg(tmp_path)

    import asyncio
    mcp = mcp_server.make_server(cfg)
    fns = {t.name: t.fn for t in asyncio.run(mcp.list_tools())}
    report = fns["pha_collection_status"]()
    doc = next(g for g in report
               if g["collection"] == "collections/testcol")["documents"][0]
    resolved = doc["config_resolved"]

    # the sidecar wins over the legacy files ("qwen-local" / "generic")
    assert resolved["palaeographer"] == "ocr"
    assert resolved["palaeographer_model"] == "liteparse"
    assert "pha.yaml" in resolved["palaeographer_source"]
    assert resolved["editor"] == "modern-pt"
    assert resolved["editor_model"] == "default"
    assert resolved["problems"] == []


def test_config_tools_agree_on_sidecar_config(tmp_path):
    """Both config-inspection tools resolve through sidecar.resolve_stages, so
    pha_collection_config and pha_collection_status cannot disagree about the
    same collection (they used to: one honoured the pha.yaml sidecar, the other
    reported the configured default)."""
    cfg = _sidecar_cfg(tmp_path)

    import asyncio
    fns = {t.name: t.fn
           for t in asyncio.run(mcp_server.make_server(cfg).list_tools())}

    cfg_tool = fns["pha_collection_config"]("collections/testcol")
    resolved = fns["pha_collection_status"](
        "collections/testcol")[0]["documents"][0]["config_resolved"]

    assert cfg_tool["palaeographer"]["id"] == resolved["palaeographer"] == "ocr"
    assert (cfg_tool["palaeographer"]["model_ref"]
            == resolved["palaeographer_model"] == "liteparse")
    assert cfg_tool["editor"]["id"] == resolved["editor"] == "modern-pt"
    assert cfg_tool["editor"]["model_ref"] == resolved["editor_model"] == "default"
    assert cfg_tool["problems"] == resolved["problems"] == []
    # encoders are reported by both, identically
    assert [e["id"] for e in cfg_tool["encoders"]] == resolved["encoders"] == ["letters"]


def test_get_page_reports_navigation(tmp_path):
    """pha_get_page carries page_count/prev/next and the served viewer URLs."""
    cfg = _make_config(tmp_path)
    seed = _seed(cfg)
    doc_id = seed["doc1"]
    conn = db.connect(cfg.db_path)
    try:
        db.update_document(conn, doc_id, page_count=2)
        conn.commit()
    finally:
        conn.close()

    import asyncio
    mcp = mcp_server.make_server(cfg)
    fns = {t.name: t.fn for t in asyncio.run(mcp.list_tools())}
    first = fns["pha_get_page"](doc_id, 1)
    assert first["page_count"] == 2
    assert first["prev_page"] is None and first["next_page"] == 2
    assert first["page_url"].endswith("/doc/testcol-doc/p001")
    assert first["overview_url"].endswith("/doc/testcol-doc/")
    last = fns["pha_get_page"](doc_id, 2)
    assert last["prev_page"] == 1 and last["next_page"] is None


# ------------------------------------------------------- bibliographic reference

SIDECAR = """<?xml version="1.0"?>
<mods xmlns="http://www.loc.gov/mods/v3" version="3.8">
  <titleInfo><title>Documentos históricos do Padroado do Oriente</title><partNumber>IV</partNumber></titleInfo>
  <name type="personal"><namePart type="family">Silva</namePart><namePart type="given">António</namePart></name>
  <location><shelfLocator>BNP RES. 1234 V.</shelfLocator></location>
  <recordInfo><recordOrigin>human-supplied</recordOrigin></recordInfo>
</mods>
"""


def _tools(mcp):
    import asyncio

    return {t.name: t.fn for t in asyncio.run(mcp.list_tools())}


def test_page_and_document_carry_the_reference(tmp_path):
    """A remote client must get the reference without reaching the dropbox."""
    cfg = _make_config(tmp_path)
    ids = _seed(cfg)
    (cfg.dropbox / "collections" / "testcol" / "doc.mods.xml").write_text(
        SIDECAR, encoding="utf-8")
    from personal_historical_archive.ingest import sync_bibliography

    conn = db.connect(cfg.db_path)
    try:
        sync_bibliography(cfg, conn)
    finally:
        conn.close()

    fns = _tools(mcp_server.make_server(cfg))

    page = fns["pha_get_page"](document_id=ids["doc1"], page_no=1)
    assert page["reference"].startswith("Silva, António")
    assert page["reference_verified"] is True
    assert page["bibliography"]["part_number"] == "IV"

    doc = fns["pha_get_document"](document_id=ids["doc1"])
    assert doc["reference"].startswith("Silva, António")

    listing = fns["pha_list_documents"]()
    row = next(r for r in listing if r["id"] == ids["doc1"])
    assert row["reference"].startswith("Silva, António")

    # the unreferenced root document is reported as such, not as an error
    other = next(r for r in listing if r["id"] == ids["doc2"])
    assert other["reference"] is None and other["reference_verified"] is None


def test_reference_is_marked_when_machine_drafted(tmp_path):
    cfg = _make_config(tmp_path)
    ids = _seed(cfg)
    (cfg.dropbox / "collections" / "testcol" / "doc.mods.xml").write_text(
        SIDECAR.replace("human-supplied", "fetched-from-zotero-unverified"), encoding="utf-8")
    from personal_historical_archive.ingest import sync_bibliography

    conn = db.connect(cfg.db_path)
    try:
        sync_bibliography(cfg, conn)
    finally:
        conn.close()
    fns = _tools(mcp_server.make_server(cfg))
    page = fns["pha_get_page"](document_id=ids["doc1"], page_no=1)
    assert page["reference_verified"] is False


def test_pha_handoff_status_reports_leases_and_is_read_only(tmp_path):
    """The tool an agent uses to learn that a document is not stuck but LENT:
    while it is out, scan/edit/encode/reindex skip it here. Read-only by
    design — applying a returned result stays a CLI step."""
    import asyncio

    from personal_historical_archive import handoff

    cfg = _make_config(tmp_path)
    _seed(cfg)
    fns = {t.name: t.fn
           for t in asyncio.run(mcp_server.make_server(cfg).list_tools())}

    assert fns["pha_handoff_status"]() == {"out": [], "count": 0}

    out = tmp_path / "ho"
    res = handoff.export_handoff(cfg, ["collections/testcol"], out,
                                 worker="studio", verbose=False)

    got = fns["pha_handoff_status"]()
    assert got["count"] == 1
    lease = got["out"][0]
    assert lease["handoff_id"] == res["handoff_id"]
    assert lease["worker"] == "studio"
    assert lease["age_s"] >= 0
    assert [d["relpath"] for d in lease["documents"]] == ["collections/testcol/doc.pdf"]

    # read-only: the lease is untouched and still open
    assert [l.handoff_id for l in handoff.active_leases(cfg)] == [res["handoff_id"]]


def test_pha_records_browses_and_filters(tmp_path):
    """`pha_records` is the MCP browse surface: no query, parsed data, filters."""
    cfg = _make_config(tmp_path)
    seed = _seed(cfg)
    conn = db.connect(cfg.db_path)
    try:
        db.add_record(conn, seed["doc1"], "letters", "letter", json.dumps({
            "kind": "letter", "text": "carta", "from": "Xavier",
            "place": "Malaca", "page_start": 1}))
        db.add_record(conn, seed["doc1"], "letters", "report", json.dumps({
            "kind": "report", "text": "relatorio", "place": "Goa",
            "page_start": 2}))
        db.add_record(conn, seed["doc2"], "person", "person", json.dumps({
            "kind": "person", "text": "Xavier"}))
        conn.commit()
    finally:
        conn.close()

    import asyncio
    mcp = mcp_server.make_server(cfg)
    fns = {t.name: t.fn for t in asyncio.run(mcp.list_tools())}
    assert "pha_records" in fns

    allr = fns["pha_records"]()
    assert allr["total"] == 3 and len(allr["records"]) == 3
    assert isinstance(allr["records"][0]["data"], dict)
    assert allr["records"][0]["page_no"] == 1

    assert fns["pha_records"](encoder="letters")["total"] == 2
    assert fns["pha_records"](kind="report")["total"] == 1
    assert fns["pha_records"](field="place=Malaca")["total"] == 1
    assert fns["pha_records"](field="place=malaca")["total"] == 0
    assert fns["pha_records"](field="place=malaca", ignore_case=True)["total"] == 1
    assert fns["pha_records"](document_id=seed["doc2"])["total"] == 1
    assert fns["pha_records"](page=1)["total"] == 1
    assert fns["pha_records"](page=2)["total"] == 1
    assert fns["pha_records"](page=999)["total"] == 0

    page = fns["pha_records"](limit=1, offset=2)
    assert page["total"] == 3 and page["limit"] == 1 and len(page["records"]) == 1

    assert "error" in fns["pha_records"](field="place")
    assert "error" in fns["pha_records"](document_id=999)


def test_pha_search_indexes_notes_even_for_a_pages_only_query(tmp_path):
    """The notes refresh is not tied to `source` any more.

    It used to run only when the query itself read notes, so an agent that
    always searched pages (or one collection) never indexed a note at all: the
    note was written, the DB stayed stale, and the next question did not find
    it. A query is a moment when the archive is used, whatever it reads.
    """
    cfg = _make_config(tmp_path)
    cfg.ensure_dirs()
    (cfg.notes / "fresh.md").write_text(
        "---\ntitle: Fresh\n---\n\nA conclusion written just now.\n",
        encoding="utf-8")
    search_fn = _tools(mcp_server.make_server(cfg))["pha_search"]

    res = search_fn(query="Fresh", mode="keyword", source="pages")
    assert "1 note(s) indexed" in (res["note"] or "")

    conn = db.connect(cfg.db_path)
    try:
        assert [r["name"] for r in db.all_notes(conn)] == ["fresh"]
    finally:
        conn.close()
