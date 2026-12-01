"""`pha handoff` — the two-machine round trip, exercised on one machine.

The transport is a directory, so both "machines" are two archives in one
`tmp_path`; that is the same code path a LAN pair uses. The properties under
test are the ones the design argues for: content identity, resume-not-skip,
human work wins, and a lease the pipeline honours.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from personal_historical_archive import db as _db
from personal_historical_archive import handoff, ingest, locks
from personal_historical_archive.config import Config
from personal_historical_archive.ingest import (
    _raw_sha,
    sha256_of,
    write_document_pages,
    write_edited_pages,
)


def _cfg(tmp_path: Path, name: str) -> Config:
    root = tmp_path / name
    root.mkdir()
    (root / "config.yaml").write_text(
        f"paths:\n  archive_dir: {root / 'arc'}\n"
        "  dropbox: dropbox\n  library: library\n  renders: renders\n"
        "  palaeographers: palaeographers\n  editors: editors\n  encoders: encoders\n"
        "  prompts: prompts\n  db: archive.db\n"
    )
    cfg = Config.load(root)
    cfg.ensure_dirs()
    return cfg


def _document(cfg: Config, *, pages: int = 3, done: int = 1, reviewed: int = 0,
             pal_model: str | None = None):
    """A partially processed document: `done` real pages, the rest stubs."""
    collection = "collections/DI"
    col = cfg.dropbox / collection
    col.mkdir(parents=True, exist_ok=True)
    src = col / "vol04.pdf"
    src.write_bytes(b"%PDF-1.4 vol04")
    conn = _db.connect(cfg.db_path)
    doc_id = _db.add_document(
        conn, filename="vol04.pdf", path=str(src), sha256=sha256_of(src),
        size_bytes=src.stat().st_size, mtime=src.stat().st_mtime, kind="pdf",
        now=time.time(), dir_path=collection, palaeographer="ocr", editor="e1",
        palaeographer_model=pal_model,
    )
    pids = []
    for pno in range(1, pages + 1):
        pid = _db.add_page(conn, doc_id, pno)
        pids.append(pid)
        if pno <= done:
            _db.set_page_result(conn, pid, raw_text=f"PAGE {pno} machine text")
    for pid in pids[:reviewed]:
        _db.mark_page_reviewed(conn, pid, "PAGE 1 human text")
    _db.update_document(conn, doc_id, page_count=pages)
    _db.set_document_status(conn, doc_id, "done" if done >= pages else "processing")
    conn.commit()
    write_document_pages(cfg, conn, doc_id)
    conn.close()
    return doc_id, pids


def _pages(cfg: Config, doc_id: int):
    conn = _db.connect(cfg.db_path)
    try:
        return {
            r["page_no"]: r
            for r in conn.execute(
                "SELECT page_no, raw_text, status, reviewed_at FROM pages "
                "WHERE document_id = ? ORDER BY page_no", (doc_id,),
            )
        }
    finally:
        conn.close()


def _worker_finish(cfg: Config, handoff_dir: Path, pages: list[int]):
    """Finish `pages` in the worker archive, as a real run would."""
    hid = handoff.read_manifest(handoff_dir)["handoff_id"]
    conn = _db.connect(cfg.db_path)
    try:
        doc_id = int(conn.execute("SELECT id FROM documents").fetchone()["id"])
        for pno in pages:
            pid = conn.execute(
                "SELECT id FROM pages WHERE document_id=? AND page_no=?", (doc_id, pno)
            ).fetchone()["id"]
            text = f"PAGE {pno} from the worker"
            _db.set_page_result(conn, pid, raw_text=text)
            _db.set_page_edit(conn, pid, "e1", text=text.upper(), raw_sha=_raw_sha(text))
        _db.set_document_status(conn, doc_id, "done")
        conn.commit()
    finally:
        conn.close()
    return hid


# ------------------------------------------------------------------ stub safety

def test_payload_carries_no_stub_and_import_resumes(tmp_path, monkeypatch):
    """A hand-out must not hand over placeholders, and must leave the worker
    able to finish the document (R2/R3)."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    _document(a, pages=3, done=1)

    out = tmp_path / "ho"
    res = handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
    assert res["stubs_dropped"] == 2, "the two un-extracted pages must be left behind"
    carried = list((out / "library").rglob("*.md"))
    assert len(carried) == 1, f"only the real page travels, got {carried}"
    assert "*waiting*" not in carried[0].read_text(encoding="utf-8")

    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)
    pages = _pages(b, 1)
    assert pages[1]["raw_text"] == "PAGE 1 machine text"
    assert pages[2]["raw_text"] in (None, "")
    assert pages[3]["raw_text"] in (None, "")
    conn = _db.connect(b.db_path)
    try:
        doc = conn.execute("SELECT status, page_count FROM documents").fetchone()
    finally:
        conn.close()
    assert doc["status"] == "processing", "the worker must resume, not treat it as done"
    assert doc["page_count"] == 3


def test_manifest_signature_honours_a_per_document_sidecar(tmp_path, monkeypatch):
    """The recorded config signature must resolve the SAME stages a scan does:
    a per-document `<stem>.pha.yaml` `editor: null` wins over the collection
    `pha.yaml`. Computing it without the stem recorded the collection's editor,
    so `fetch` would misjudge staleness (R9)."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    _document(a, pages=2, done=2)
    col = a.dropbox / "collections/DI"
    (col / "pha.yaml").write_text(
        "editor:\n  rules: colled\n  model: m-coll\n", encoding="utf-8"
    )
    (col / "vol04.pha.yaml").write_text("editor: null\n", encoding="utf-8")

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
    manifest = json.loads((out / "handoff.json").read_text(encoding="utf-8"))
    sig = manifest["documents"][0]["config_signature"]
    assert "|ed=" not in sig, f"per-document `editor: null` ignored: {sig}"
    assert "colled" not in sig, sig


# ------------------------------------------------------ definition adoption (R8)

def _filter_def(cfg: Config, name: str, tag: str) -> Path:
    """Write a minimal filter whose content is tagged, so identity is visible."""
    d = cfg.filters_dir / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "filter.py").write_text(
        f"def run(value, ctx):\n    return value + '-{tag}'\n", encoding="utf-8")
    (d / "filter.md").write_text(
        f"---\nname: {name}\nreturns: text\n---\n{tag}\n", encoding="utf-8")
    return d


def _owner_with_filter(tmp_path, tag: str = "OWNER"):
    """An owner archive whose collection sidecar names the `hyphen` filter."""
    a = _cfg(tmp_path, "projA")
    _filter_def(a, "hyphen", tag)
    col = a.dropbox / "collections" / "DI"
    col.mkdir(parents=True, exist_ok=True)
    (col / "pha.yaml").write_text(
        "palaeographer:\n  rules: p1\n  model: m1\n  post:\n    - hyphen\n",
        encoding="utf-8")
    _document(a, pages=2, done=2)
    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
    return a, out


def test_import_adopts_the_handouts_differing_definition(tmp_path, monkeypatch):
    """A hand-out is authoritative for the CONFIG as well as the documents: a
    worker's own older filter must not win silently. That silent win is exactly
    what made the returned pages carry a different filter signature and get
    re-extracted on arrival."""
    monkeypatch.chdir(tmp_path)
    a, out = _owner_with_filter(tmp_path)
    assert (out / "defs/filters/hyphen/filter.py").is_file()

    b = _cfg(tmp_path, "projB")
    bd = _filter_def(b, "hyphen", "WORKER")

    res = handoff.import_handoff(b, out, verbose=False)
    assert "-OWNER" in (bd / "filter.py").read_text(), \
        "the hand-out's differing filter must be adopted"
    assert res["installed_defs"]["replaced"].get("filters") == ["hyphen"]
    assert (b.filters_dir / "hyphen/filter.py").read_text() == \
        (a.filters_dir / "hyphen/filter.py").read_text()


def test_import_keep_defs_keeps_the_workers_definition(tmp_path, monkeypatch):
    """`--keep-defs` opts out: the worker's copy is kept and reported."""
    monkeypatch.chdir(tmp_path)
    _, out = _owner_with_filter(tmp_path)
    b = _cfg(tmp_path, "projB")
    bd = _filter_def(b, "hyphen", "WORKER")

    res = handoff.import_handoff(b, out, verbose=False, keep_defs=True)
    assert "-WORKER" in (bd / "filter.py").read_text()
    assert res["installed_defs"]["conflicts"].get("filters") == ["hyphen"]


def test_fetch_reports_stale_when_the_worker_used_a_different_definition(
        tmp_path, monkeypatch):
    """`fetch` records the WORKER's signature, so pages a worker produced under
    a different filter are reported stale (R9) instead of applied silently."""
    monkeypatch.chdir(tmp_path)
    a, out = _owner_with_filter(tmp_path)

    b = _cfg(tmp_path, "projB")
    _filter_def(b, "hyphen", "WORKER")
    handoff.import_handoff(b, out, verbose=False, keep_defs=True)

    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)
    # the result carries the signature that actually produced the pages
    result = json.loads((back / "handoff-result.json").read_text(encoding="utf-8"))
    assert "hyphen" in result["documents"][0]["config_signature"]

    applied = handoff.apply_result(a, back, verbose=False)
    assert applied["stale"], \
        "a worker that resolved a different filter must be reported stale"
    assert applied["stale"][0].endswith("vol04.pdf")


# --------------------------------------------------------------- cold start

def _write_pdf(path: Path, pages: int = 1) -> None:
    """A real (tiny) PDF, so the registration can read a true page count."""
    import pymupdf
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page()
    doc.save(str(path))
    doc.close()


def test_export_registers_a_brand_new_document(tmp_path, monkeypatch):
    """COLD START: a document with no archive record can be handed out.

    The export registers it first — identity, resolved stages, real page count,
    `processing` with no pages, and no render/transcription — so the payload
    carries it and the lease can protect it from a local scan."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    col = a.dropbox / "collections" / "DI"
    col.mkdir(parents=True, exist_ok=True)
    src = col / "newvol.pdf"
    _write_pdf(src, pages=2)

    conn = _db.connect(a.db_path)
    assert _db.get_document_by_path(conn, str(src)) is None, "must start unregistered"
    conn.close()

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)

    assert (out / "dropbox/collections/DI/newvol.pdf").is_file()
    d = json.loads((out / "handoff.json").read_text(encoding="utf-8"))["documents"][0]
    assert d["page_count"] == 2
    assert d["pages_done"] == []
    assert d["sha256"]

    conn = _db.connect(a.db_path)
    try:
        row = _db.get_document_by_path(conn, str(src))
    finally:
        conn.close()
    assert row is not None and row["status"] == "processing"
    assert row["page_count"] == 2
    # registered + leased: a local scan now sees it as out on hand-over
    assert handoff.active_leases(a)


def test_bundle_alone_still_skips_unregistered_documents(tmp_path, monkeypatch):
    """The cold start is hand-off-only: `pha bundle` keeps its contract of
    moving finished results, never raw unscanned files."""
    monkeypatch.chdir(tmp_path)
    from personal_historical_archive.bundle import export_bundle

    a = _cfg(tmp_path, "projA")
    col = a.dropbox / "collections" / "DI"
    col.mkdir(parents=True, exist_ok=True)
    _write_pdf(col / "raw.pdf", pages=1)

    res = export_bundle(a, ["collections/DI"], tmp_path / "bnd", verbose=False)
    assert res["documents"] == 0
    assert not (tmp_path / "bnd" / "dropbox/collections/DI/raw.pdf").exists()


# ------------------------------------------------------------- inbox targets

def test_handoff_out_moves_a_named_inbox_entry_then_hands_out(tmp_path, monkeypatch):
    """`inbox/<rel>` is relocated into the mirrored dropbox path and the
    hand-out then runs normally (cold-start registration included)."""
    from personal_historical_archive.cli import _handoff_inbox_targets

    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    held = a.inbox / "collections" / "DI" / "held.pdf"
    held.parent.mkdir(parents=True, exist_ok=True)
    _write_pdf(held, pages=2)

    targets = _handoff_inbox_targets(a, ["inbox/collections/DI/held.pdf"])
    assert targets == ["collections/DI/held.pdf"]
    moved = a.dropbox / "collections" / "DI" / "held.pdf"
    assert moved.is_file()
    assert not held.exists(), "the inbox entry must MOVE, not copy"

    out = tmp_path / "ho"
    handoff.export_handoff(a, targets, out, verbose=False)
    assert (out / "dropbox/collections/DI/held.pdf").is_file()
    conn = _db.connect(a.db_path)
    try:
        row = _db.get_document_by_path(conn, str(moved))
    finally:
        conn.close()
    assert row is not None and row["page_count"] == 2


def test_handoff_out_refuses_the_whole_inbox(tmp_path, monkeypatch):
    """`handoff out` must never relocate the whole inbox — only named entries."""
    from personal_historical_archive.cli import _handoff_inbox_targets

    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    with pytest.raises(handoff.HandoffError):
        _handoff_inbox_targets(a, ["inbox"])


def test_handoff_out_refuses_an_inbox_collision(tmp_path, monkeypatch):
    """Moving must not silently overwrite a file already in the dropbox."""
    from personal_historical_archive.cli import _handoff_inbox_targets

    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    held = a.inbox / "collections" / "DI" / "held.pdf"
    held.parent.mkdir(parents=True, exist_ok=True)
    _write_pdf(held, pages=1)
    (a.dropbox / "collections" / "DI").mkdir(parents=True, exist_ok=True)
    _write_pdf(a.dropbox / "collections" / "DI" / "held.pdf", pages=3)

    with pytest.raises(handoff.HandoffError):
        _handoff_inbox_targets(a, ["inbox/collections/DI/held.pdf"])
    assert held.exists(), "a refused move must leave the inbox entry in place"

    # --force-inbox replaces the dropbox copy
    moved = _handoff_inbox_targets(a, ["inbox/collections/DI/held.pdf"], force=True)
    assert moved == ["collections/DI/held.pdf"]
    assert not held.exists()


# ------------------------------------------------------------------- round trip

def test_round_trip_applies_in_place_and_keeps_human_work(tmp_path, monkeypatch):
    """Same id, the worker's text applied, a local human correction untouched
    (R1/R4/R5/R6)."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    doc_id, pids = _document(a, pages=3, done=1, reviewed=1)

    out = tmp_path / "ho"
    res = handoff.export_handoff(a, ["collections/DI"], out, worker="studio", verbose=False)
    hid = res["handoff_id"]

    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)
    _worker_finish(b, out, [2, 3])

    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)
    applied = handoff.apply_result(a, back, verbose=False)

    pages = _pages(a, doc_id)
    assert pages[1]["raw_text"] == "PAGE 1 human text"
    assert pages[1]["reviewed_at"] is not None, "local human work survives"
    assert pages[2]["raw_text"] == "PAGE 2 from the worker"
    assert pages[3]["raw_text"] == "PAGE 3 from the worker"
    assert pages[2]["reviewed_at"] is None, "machine work is not 'reviewed' (R6)"

    conn = _db.connect(a.db_path)
    try:
        docs = conn.execute("SELECT id, status FROM documents").fetchall()
        assert len(docs) == 1, "the result updates in place, never adds a document"
        assert int(docs[0]["id"]) == doc_id
        assert docs[0]["status"] == "done"
        edit = conn.execute(
            "SELECT text FROM page_edits WHERE page_id=?", (pids[1],)
        ).fetchone()
        assert edit["text"] == "PAGE 2 FROM THE WORKER"
    finally:
        conn.close()
    assert applied["counts"]["conflict"] == 0
    assert handoff.read_lease(a, hid).state == handoff.STATE_APPLIED
    assert handoff.active_leases(a) == []


def test_fetch_adopts_the_workers_page_count(tmp_path, monkeypatch):
    """An owner row registered but never rendered (`page_count` NULL — handed
    out unscanned, or a scan interrupted after registration) gets the worker's
    count at fetch, so status and library front matter agree with the pages."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    doc_id, _ = _document(a, pages=3, done=1)

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)
    _worker_finish(b, out, [2, 3])
    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)

    conn = _db.connect(a.db_path)
    conn.execute("UPDATE documents SET page_count=NULL WHERE id=?", (doc_id,))
    conn.commit()
    conn.close()

    handoff.apply_result(a, back, verbose=False)

    conn = _db.connect(a.db_path)
    try:
        row = _db.get_document(conn, doc_id)
    finally:
        conn.close()
    assert row["page_count"] == 3


# ------------------------------------------------------------------- conflicts

def test_conflicting_human_readings_are_reported_not_resolved(tmp_path, monkeypatch):
    """Reviewed on both sides with different text: local wins, and it is
    reported (R5)."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    doc_id, _ = _document(a, pages=2, done=2, reviewed=1)

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)

    conn = _db.connect(b.db_path)
    try:
        bdoc = int(conn.execute("SELECT id FROM documents").fetchone()["id"])
        pid = conn.execute(
            "SELECT id FROM pages WHERE document_id=? AND page_no=1", (bdoc,)
        ).fetchone()["id"]
        _db.mark_page_reviewed(conn, pid, "PAGE 1 the worker's reading")
        conn.commit()
    finally:
        conn.close()

    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)
    handoff.apply_result(a, back, verbose=False)
    page = _pages(a, doc_id)[1]
    assert page["raw_text"] == "PAGE 1 human text", "the local human reading wins"
    assert page["reviewed_at"] is not None


# -------------------------------------------------------------- edit provenance

def test_edit_from_a_different_reading_is_dropped(tmp_path, monkeypatch):
    """An edit whose `raw_sha` does not match the applied raw is meaningless."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    _document(a, pages=1, done=1)

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)

    conn = _db.connect(b.db_path)
    try:
        bdoc = int(conn.execute("SELECT id FROM documents").fetchone()["id"])
        pid = conn.execute("SELECT id FROM pages WHERE document_id=?", (bdoc,)).fetchone()["id"]
        _db.set_page_edit(conn, pid, "e1", text="EDIT OF A DIFFERENT READING",
                          raw_sha=_raw_sha("something else entirely"))
        conn.commit()
    finally:
        conn.close()

    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)
    handoff.apply_result(a, back, verbose=False)
    conn = _db.connect(a.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) n FROM page_edits").fetchone()["n"] == 0
    finally:
        conn.close()


# --------------------------------------------------------------------- the lease

def test_lease_blocks_a_second_handout_and_can_be_released(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    _document(a, pages=2, done=1)

    out = tmp_path / "ho"
    res = handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
    hid = res["handoff_id"]

    with pytest.raises(handoff.HandoffError) as e:
        handoff.export_handoff(a, ["collections/DI"], tmp_path / "ho2", verbose=False)
    assert "already out" in str(e.value)

    assert [l.handoff_id for l in handoff.active_leases(a)] == [hid]
    assert "collections/DI/vol04.pdf" in "\n".join(handoff.status_lines(a))

    handoff.release(a, hid, handoff.STATE_CANCELLED)
    assert handoff.active_leases(a) == []
    res2 = handoff.export_handoff(a, ["collections/DI"], tmp_path / "ho3", verbose=False)
    assert res2["handoff_id"] != hid


def test_fetch_refuses_a_result_with_no_lease_here(tmp_path, monkeypatch):
    """A stray result must not be applied to the wrong document set."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    _document(a, pages=1, done=1)
    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)
    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)

    for lease in handoff.active_leases(a):
        handoff.release(a, lease.handoff_id, handoff.STATE_CANCELLED)
    with pytest.raises(handoff.HandoffError) as e:
        handoff.apply_result(a, back, verbose=False)
    # the lease exists but is no longer open, so the result must still be refused
    assert "already cancelled" in str(e.value)


def test_fetch_applies_without_the_embed_lock_and_embeds_only_with_index(
        tmp_path, monkeypatch):
    """G3 — applying a finished hand-over must not need the embedding server.

    `fetch` used to take the embedding lock because it folded a re-index into the
    apply, so a running scan refused it and the owner had to stop the scan (or
    defer the fetch). Applying only merges rows, rewrites the library files and
    rebuilds missing renders — no model — so it is lock-free now, and it names
    the documents to re-index; `--index` opts into embedding, and THAT path takes
    the lock (refusing, naming the holder, and leaving the lease open to retry).
    """
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    _document(a, pages=1, done=1)
    b = _cfg(tmp_path, "projB")

    def cycle(tag: str):
        out = tmp_path / f"ho-{tag}"
        handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
        handoff.import_handoff(b, out, verbose=False)
        back = tmp_path / f"ho-{tag}-back"
        handoff.build_result(b, out, back, verbose=False)
        return back, handoff.read_result(back)["handoff_id"]

    # another live job holds the embedding server
    monkeypatch.setattr(locks, "_pid_alive", lambda pid: True)
    planted = locks._slot_path(locks.embed_key(a), 1)
    planted.parent.mkdir(parents=True, exist_ok=True)
    planted.write_text("999999 pha scan", encoding="utf-8")

    # 1. the DEFAULT apply does not touch the embedding server at all
    back, _hid = cycle("one")
    res = handoff.apply_result(a, back, verbose=False)
    assert res["indexed"] is False
    assert res["index_doc_ids"], "it must name the documents to re-index"
    assert handoff.active_leases(a) == [], "the apply completed despite the busy server"

    # 2. `--index` does need it: refused, holder named, lease left open to retry
    back2, hid2 = cycle("two")
    with pytest.raises(handoff.HandoffError) as e:
        handoff.apply_result(a, back2, verbose=False, index=True)
    assert "busy" in str(e.value)
    assert "pha scan" in str(e.value)          # names the job holding the server
    assert [l.handoff_id for l in handoff.active_leases(a)] == [hid2], \
        "a refused fetch must not consume the lease"

    # a dry run touches nothing, so a busy embed server is not its problem
    assert handoff.apply_result(a, back2, verbose=False, dry_run=True)["dry_run"] is True

    planted.unlink()
    res = handoff.apply_result(a, back2, verbose=False, index=True)
    assert res["indexed"] is True and res["index_doc_ids"] == []
    assert handoff.active_leases(a) == []
    # and the lock it took is released, not leaked
    assert not locks._slot_path(locks.embed_key(a), 1).exists()


# -------------------------------------------------------------------- dry runs

def test_import_dry_run_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    _document(a, pages=2, done=1)
    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)

    b = _cfg(tmp_path, "projB")
    res = handoff.import_handoff(b, out, verbose=False, dry_run=True)
    assert res["dry_run"] is True
    conn = _db.connect(b.db_path)
    try:
        assert conn.execute("SELECT COUNT(*) n FROM documents").fetchone()["n"] == 0
        assert not list(b.library.rglob("*.md"))
    finally:
        conn.close()


def test_back_dry_run_reports_counts_and_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    _document(a, pages=3, done=1)
    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)

    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)
    doc_id, pids = None, None
    conn = _db.connect(b.db_path)
    try:
        row = conn.execute("SELECT id FROM documents").fetchone()
        doc_id = int(row["id"])
        # the worker finishes the two pages A had not done
        for pno in (2, 3):
            pid = conn.execute(
                "SELECT id FROM pages WHERE document_id = ? AND page_no = ?",
                (doc_id, pno),
            ).fetchone()["id"]
            _db.set_page_result(conn, int(pid), raw_text=f"PAGE {pno} worker text")
        conn.commit()
    finally:
        conn.close()

    back = tmp_path / "ho-back"
    res = handoff.build_result(b, out, back, verbose=False, dry_run=True)
    assert res["dry_run"] is True
    assert res["counts"]["pages_done"] == 3
    assert not back.exists(), "a dry run must not create the result directory"
    assert not (back / handoff.RESULT_NAME).exists()

    # …and the real run produces exactly what the dry run predicted
    handoff.build_result(b, out, back, verbose=False)
    real = handoff.read_result(back)
    assert real["counts"] == res["counts"]
    assert real["handoff_id"] == res["handoff_id"]


def test_fetch_dry_run_leaves_the_owner_untouched(tmp_path, monkeypatch):
    """`fetch --dry-run` must report the merge without performing it."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    a_doc, _ = _document(a, pages=3, done=1)

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)

    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)
    conn = _db.connect(b.db_path)
    try:
        wid = int(conn.execute("SELECT id FROM documents").fetchone()["id"])
        for pno in (2, 3):
            pid = conn.execute(
                "SELECT id FROM pages WHERE document_id = ? AND page_no = ?",
                (wid, pno),
            ).fetchone()["id"]
            _db.set_page_result(conn, int(pid), raw_text=f"PAGE {pno} worker text")
        conn.commit()
    finally:
        conn.close()
    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)

    before = _pages(a, a_doc)
    res = handoff.apply_result(a, back, verbose=False, dry_run=True)
    assert res["dry_run"] is True
    # pages 2 and 3 carry new text; page 1 comes back identical (the worker was
    # handed the finished page) and still counts as adopting the worker's row
    assert res["counts"][handoff.TOOK_WORKER] == 3
    assert res["counts"][handoff.KEPT_LOCAL] == 0
    assert res["counts"][handoff.CONFLICT] == 0

    after = _pages(a, a_doc)
    assert {p: (r["raw_text"], r["status"]) for p, r in after.items()} == \
           {p: (r["raw_text"], r["status"]) for p, r in before.items()}, \
        "dry run changed the archive"
    # the lease is still open, so the real apply is still possible
    assert [l.handoff_id for l in handoff.active_leases(a)] == [res["handoff_id"]]

    real = handoff.apply_result(a, back, verbose=False)
    assert _pages(a, a_doc)[2]["raw_text"] == "PAGE 2 worker text"
    assert handoff.active_leases(a) == []
    # a dry run is only useful if it predicts the real run
    assert real["counts"] == res["counts"]
    assert real["conflicts"] == res["conflicts"] == []


def test_conflict_is_named_not_just_counted(tmp_path, monkeypatch):
    """Both sides corrected the same page differently: local wins, and the
    report says WHICH page — a bare count cannot be acted on."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    a_doc, pids = _document(a, pages=2, done=2)

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)

    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)
    # the worker's human corrects page 1 (a different reading)
    conn = _db.connect(b.db_path)
    try:
        wid = int(conn.execute("SELECT id FROM documents").fetchone()["id"])
        wpid = int(conn.execute(
            "SELECT id FROM pages WHERE document_id = ? AND page_no = 1", (wid,)
        ).fetchone()["id"])
        _db.mark_page_reviewed(conn, wpid, "PAGE 1 WORKER human reading")
        conn.commit()
    finally:
        conn.close()
    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)

    # …and so does the owner's, differently
    conn = _db.connect(a.db_path)
    try:
        _db.mark_page_reviewed(conn, pids[0], "PAGE 1 OWNER human reading")
        conn.commit()
    finally:
        conn.close()

    # the dry run predicts it, naming the page
    dry = handoff.apply_result(a, back, verbose=False, dry_run=True)
    assert dry["counts"][handoff.CONFLICT] == 1
    assert dry["conflicts"] == [{"relpath": "collections/DI/vol04.pdf", "page": 1}]

    res = handoff.apply_result(a, back, verbose=False)
    assert res["conflicts"] == [{"relpath": "collections/DI/vol04.pdf", "page": 1}]
    assert res["counts"][handoff.CONFLICT] == 1
    # the owner's own reading survives, and is still marked reviewed
    p1 = _pages(a, a_doc)[1]
    assert p1["raw_text"] == "PAGE 1 OWNER human reading"
    assert p1["reviewed_at"]


# ------------------------------------------- a page with no text: answer or absence?
#
# `build_result` exports EVERY page of the worker's document (`SELECT * FROM
# pages`, no status filter), so two very different things reach the merge looking
# identical — both with `raw_text` empty:
#
#   * the worker READ the page and found nothing (status `done`), and
#   * the worker NEVER read it (status `pending`: a stalled or interrupted pass).
#
# They must not be treated alike. Left alike, the document can never reach
# `done` and `pha reindex` skips it for ever (the reported bug); treated alike
# the other way, a page nobody transcribed is recorded as transcribed, which on
# a historical archive fabricates a reading. `status` is what separates them.

def _worker_read_blank(cfg: Config, handoff_dir: Path, pages: list[int]):
    """The worker read these pages and found NOTHING on them."""
    conn = _db.connect(cfg.db_path)
    try:
        doc_id = int(conn.execute("SELECT id FROM documents").fetchone()["id"])
        for pno in pages:
            pid = conn.execute(
                "SELECT id FROM pages WHERE document_id=? AND page_no=?", (doc_id, pno)
            ).fetchone()["id"]
            _db.set_page_result(conn, pid, raw_text="")
        _db.set_document_status(conn, doc_id, "done")
        conn.commit()
    finally:
        conn.close()


def _local_row(**kw):
    row = {"id": 1, "raw_text": None, "reviewed_at": None}
    row.update(kw)
    return row


def test_decide_merge_reads_status_to_tell_blank_from_never_read():
    """The pure rule, by case. Both inputs have empty `raw_text`."""
    conn = None
    blank = {"page_no": 1, "status": "done", "raw_text": ""}
    unread = {"page_no": 1, "status": "pending", "raw_text": ""}

    # nothing here yet: the worker's status decides answer vs unfinished work
    assert handoff._decide_merge(conn, _local_row(), blank)[0] == handoff.BLANK
    assert handoff._decide_merge(conn, _local_row(), unread)[0] == handoff.UNREAD
    # a page this archive already holds is never wiped by a blank
    assert handoff._decide_merge(
        conn, _local_row(raw_text="OLD READING"), blank)[0] == handoff.KEPT_LOCAL
    # a human reading outranks any machine answer, blank or not
    assert handoff._decide_merge(
        conn, _local_row(raw_text="HUMAN", reviewed_at=1.0), blank)[0] == handoff.KEPT_LOCAL
    assert handoff._decide_merge(
        conn, _local_row(raw_text="HUMAN", reviewed_at=1.0), unread)[0] == handoff.KEPT_LOCAL
    # text is still text
    assert handoff._decide_merge(
        conn, _local_row(), {"page_no": 1, "status": "done", "raw_text": "T"})[0] \
        == handoff.TOOK_WORKER


def test_a_page_the_worker_read_and_found_blank_is_resolved(tmp_path, monkeypatch):
    """The reported bug: 32 blank pages came back, stayed `pending`, so the
    document never reached `done` and `pha reindex` skipped it silently."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    doc_id, _ = _document(a, pages=2, done=1)      # page 2 not extracted here

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)
    _worker_read_blank(b, out, [2])                # read; nothing on the page

    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)
    applied = handoff.apply_result(a, back, verbose=False)

    pages = _pages(a, doc_id)
    assert pages[2]["status"] == "done", "a blank page must be resolved, not left pending"
    assert (pages[2]["raw_text"] or "") == ""
    conn = _db.connect(a.db_path)
    try:
        status = conn.execute(
            "SELECT status FROM documents WHERE id=?", (doc_id,)).fetchone()["status"]
    finally:
        conn.close()
    assert status == "done", "the page count must be able to close"
    assert applied["counts"][handoff.BLANK] == 1
    assert applied["counts"][handoff.UNREAD] == 0
    assert applied["documents"][0]["open_pages"] == 0


def test_a_page_the_worker_never_read_is_not_recorded_as_transcribed(tmp_path, monkeypatch):
    """The same empty payload from a page the worker never got to. Marking this
    `done` would invent a reading for a page nobody transcribed, and hide real
    unfinished work — so it stays pending and the document stays `processing`."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    doc_id, _ = _document(a, pages=2, done=1)

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)
    # deliberately finish nothing: page 2 stays `pending` on the worker, and
    # `build_result` exports it anyway

    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)
    applied = handoff.apply_result(a, back, verbose=False)

    pages = _pages(a, doc_id)
    assert pages[2]["status"] == "pending", "unread work must NOT become a reading"
    assert (pages[2]["raw_text"] or "") == ""
    conn = _db.connect(a.db_path)
    try:
        status = conn.execute(
            "SELECT status FROM documents WHERE id=?", (doc_id,)).fetchone()["status"]
    finally:
        conn.close()
    assert status == "processing", "an unfinished document must say it is unfinished"
    assert applied["counts"][handoff.UNREAD] == 1
    assert applied["counts"][handoff.BLANK] == 0
    # and the report names the finish line rather than implying success
    assert applied["documents"][0]["open_pages"] == 1
    assert applied["documents"][0]["status"] == "processing"


def test_a_blank_never_wipes_a_reading_the_owner_already_has(tmp_path, monkeypatch):
    """Both sides have text for the page and the worker returns blank: keep the
    owner's (a re-read that found nothing is not evidence the text was wrong)."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    doc_id, _ = _document(a, pages=2, done=2)

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)
    _worker_read_blank(b, out, [2])

    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)
    applied = handoff.apply_result(a, back, verbose=False)

    pages = _pages(a, doc_id)
    assert pages[2]["raw_text"] == "PAGE 2 machine text"
    assert applied["counts"][handoff.BLANK] == 0
    assert applied["counts"][handoff.KEPT_LOCAL] == 1


# ------------------------------------ the trip is a folder copy (no ssh, ever)

def test_handoff_out_tells_the_owner_how_to_move_the_payload(tmp_path, monkeypatch, capsys):
    """The one place an owner looks — right after `pha handoff out` — must say
    how the payload reaches the other machine, and must not leave the old
    ssh/remote-login workflow standing.

    That workflow (rsync over ssh, key + address + remote path, twice per
    hand-over) is what `pha handoff` replaces; the printed next step is where a
    reader decides whether this is for them, so it names the easy ways, the
    command to run on the OTHER machine, and the optional hands-off route.
    """
    from types import SimpleNamespace

    from personal_historical_archive import cli

    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    _document(a, pages=2, done=1)

    args = SimpleNamespace(
        handoff_cmd="out", targets=["collections/DI"], out=str(tmp_path / "ho"),
        worker="mac-mini", force=False, force_inbox=False, send=None,
    )
    cli.cmd_handoff(a, args)
    out = capsys.readouterr().out

    assert "no ssh" in out, "the owner must be told plainly that ssh is not involved"
    assert "pha handoff in" in out, "the command to run on the other machine"
    assert "shared folder" in out and "USB" in out, "the easy ways to carry the folder"
    assert "pha handoff out … --send" in out, "the optional hands-off route (Taildrop)"


def test_the_send_hint_names_the_command_for_that_trip():
    """`handoff back` sends with `--send` too — the hint must not tell the
    worker to run `handoff out`."""
    from personal_historical_archive import cli

    assert "pha handoff out" in cli._handoff_send_hint("out")
    assert "pha handoff back" in cli._handoff_send_hint("back")
    for cmd in ("out", "back"):
        assert "no ssh" in cli._handoff_send_hint(cmd)


# ------------------------------------- provenance of the applied reading (#5)

def _stage_def(cfg: Config, kind: str, name: str) -> None:
    """A minimal palaeographer/editor definition, so a sidecar can name it."""
    d = cfg.palaeographers_dir if kind == "palaeographer" else cfg.editors_dir
    (d / f"{name}.md").write_text(
        f"---\nid: {name}\n---\n{kind} rules for {name}\n", encoding="utf-8")


def _model_def(cfg: Config, name: str, model: str = "qwen3-vl-8b") -> None:
    """A model interface the sidecar can name (`models/<id>.md`)."""
    (cfg.models_dir / f"{name}.md").write_text(
        f"---\ndescription: test interface\nbase_url: http://127.0.0.1:1234/v1\n"
        f"model: {model}\n---\n", encoding="utf-8")


def _reload(cfg: Config) -> Config:
    """Definitions are read at load time; re-read the archive after writing one."""
    return Config.load(cfg.root)


def _sidecar(cfg: Config, text: str) -> None:
    (cfg.dropbox / "collections/DI/vol04.pha.yaml").write_text(text, encoding="utf-8")


def test_hand_out_ships_the_sidecar_selected_definitions(
        tmp_path, monkeypatch, capsys):
    """The payload carries the sidecar's rules files, not only the row's.

    Changing a sidecar does not re-read anything, so the row still names the
    reader that produced the current text. It is the sidecar that says what the
    worker will run — and shipping the row's file instead left the worker with a
    sidecar naming a definition it did not have (issue #5, part B).
    """
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    _stage_def(a, "palaeographer", "ocr")
    _stage_def(a, "palaeographer", "newreader")
    _stage_def(a, "editor", "neweditor")
    _model_def(a, "m-new")
    _model_def(a, "m-ed")
    a = _reload(a)
    _document(a, pages=2, done=2)
    _sidecar(a, "palaeographer:\n  rules: newreader\n  model: m-new\n"
                "editor:\n  rules: neweditor\n  model: m-ed\n")

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)

    assert (out / "defs/palaeographers/newreader.md").is_file(), \
        "the sidecar's palaeographer must travel"
    assert (out / "defs/palaeographers/ocr.md").is_file(), \
        "the reader behind the text already in the payload stays self-describing"
    assert (out / "defs/editors/neweditor.md").is_file(), \
        "the sidecar's editor must travel too"
    manifest = json.loads((out / "handoff.json").read_text(encoding="utf-8"))
    doc = manifest["documents"][0]
    assert doc["palaeographer"] == "ocr", "the manifest describes the text it carries"
    assert doc["stage_palaeographer"] == "newreader"
    assert doc["stage_palaeographer_model"] == "m-new"
    assert doc["stage_editor"] == "neweditor"
    err = capsys.readouterr().err
    assert "different config" in err and "newreader" in err, \
        "the owner must be told the worker will re-read under the sidecar's stages"


def test_fetch_records_the_workers_reader_and_keeps_the_previous_reading(
        tmp_path, monkeypatch):
    """The whole round trip from issue #5.

    The row says `ocr`, the sidecar says `newreader`; the worker reads with
    `newreader` and returns. `fetch` must record `newreader`, file the reading in
    its own variant folder, leave the old one on disk, report no staleness, and
    make the next bulk scan see `unchanged` (no 652-page re-read).
    """
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    _stage_def(a, "palaeographer", "ocr")
    _stage_def(a, "palaeographer", "newreader")
    _model_def(a, "m-new")
    a = _reload(a)
    doc_id, _ = _document(a, pages=2, done=2, pal_model="liteparse-embedded-eng")
    _sidecar(a, "palaeographer:\n  rules: newreader\n  model: m-new\n")

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)

    # ---- the worker: a full re-read under the sidecar's reader
    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)
    conn = _db.connect(b.db_path)
    try:
        wdoc = conn.execute("SELECT * FROM documents").fetchone()
        for p in _db.get_pages(conn, int(wdoc["id"])):
            text = f"NEWREADER PAGE {p['page_no']}"
            _db.set_page_result(conn, int(p["id"]), raw_text=text)
            _db.set_page_edit(conn, int(p["id"]), "e1", text=text.upper(),
                              raw_sha=_raw_sha(text), editor_model="m-edit")
        _db.update_document(conn, int(wdoc["id"]), palaeographer="newreader",
                            palaeographer_model="m-new", editor="e1",
                            editor_model="m-edit")
        conn.commit()
    finally:
        conn.close()

    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)
    result = json.loads((back / handoff.RESULT_NAME).read_text(encoding="utf-8"))
    rdoc = result["documents"][0]
    assert rdoc["palaeographer"] == "newreader"
    assert rdoc["pages"][0]["palaeographer"] == "newreader", \
        "the per-page provenance must travel"
    assert rdoc["pages"][0]["edits"][0]["editor_model"] == "m-edit"

    applied = handoff.apply_result(a, back, verbose=False)
    assert applied["stale"] == [], \
        "a reading applied under the config that asked for it is not stale"

    conn = _db.connect(a.db_path)
    try:
        doc = _db.get_document(conn, doc_id)
        pages = _db.get_pages(conn, doc_id)
        edit = conn.execute(
            "SELECT editor_model FROM page_edits WHERE page_id = ?",
            (int(pages[0]["id"]),),
        ).fetchone()
    finally:
        conn.close()
    assert (doc["palaeographer"], doc["palaeographer_model"]) == ("newreader", "m-new")
    assert (doc["editor"], doc["editor_model"]) == ("e1", "m-edit")
    assert all(_db.row_get(p, "palaeographer") == "newreader" for p in pages), \
        "every page records the reader that produced it"
    assert edit["editor_model"] == "m-edit"

    lib = a.library / "collections/DI"
    old = [p for p in lib.rglob("transcription-ocr@liteparse-embedded-eng") if p.is_dir()]
    new = [p for p in lib.rglob("transcription-newreader@m-new") if p.is_dir()]
    assert old and new, "the new variant is a NEW folder; the old one is not reused"
    assert "PAGE 1 machine text" in (old[0] / "page-001.md").read_text(encoding="utf-8"), \
        "the replaced reading survives on disk"
    assert "NEWREADER PAGE 1" in (new[0] / "page-001.md").read_text(encoding="utf-8")
    assert [p for p in lib.rglob("edited-e1@m-edit") if p.is_dir()], \
        "the editor's model names its variant folder again"
    assert applied["documents"][0]["provenance_changed"] is True
    assert applied["documents"][0]["previous_reading"].endswith(
        "transcription-ocr@liteparse-embedded-eng")

    # ---- acceptance: a later bulk scan must not re-read the document
    a2 = _reload(a)
    res = ingest.scan_once(a2, object(), a2.get_palaeographer(), verbose=False,
                           path="collections/DI/vol04.pdf")
    assert res["results"][0]["action"] == "skipped"
    assert res["results"][0]["reason"] == "unchanged"


def test_fetch_of_a_mixed_document_keeps_the_row_and_names_the_page(
        tmp_path, monkeypatch):
    """A document with a human page plus a worker re-read is MIXED: the document
    row must not claim the worker's reader, and the page that came back carries
    its own provenance."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    _stage_def(a, "palaeographer", "ocr")
    _stage_def(a, "palaeographer", "newreader")
    a = _reload(a)
    doc_id, _ = _document(a, pages=3, done=3, reviewed=1)
    _sidecar(a, "palaeographer:\n  rules: newreader\n  model: m-new\n")

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)

    conn = _db.connect(b.db_path)
    try:
        wdoc = conn.execute("SELECT * FROM documents").fetchone()
        pid = conn.execute(
            "SELECT id FROM pages WHERE document_id = ? AND page_no = 2",
            (int(wdoc["id"]),),
        ).fetchone()["id"]
        _db.set_page_result(conn, int(pid), raw_text="PAGE 2 re-read on the worker")
        _db.set_page_provenance(conn, int(pid), palaeographer="p3", model="m-p3")
        conn.commit()
    finally:
        conn.close()

    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)
    applied = handoff.apply_result(a, back, verbose=False)

    conn = _db.connect(a.db_path)
    try:
        doc = _db.get_document(conn, doc_id)
        pages = {p["page_no"]: p for p in _db.get_pages(conn, doc_id)}
    finally:
        conn.close()
    assert (doc["palaeographer"], doc["palaeographer_model"]) == \
        ("ocr", None), "a mixed reading keeps the document row"
    assert pages[1]["raw_text"] == "PAGE 1 human text", "the human page wins"
    assert pages[2]["raw_text"] == "PAGE 2 re-read on the worker"
    assert _db.row_get(pages[2], "palaeographer") == "p3", \
        "the re-read page names the reader that produced it"
    assert _db.row_get(pages[2], "palaeographer_model") == "m-p3"
    assert applied["documents"][0]["provenance_changed"] is False


def test_fetch_without_worker_edits_keeps_the_local_edited_variant(
        tmp_path, monkeypatch):
    """A worker that re-read the transcription but ran no editor must not move
    or duplicate the owner's edited variant: its row carries the owner's editor
    without a model, and adopting that pair would write `edited-<ed>` beside the
    real `edited-<ed>@<model>`."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    _stage_def(a, "palaeographer", "ocr")
    _stage_def(a, "palaeographer", "newreader")
    _model_def(a, "m-new")
    a = _reload(a)
    doc_id, pids = _document(a, pages=2, done=2)
    conn = _db.connect(a.db_path)
    try:
        for pid in pids:
            _db.set_page_edit(conn, int(pid), "e1", text="EDITED BY THE OWNER",
                              editor_model="m-owner")
        # a real edit pass records its model on the document row too
        _db.update_document(conn, doc_id, editor="e1", editor_model="m-owner")
        conn.commit()
        write_edited_pages(a, conn, doc_id, "e1", model="m-owner")
    finally:
        conn.close()
    _sidecar(a, "palaeographer:\n  rules: newreader\n  model: m-new\n")

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)

    # the worker re-reads every page, but runs no editor pass
    conn = _db.connect(b.db_path)
    try:
        wdoc = conn.execute("SELECT * FROM documents").fetchone()
        for p in _db.get_pages(conn, int(wdoc["id"])):
            _db.set_page_result(conn, int(p["id"]),
                                raw_text=f"NEWREADER PAGE {p['page_no']}")
        _db.update_document(conn, int(wdoc["id"]), palaeographer="newreader",
                            palaeographer_model="m-new")
        conn.commit()
    finally:
        conn.close()

    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)
    handoff.apply_result(a, back, verbose=False)

    conn = _db.connect(a.db_path)
    try:
        doc = _db.get_document(conn, doc_id)
    finally:
        conn.close()
    assert (doc["palaeographer"], doc["palaeographer_model"]) == ("newreader", "m-new")
    assert (doc["editor"], doc["editor_model"]) == ("e1", "m-owner"), \
        "the editor pair must not be taken from a worker that edited nothing"
    lib = a.library / "collections/DI"
    assert [p.name for p in lib.rglob("edited-*") if p.is_dir()] == \
        ["edited-e1@m-owner"], "one logical edit, one variant folder"


def test_fetch_does_not_take_the_pair_of_an_unfinished_worker_run(
        tmp_path, monkeypatch):
    """A scan that failed before reading (row updated, document not `done`)
    returns the OLD text; adopting its pair would relabel a reading nobody
    made. The result stays stale instead."""
    monkeypatch.chdir(tmp_path)
    a = _cfg(tmp_path, "projA")
    _stage_def(a, "palaeographer", "ocr")
    _stage_def(a, "palaeographer", "newreader")
    _model_def(a, "m-new")
    a = _reload(a)
    doc_id, _ = _document(a, pages=2, done=2, pal_model="liteparse-embedded-eng")
    _sidecar(a, "palaeographer:\n  rules: newreader\n  model: m-new\n")

    out = tmp_path / "ho"
    handoff.export_handoff(a, ["collections/DI"], out, verbose=False)
    b = _cfg(tmp_path, "projB")
    handoff.import_handoff(b, out, verbose=False)

    conn = _db.connect(b.db_path)
    try:
        wdoc = conn.execute("SELECT * FROM documents").fetchone()
        # a scan that updated its row under the new config, then died: no page
        # was re-read (the imported text is still there) and the document is not
        # finished
        _db.update_document(conn, int(wdoc["id"]), palaeographer="newreader",
                            palaeographer_model="m-new")
        _db.set_document_status(conn, int(wdoc["id"]), "processing")
        conn.commit()
    finally:
        conn.close()

    back = tmp_path / "ho-back"
    handoff.build_result(b, out, back, verbose=False)
    applied = handoff.apply_result(a, back, verbose=False)

    conn = _db.connect(a.db_path)
    try:
        doc = _db.get_document(conn, doc_id)
    finally:
        conn.close()
    assert (doc["palaeographer"], doc["palaeographer_model"]) == \
        ("ocr", "liteparse-embedded-eng"), \
        "an unfinished worker run must not relabel the reading"
    assert applied["stale"], "and the config mismatch is still reported"
