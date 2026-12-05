"""The reading copy of the render cache (render_cache.py / render_maintenance.py).

`renders/<sha>/` serves the READER (`pha serve`, the PHA view plugin), not the
palaeographer: a scan re-renders the pages it is about to read at the
collection's `render_dpi`, so the cache may be reduced to a much smaller reading
resolution. These tests pin the three properties that make that safe:

* a reduced page is re-rendered at the model resolution before a model reads it;
* a page already at that resolution is reused, not re-rendered;
* the reduction itself is derived from the page's physical size (`.render.json`
  records points), so a capped 300-dpi image is not mistaken for a small page.
"""
from __future__ import annotations

import json
import time
from pathlib import Path

import pymupdf
import pytest

from personal_historical_archive import cli, db as _db, ingest, render_cache
from personal_historical_archive import render_maintenance as rm
from personal_historical_archive.ingest import sha256_of


# --------------------------------------------------------------------- helpers


def _real_pdf(path: Path, pages: int = 3) -> None:
    doc = pymupdf.open()
    for _ in range(pages):
        doc.new_page()  # A4 portrait: 595 x 842 pt
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(path))
    doc.close()


def _doc(cfg, pages: int = 3, filename: str = "v.pdf") -> int:
    src = cfg.dropbox / "collections" / "COLX" / filename
    _real_pdf(src, pages)
    conn = _db.connect(cfg.db_path)
    try:
        doc_id = _db.add_document(conn, filename=filename, path=str(src),
                                  sha256=sha256_of(src), size_bytes=src.stat().st_size,
                                  mtime=src.stat().st_mtime, kind="pdf", now=time.time(),
                                  dir_path="collections/COLX")
        _db.update_document(conn, doc_id, page_count=pages)
        for n in range(1, pages + 1):
            _db.add_page(conn, doc_id, n)
        conn.commit()
        return doc_id
    finally:
        conn.close()


def _rdir(cfg, doc_id: int) -> Path:
    conn = _db.connect(cfg.db_path)
    try:
        sha = _db.get_document(conn, doc_id)["sha256"]
    finally:
        conn.close()
    return cfg.renders / sha


def _render_full(cfg, doc_id: int, dpi: int = 200) -> None:
    """Render a document's pages at `dpi` and record the state, like a scan."""
    conn = _db.connect(cfg.db_path)
    try:
        doc = _db.get_document(conn, doc_id)
        rdir = cfg.renders / doc["sha256"]
        meta: list[dict] = []
        ingest.render_document(Path(doc["path"]), rdir, dpi, 0, 88, meta=meta)
        state = render_cache.load(rdir)
        for m in meta:
            render_cache.note_page(state, m["page"], m["pt"], m["dpi"], m["px"])
        render_cache.save(rdir, state)
    finally:
        conn.close()


def _doc_row(cfg, doc_id: int):
    conn = _db.connect(cfg.db_path)
    try:
        return _db.get_document(conn, doc_id)
    finally:
        conn.close()


# ----------------------------------------------------------------- pure pieces


def test_state_roundtrip_and_target_math(cfg, tmp_path):
    rdir = tmp_path / "r"
    state = render_cache.load(rdir)
    assert render_cache.doc_state(state, 3, 100) == "unknown"
    render_cache.note_page(state, 1, 842.0, 200, 2339)
    render_cache.save(rdir, state)
    again = render_cache.load(rdir)
    assert render_cache.page_entry(again, 1)["pt"] == 842.0
    assert json.loads((rdir / render_cache.STATE_NAME).read_text())["schema"] == 1

    # A4 at 300 dpi is 3508 px; the 2500-px cap binds.
    assert render_cache.target_px(842.0, 300, 2500) == 2500
    assert render_cache.target_px(842.0, 100, 2500) == 1169
    assert render_cache.target_px(842.0, 100, 0) == 1169


def test_image_size_reads_a_real_jpeg(cfg, tmp_path):
    doc = pymupdf.open()
    doc.new_page()
    pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(1, 1), alpha=False)
    f = tmp_path / "a.jpg"
    f.write_bytes(pix.tobytes("jpeg", jpg_quality=80))
    assert render_cache.image_size(f) == (pix.width, pix.height)
    assert render_cache.image_size(tmp_path / "missing.jpg") is None


def test_needs_render_rules(tmp_path):
    state = render_cache.load(tmp_path)
    img = tmp_path / "p001.jpg"
    assert render_cache.needs_render(state, 1, img, 300, 2500) is True  # missing
    img.write_bytes(b"\xff\xd8\xff\xe0JPEGDATA")
    assert render_cache.needs_render(state, 1, img, 300, 2500) is True  # no record
    render_cache.note_page(state, 1, 842.0, 100, 1169)
    assert render_cache.needs_render(state, 1, img, 300, 2500) is True  # reading copy
    # Already above the target for this setting: reuse, do not re-render.
    render_cache.note_page(state, 2, 842.0, 300, 2339)
    img2 = tmp_path / "p002.jpg"
    img2.write_bytes(b"\xff\xd8\xff\xe0JPEGDATA")
    assert render_cache.needs_render(state, 2, img2, 150, 0) is False


def test_surviving_share_tracks_the_reduction_target():
    """The saving estimate follows the target: a capped A4 barely shrinks at
    200 dpi, a small uncapped page drops about a third."""
    capped = {"pages": {"1": {"pt": 842.0, "dpi": 300, "px": 2500}}}
    assert 0.85 < rm.surviving_share(capped, 200, 2500) < 1.0
    small = {"pages": {"1": {"pt": 456.0, "dpi": 300, "px": 1900}}}
    assert 0.55 < rm.surviving_share(small, 200, 0) < 0.72
    assert rm.surviving_share({"pages": {}}, 200, 0) is None


def test_doc_state_buckets():
    state = {"pages": {"1": {"dpi": 100}, "2": {"dpi": 100}}}
    assert render_cache.doc_state(state, 2, 100) == "reading"
    assert render_cache.doc_state(state, 3, 100) == "partial"
    full = {"pages": {"1": {"dpi": 300}, "2": {"dpi": 300}}}
    assert render_cache.doc_state(full, 2, 100) == "full"
    mixed = {"pages": {"1": {"dpi": 300}, "2": {"dpi": 100}}}
    assert render_cache.doc_state(mixed, 2, 100) == "mixed"
    assert render_cache.doc_state(mixed, 2, 0) == "off"


# ------------------------------------------------------------- the reduction


def test_downscale_document_reduces_and_records(cfg):
    doc_id = _doc(cfg, pages=2)
    _render_full(cfg, doc_id, dpi=200)
    rdir = _rdir(cfg, doc_id)
    before = {p.name: p.stat().st_size for p in rdir.glob("p*.jpg")}
    assert all(render_cache.page_entry(render_cache.load(rdir), n)["dpi"] == 200
               for n in (1, 2))

    conn = _db.connect(cfg.db_path)
    try:
        res = rm.downscale_document(cfg, conn, _doc_row(cfg, doc_id), to_dpi=100)
    finally:
        conn.close()
    assert res["action"] == "downscaled" and res["pages"] == 2
    assert res["saved"] > 0 and res["estimated"] is False

    state = render_cache.load(rdir)
    assert all(render_cache.page_entry(state, n)["dpi"] == 100 for n in (1, 2))
    for n in (1, 2):
        px = render_cache.page_entry(state, n)["px"]
        assert px <= 1200  # A4 at 100 dpi is 1169 px, 200 dpi is 2339

    # Idempotent: a second sweep has nothing to do.
    conn = _db.connect(cfg.db_path)
    try:
        again = rm.downscale_document(cfg, conn, _doc_row(cfg, doc_id), to_dpi=100)
    finally:
        conn.close()
    assert again["action"] == "skipped" and again["reason"] == "already at the reading resolution"


def test_downscale_dry_run_writes_nothing(cfg):
    doc_id = _doc(cfg, pages=2)
    _render_full(cfg, doc_id, dpi=200)
    rdir = _rdir(cfg, doc_id)
    before = {p.name: p.stat().st_size for p in rdir.glob("p*.jpg")}
    conn = _db.connect(cfg.db_path)
    try:
        res = rm.downscale_document(cfg, conn, _doc_row(cfg, doc_id), to_dpi=100,
                                    dry_run=True)
    finally:
        conn.close()
    assert res["action"] == "downscaled" and res["estimated"] is True and res["saved"] > 0
    assert {p.name: p.stat().st_size for p in rdir.glob("p*.jpg")} == before
    assert all(render_cache.page_entry(render_cache.load(rdir), n)["dpi"] == 200
               for n in (1, 2))


def test_downscale_respects_a_disabled_reduction(cfg):
    col = cfg.dropbox / "collections" / "COLX"
    col.mkdir(parents=True, exist_ok=True)
    (col / "pha.yaml").write_text("render:\n  reading_dpi: null\n", encoding="utf-8")
    doc_id = _doc(cfg, pages=1)
    _render_full(cfg, doc_id, dpi=200)
    conn = _db.connect(cfg.db_path)
    try:
        res = rm.downscale_document(cfg, conn, _doc_row(cfg, doc_id))
    finally:
        conn.close()
    assert res["action"] == "skipped" and res["reason"] == "already at the render resolution"
    assert render_cache.page_entry(render_cache.load(_rdir(cfg, doc_id)), 1)["dpi"] == 200


# --------------------------------------------------- the scan/model boundary


def _stub_render(monkeypatch, *, recorded: list, total: int):
    """A render_document stand-in that writes a real small JPEG and records dpi."""
    doc = pymupdf.open()
    doc.new_page()
    pix = doc[0].get_pixmap(matrix=pymupdf.Matrix(0.2, 0.2), alpha=False)
    blob = pix.tobytes("jpeg", jpg_quality=80)
    png_px = (pix.width, pix.height)
    doc.close()

    def fake(path, out_dir, dpi, max_px, q, prefix=None, pages=None, meta=None):
        out_dir.mkdir(parents=True, exist_ok=True)
        wanted = sorted(pages) if pages is not None else list(range(1, total + 1))
        recorded.append({"dpi": dpi, "pages": wanted})
        out = []
        for n in wanted:
            f = out_dir / (f"{prefix}.jpg" if prefix else f"p{n:03d}.jpg")
            f.write_bytes(blob)
            if meta is not None:
                meta.append({"page": n, "pt": 842.0, "dpi": dpi, "px": png_px[1]})
            out.append(f)
        return out

    monkeypatch.setattr(ingest, "render_document", fake)
    monkeypatch.setattr(ingest, "page_count", lambda p: total)
    monkeypatch.setattr(ingest, "transcribe_page",
                        lambda client, pal, prompt, img, **kw: "new text")
    monkeypatch.setattr(ingest, "edit_document",
                        lambda *a, **kw: {"action": "edited", "pages": 1})
    monkeypatch.setattr(ingest, "index_document", lambda *a, **kw: 0)


def _seed_done(cfg, doc_id: int) -> None:
    conn = _db.connect(cfg.db_path)
    try:
        for n in (1, 2, 3):
            _db.set_page_result(conn, _db.add_page(conn, doc_id, n),
                                raw_text=f"old text {n}")
        _db.set_document_status(conn, doc_id, "done")
        conn.commit()
    finally:
        conn.close()


def test_a_downscaled_page_is_rerendered_before_a_reread(cfg, monkeypatch):
    """The whole point: a 100-dpi reading copy must never reach the model."""
    doc = cfg.dropbox / "collections" / "COLX" / "v.pdf"
    _real_pdf(doc, 3)
    conn = _db.connect(cfg.db_path)
    try:
        doc_id = _db.add_document(conn, filename="v.pdf", path=str(doc),
                                  sha256=sha256_of(doc), size_bytes=doc.stat().st_size,
                                  mtime=1, kind="pdf", now=time.time(),
                                  dir_path="collections/COLX",
                                  palaeographer="default", palaeographer_model="default")
        _db.update_document(conn, doc_id, page_count=3)
        conn.commit()
    finally:
        conn.close()
    _seed_done(cfg, doc_id)
    # The cache holds reading copies.
    rdir = _rdir(cfg, doc_id)
    rdir.mkdir(parents=True, exist_ok=True)
    state = render_cache.load(rdir)
    for n in (1, 2, 3):
        render_cache.page_image(rdir, n).write_bytes(b"\xff\xd8\xff\xe0JPEG")
        render_cache.note_page(state, n, 842.0, 100, 1169)
    render_cache.save(rdir, state)

    calls: list = []
    _stub_render(monkeypatch, recorded=calls, total=3)
    conn = _db.connect(cfg.db_path)
    try:
        pal = cfg.resolve_model(cfg.get_palaeographer("default"), "default")
        res = ingest.ingest_file(cfg, conn, object(), doc, pal, verbose=False,
                                 pages={2}, pin=True)
    finally:
        conn.close()
    assert res["action"] == "rescanned"
    # Exactly the page being read, at the MODEL resolution (the fixture's
    # default render_dpi is 200), not the reading one.
    assert calls == [{"dpi": 200, "pages": [2]}]
    assert render_cache.page_entry(render_cache.load(rdir), 2)["dpi"] == 200


def test_a_scan_reuses_pages_already_at_model_resolution(cfg, monkeypatch):
    doc = cfg.dropbox / "collections" / "COLX" / "w.pdf"
    _real_pdf(doc, 3)
    conn = _db.connect(cfg.db_path)
    try:
        doc_id = _db.add_document(conn, filename="w.pdf", path=str(doc),
                                  sha256=sha256_of(doc), size_bytes=doc.stat().st_size,
                                  mtime=1, kind="pdf", now=time.time(),
                                  dir_path="collections/COLX",
                                  palaeographer="default", palaeographer_model="default")
        _db.update_document(conn, doc_id, page_count=3)
        conn.commit()
    finally:
        conn.close()
    _seed_done(cfg, doc_id)
    rdir = _rdir(cfg, doc_id)
    rdir.mkdir(parents=True, exist_ok=True)
    state = render_cache.load(rdir)
    for n in (1, 2, 3):
        render_cache.page_image(rdir, n).write_bytes(b"\xff\xd8\xff\xe0JPEG")
        render_cache.note_page(state, n, 842.0, 200, 2339)
    render_cache.save(rdir, state)

    calls: list = []
    _stub_render(monkeypatch, recorded=calls, total=3)
    conn = _db.connect(cfg.db_path)
    try:
        pal = cfg.resolve_model(cfg.get_palaeographer("default"), "default")
        ingest.ingest_file(cfg, conn, object(), doc, pal, verbose=False, pages={2}, pin=True)
    finally:
        conn.close()
    assert calls == [], "a page already at 200 dpi must not be re-rendered"


# ------------------------------------------------------------------ commands


def test_space_hint_offers_the_sweep_when_disk_is_low(cfg):
    doc_id = _doc(cfg, pages=1)
    _render_full(cfg, doc_id, dpi=200)
    cfg.reading_dpi = 100  # a collection that does reduce (the default is 200)
    cfg.disk_low_gb = 10**9  # force the low-disk branch, whatever the test host has
    hint = rm.space_hint(cfg)
    assert hint and "downscale" in hint and "document(s)" in hint
    cfg.disk_low_gb = 0  # disabled
    assert rm.space_hint(cfg) is None


def test_cmd_render_status_and_downscale(cfg, capsys):
    doc_id = _doc(cfg, pages=2)
    _render_full(cfg, doc_id, dpi=200)
    cli.cmd_render(cfg, _ns(status=True))
    out = capsys.readouterr().out
    assert "render cache" in out and "free disk" in out

    cli.cmd_render(cfg, _ns(downscale=True, all=True, to=100, dry_run=True))
    out = capsys.readouterr().out
    assert "document(s) to downscale" in out
    assert render_cache.page_entry(render_cache.load(_rdir(cfg, doc_id)), 1)["dpi"] == 200

    cli.cmd_render(cfg, _ns(downscale=True, all=True, to=100))
    out = capsys.readouterr().out
    assert "downscaled" in out and "GiB" in out
    assert render_cache.page_entry(render_cache.load(_rdir(cfg, doc_id)), 1)["dpi"] == 100


def test_cmd_render_downscale_needs_a_scope(cfg):
    with pytest.raises(SystemExit):
        cli.cmd_render(cfg, _ns(downscale=True))


def _ns(**kw):
    from types import SimpleNamespace
    base = dict(path=None, doc=None, dry_run=False, status=False, downscale=False,
                to=None, all=False)
    base.update(kw)
    return SimpleNamespace(**base)
