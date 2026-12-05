"""A move must not silently change how the document will be processed next time.

The reading/edit/encode results already stored are keyed on the document id and
survive a move untouched. What a move CAN change is the effective ROUTE
(palaeographer/editor/encoders/render) that the next `pha scan`/`pha edit`/
`pha encode` would use, because a `pha.yaml` or `encoders/` folder higher up the
tree stops applying. These tests pin that contract:

  - the move is refused when the route would change;
  - `--carry-config` pins the current route beside the document and copies the
    encoder definitions it needs;
  - a document's own `<stem>.pha.yaml` travels with it;
  - `--force` accepts the change.
"""
from __future__ import annotations

import time
from pathlib import Path

import pytest

from personal_historical_archive import db, manage
from personal_historical_archive.config import Config
from personal_historical_archive.ingest import sha256_of

PAL = "palaeographer:\n  rules: ocr\n  model: {model}\neditor: null\n"


def _archive(tmp_path) -> Config:
    root = tmp_path / "proj"
    root.mkdir()
    (root / "config.yaml").write_text(
        f"paths:\n  archive_dir: {root / 'archive'}\n"
        "  dropbox: dropbox\n  inbox: inbox\n  library: library\n  renders: renders\n"
        "  notes: notes\n  models: models\n"
        "  palaeographers: palaeographers\n  editors: editors\n  encoders: encoders\n"
        "  prompts: prompts\n  db: archive.db\n"
        "vision:\n  palaeographer: ocr\n  model: m1\n"
    )
    cfg = Config.load(root)
    cfg.ensure_dirs()
    (cfg.models_dir / "m1.md").write_text(
        "---\nbase_url: http://127.0.0.1:1234/v1\nmodel: m1-server\n---\n", encoding="utf-8")
    (cfg.models_dir / "m2.md").write_text(
        "---\nbase_url: http://127.0.0.1:1234/v1\nmodel: m2-server\n---\n", encoding="utf-8")
    (cfg.palaeographers_dir / "ocr.md").write_text(
        "---\ntemperature: 0.1\n---\nRead the page faithfully.\n", encoding="utf-8")
    (cfg.editors_dir / "modernise.md").write_text(
        "---\ntemperature: 0.1\n---\nModernise the spelling.\n", encoding="utf-8")
    return Config.load(root)          # reload: the new models are now registered


def _add_doc(cfg: Config, conn, dir_path: str = "collections/reference-works/workA",
             filename: str = "vol.pdf"):
    src = cfg.dropbox / dir_path / filename
    src.parent.mkdir(parents=True, exist_ok=True)
    src.write_bytes(b"%PDF " + filename.encode())
    doc_id = db.add_document(
        conn, filename=filename, path=str(src), sha256=sha256_of(src),
        size_bytes=src.stat().st_size, mtime=src.stat().st_mtime, kind="pdf",
        now=time.time(), dir_path=dir_path, palaeographer="ocr",
    )
    pid = db.add_page(conn, doc_id, 1)
    db.set_page_result(conn, pid, raw_text="page 1")
    conn.commit()
    return doc_id, src


def _sidecar(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_move_refuses_a_changed_route(tmp_path):
    """The destination inherits a different model: refuse, move nothing."""
    cfg = _archive(tmp_path)
    conn = db.connect(cfg.db_path)
    src_dir = cfg.dropbox / "collections/reference-works/workA"
    dest_dir = cfg.dropbox / "collections/jesuit-sources/workA"
    _sidecar(src_dir / "pha.yaml", PAL.format(model="m1"))
    _sidecar(dest_dir / "pha.yaml", PAL.format(model="m2"))
    doc_id, src = _add_doc(cfg, conn)
    doc = db.get_document(conn, doc_id)

    with pytest.raises(manage.ManageError, match="would change how this document is processed"):
        manage.move_document(cfg, conn, doc, "collections/jesuit-sources/workA")

    assert src.is_file()                                   # nothing moved
    assert db.get_document(conn, doc_id)["dir_path"] == "collections/reference-works/workA"
    assert not (dest_dir / "vol.pdf").exists()
    conn.close()


def test_move_carry_config_pins_the_current_route(tmp_path):
    """--carry-config moves the document and pins the route it had."""
    cfg = _archive(tmp_path)
    conn = db.connect(cfg.db_path)
    src_dir = cfg.dropbox / "collections/reference-works/workA"
    dest_dir = cfg.dropbox / "collections/jesuit-sources/workA"
    _sidecar(src_dir / "pha.yaml", PAL.format(model="m1"))
    _sidecar(dest_dir / "pha.yaml", PAL.format(model="m2"))
    doc_id, _src = _add_doc(cfg, conn)
    doc = db.get_document(conn, doc_id)

    res = manage.move_document(cfg, conn, doc, "collections/jesuit-sources/workA",
                               carry_config=True)

    assert res["moved"] is True
    assert res["carried_config"] is True
    assert res["route"]["changed"] is True
    pin = dest_dir / "vol.pha.yaml"
    assert pin.is_file()
    text = pin.read_text(encoding="utf-8")
    assert "rules: ocr" in text and "model: m1" in text
    # the effective route at the destination is now the source's
    after = manage.route_for(cfg, dest_dir, "vol")
    assert after["palaeographer"] == {"rules": "ocr", "model": "m1"}
    assert res["route"]["pinned"]
    conn.close()


def test_move_carries_a_named_encoder_definition(tmp_path):
    """A pinned route copies a named definition the destination cannot resolve."""
    cfg = _archive(tmp_path)
    conn = db.connect(cfg.db_path)
    src_dir = cfg.dropbox / "collections/reference-works/workA"
    dest_dir = cfg.dropbox / "collections/jesuit-sources/workA"
    # the work NAMES its encoder; the definition lives in its own encoders/ library
    _sidecar(src_dir / "pha.yaml",
             PAL.format(model="m1") + "encoders:\n  - rules: tables\n    model: m1\n")
    _sidecar(src_dir / "encoders" / "tables.md", "---\ntemperature: 0.0\n---\nTable.\n")
    # destination names none
    _sidecar(dest_dir / "pha.yaml", PAL.format(model="m1") + "encoders: []\n")
    doc_id, _src = _add_doc(cfg, conn)
    doc = db.get_document(conn, doc_id)

    before = manage.route_for(cfg, src_dir, "vol")
    assert [e["rules"] for e in before["encoders"]] == ["tables"]

    res = manage.move_document(cfg, conn, doc, "collections/jesuit-sources/workA",
                               carry_config=True)

    assert res["moved"] is True
    assert "tables.md" in res["route"]["encoders_copied"]
    assert (dest_dir / "encoders" / "tables.md").is_file()
    after = manage.route_for(cfg, dest_dir, "vol")
    assert [e["rules"] for e in after["encoders"]] == ["tables"]
    assert after["encoders"][0]["model"] == "m1"     # bound default, made explicit
    conn.close()


def test_move_carries_the_documents_own_pha_yaml(tmp_path):
    """`<stem>.pha.yaml` belongs to the document, so it travels and keeps the model."""
    cfg = _archive(tmp_path)
    conn = db.connect(cfg.db_path)
    src_dir = cfg.dropbox / "collections/reference-works/workA"
    dest_dir = cfg.dropbox / "collections/jesuit-sources/workA"
    _sidecar(src_dir / "pha.yaml", PAL.format(model="m1"))
    _sidecar(src_dir / "vol.pha.yaml", PAL.format(model="m2"))
    _sidecar(dest_dir / "pha.yaml", PAL.format(model="m1"))
    doc_id, _src = _add_doc(cfg, conn)
    doc = db.get_document(conn, doc_id)

    res = manage.move_document(cfg, conn, doc, "collections/jesuit-sources/workA")

    # the overlay of the moving sidecar is what makes this transparent
    assert res["route"]["changed"] is False
    assert (dest_dir / "vol.pha.yaml").is_file()
    after = manage.route_for(cfg, dest_dir, "vol")
    assert after["palaeographer"] == {"rules": "ocr", "model": "m2"}
    conn.close()


def test_move_with_the_same_route_is_transparent(tmp_path):
    cfg = _archive(tmp_path)
    conn = db.connect(cfg.db_path)
    src_dir = cfg.dropbox / "collections/reference-works/workA"
    dest_dir = cfg.dropbox / "collections/jesuit-sources/workA"
    _sidecar(src_dir / "pha.yaml", PAL.format(model="m1"))
    _sidecar(dest_dir / "pha.yaml", PAL.format(model="m1"))
    doc_id, _src = _add_doc(cfg, conn)
    doc = db.get_document(conn, doc_id)

    res = manage.move_document(cfg, conn, doc, "collections/jesuit-sources/workA")

    assert res["moved"] is True
    assert res["route"]["changed"] is False
    assert res["carried_config"] is False
    conn.close()


def test_move_force_accepts_a_route_change_without_pinning(tmp_path):
    cfg = _archive(tmp_path)
    conn = db.connect(cfg.db_path)
    src_dir = cfg.dropbox / "collections/reference-works/workA"
    dest_dir = cfg.dropbox / "collections/jesuit-sources/workA"
    _sidecar(src_dir / "pha.yaml", PAL.format(model="m1"))
    _sidecar(dest_dir / "pha.yaml", PAL.format(model="m2"))
    doc_id, _src = _add_doc(cfg, conn)
    doc = db.get_document(conn, doc_id)

    res = manage.move_document(cfg, conn, doc, "collections/jesuit-sources/workA",
                               force=True)

    assert res["moved"] is True
    assert res["route"]["changed"] is True
    assert res["carried_config"] is False
    assert not (dest_dir / "vol.pha.yaml").exists()
    conn.close()


def test_move_reports_a_gained_encoder_named_by_the_destination(tmp_path):
    """Moving INTO a work that NAMES an encoder is a change."""
    cfg = _archive(tmp_path)
    conn = db.connect(cfg.db_path)
    src_dir = cfg.dropbox / "collections/academic-works/workA"
    dest_dir = cfg.dropbox / "collections/reference-works/workA"
    _sidecar(src_dir / "pha.yaml", PAL.format(model="m1"))
    _sidecar(dest_dir / "pha.yaml",
             PAL.format(model="m1") + "encoders:\n  - rules: legacy\n    model: m1\n")
    _sidecar(dest_dir / "encoders" / "legacy.md",
             "---\ntemperature: 0.0\n---\nOld tables.\n")
    doc_id, _src = _add_doc(cfg, conn, dir_path="collections/academic-works/workA")
    doc = db.get_document(conn, doc_id)

    with pytest.raises(manage.ManageError, match=r"encoders: \(none\) -> \['legacy'\]"):
        manage.move_document(cfg, conn, doc, "collections/reference-works/workA")
    conn.close()


def test_empty_encoders_list_means_none_even_with_an_attachment(tmp_path):
    """`encoders: []` must win over a `<stem>.encoder.md` attachment, exactly
    as `pha encode` treats it."""
    cfg = _archive(tmp_path)
    work = cfg.dropbox / "collections/reference-works/workA"
    _sidecar(work / "vol.encoder.md", "---\ntemperature: 0.0\n---\nOld.\n")
    _sidecar(work / "pha.yaml", PAL.format(model="m1") + "encoders: []\n")
    _add_doc(cfg, db.connect(cfg.db_path), dir_path="collections/reference-works/workA")

    from personal_historical_archive.sidecar import resolve_stages

    res = resolve_stages(cfg, work, stem="vol")
    assert res["encoders"] == []
    conn = db.connect(cfg.db_path)
    doc = db.get_document(conn, 1)
    assert db.list_documents(conn)[0]["id"] == 1
    from personal_historical_archive.ingest import _encoder_specs_for_document

    assert _encoder_specs_for_document(cfg, doc) == []   # the two paths agree
    conn.close()


def _cli_args(doc_id, dest, **kw):
    from types import SimpleNamespace

    base = dict(target=str(doc_id), dest=dest, force=False, carry_config=False,
                dry_run=False, json=False)
    base.update(kw)
    return SimpleNamespace(**base)


def test_cli_mv_names_carry_config_when_it_refuses(tmp_path, capsys):
    from personal_historical_archive import cli

    cfg = _archive(tmp_path)
    conn = db.connect(cfg.db_path)
    _sidecar(cfg.dropbox / "collections/reference-works/workA/pha.yaml", PAL.format(model="m1"))
    _sidecar(cfg.dropbox / "collections/jesuit-sources/workA/pha.yaml", PAL.format(model="m2"))
    doc_id, _src = _add_doc(cfg, conn)
    conn.close()

    with pytest.raises(SystemExit) as exc:
        cli.cmd_mv(cfg, _cli_args(doc_id, "collections/jesuit-sources/workA"))

    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert "would change how this document is processed" in err
    assert "--carry-config" in err and "--force" in err


def test_cli_mv_carry_config_dry_run_touches_nothing(tmp_path, capsys):
    from personal_historical_archive import cli

    cfg = _archive(tmp_path)
    conn = db.connect(cfg.db_path)
    _sidecar(cfg.dropbox / "collections/reference-works/workA/pha.yaml", PAL.format(model="m1"))
    dest = cfg.dropbox / "collections/jesuit-sources/workA"
    _sidecar(dest / "pha.yaml", PAL.format(model="m2"))
    doc_id, src = _add_doc(cfg, conn)
    conn.close()

    cli.cmd_mv(cfg, _cli_args(doc_id, "collections/jesuit-sources/workA",
                              carry_config=True, dry_run=True))

    out = capsys.readouterr().out
    assert "would have changed" in out
    assert "would move" in out
    assert "pinned in" in out and "vol.pha.yaml" in out
    assert src.is_file()                       # nothing moved
    assert not (dest / "vol.pha.yaml").exists()  # nothing pinned
