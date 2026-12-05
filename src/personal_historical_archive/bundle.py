"""pha bundle / pha unbundle — move or share collections between archives
WITHOUT re-running the palaeographer (vision) or editor (text) stages.

A bundle is a portable directory:

    <out>/
      manifest.json          # format/version + per-document metadata
      dropbox/...            # source documents + selection files + collection encoders
      library/...            # transcription-*, edited-*, records-*.json, concatenated-*.md
      renders/<sha>/...      # rendered page images (so images keep working, no re-render)
      defs/                  # palaeographer/editor/encoder .md definition files used
        palaeographers/<id>.md
        editors/<id>.md
        encoders/<id>.md
        prompts/<name>.md

`pha bundle <collection-or-doc...>` writes such a directory; the receiving
archive runs `pha unbundle <dir>` and the documents appear in ITS database
with NEW ids (no collisions with existing documents), their pages, edits,
records and reviewed stamps intact, and their chunks indexed for search.
Nothing is re-extracted or re-edited: the bundle carries the finished text.

Design notes
------------
- The archive DB is the source of truth; `library/` is derived output. The
  bundle therefore carries the library files as the *transport* of the texts
  (they are self-describing: front matter has page/palaeographer/editor/
  reviewed, the body is the text). unbundle rebuilds the DB rows from them,
  then REGENERATES the library files from the DB so front matter carries B's
  new document ids and paths (the copied files' old ids are never trusted).
- `documents.path` stores absolute paths, so every imported document is
  re-registered at B's own dropbox path; sha256 is recomputed from the bytes
  actually present in B (a mismatched file is skipped unless --force).
- Reviewed stamps survive: reviewed pages/edits are marked reviewed_at at
  import, so later `pha scan`/`pha edit` (even --reprocess) never overwrite
  the human corrections.
- Encoder records are imported with created_at >= the pages' timestamps, so
  `pha encode` sees the records as current and does not re-run the encoder.
- Model definitions referenced by the exported documents travel in defs/ and
  are installed in B only when B does not already have that id (B's own
  definitions are never overwritten).
"""

from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

from . import addresses, db
from .extract import (
    encoder_file_named,
    encoder_files_for,
    is_supported,
    resolve_editor_id,
    resolve_encoder_id,
    resolve_palaeographer_id,
)
from .ingest import (
    _WAITING_STUB,
    _doc_slug,
    _is_document_dir,
    _parse_library_file,
    _raw_sha,
    discover,
    index_document,
    remove_library_artifact,
    remove_render_if_orphaned,
    sha256_of,
    sha256_of_dir,
    write_document_pages,
    write_edited_pages,
    write_records_file,
)
from .sidecar import resolve_sidecar, resolve_stages, sidecar_chain
from . import bibliography
from . import locks
from .model_client import ModelClient

BUNDLE_FORMAT = "pha-bundle"
BUNDLE_VERSION = 1


# --------------------------------------------------------------------------- helpers

def _is_waiting_stub(fm: dict, body: str) -> bool:
    """Is this library file the ABSENCE of a page rather than its content?

    `write_document_pages()` writes a placeholder for every page that has not
    been extracted yet: front matter `status: waiting` and body `*waiting*`.
    Such a file may legitimately travel in a bundle (it is how a partially done
    document resumes), but its body is NOT text and must never be imported as
    one — doing so marked the page `done` with `*waiting*` as its transcription,
    which then made `pha scan` skip the document as unchanged, silently
    converting pending work into apparent content.
    """
    if (body or "").strip() == _WAITING_STUB:
        return True
    return str((fm or {}).get("status") or "").strip().lower() == "waiting"


def _copy2(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _copy_tree(src: Path, dst: Path) -> None:
    if dst.exists() and dst.is_dir():
        shutil.rmtree(dst)
    shutil.copytree(src, dst)


def _filter_specs_for(cfg, doc_dir: Path) -> list:
    """The filter references in the pha.yaml in scope for a directory.

    Returns the specs from every stage (palaeographer/editor/encoders) so a
    bundle carries the filters its sidecar names (they are archive-level and
    otherwise would not travel).
    """
    try:
        sc = resolve_sidecar(cfg.dropbox, doc_dir)
    except Exception:  # noqa: BLE001 - no sidecar is not an error
        return []
    specs: list = []
    for stage in (sc.palaeographer, sc.editor, *(sc.encoders or [])):
        if stage is None:
            continue
        specs.extend(getattr(stage, "pre", []) or [])
        specs.extend(getattr(stage, "post", []) or [])
    seen: set[str] = set()
    out: list = []
    for s in specs:
        if s.name and s.name not in seen:
            seen.add(s.name)
            out.append(s)
    return out


def _copy_stage_model(cfg, stage, bmodels: Path, used: list) -> None:
    """Copy the models/<id>.md referenced by a stage into the bundle."""
    mid = getattr(stage, "model_ref", "") or ""
    if mid and mid in cfg.models:
        mf = cfg.models[mid].prompt_file
        if mf and mf.exists() and mf.name not in used:
            _copy2(mf, bmodels / mf.name)
            used.append(mf.name)


def _copy_model_by_id(cfg, model_id: str | None, bmodels: Path, used: list) -> None:
    """Copy `models/<model_id>.md` when the id names a known model file.

    Unlike `_copy_stage_model` this takes the model *id* a pha.yaml sidecar
    pairs with its rules, so it works for content-only stage files whose own
    `model_ref` is empty."""
    mid = (model_id or "").strip()
    if mid and mid in cfg.models:
        mf = cfg.models[mid].prompt_file
        if mf and mf.exists() and mf.name not in used:
            _copy2(mf, bmodels / mf.name)
            used.append(mf.name)


def _resolve_target(cfg, target: str) -> Path | None:
    """Resolve a CLI target to a path under the dropbox.

    Accepts dropbox-relative paths ('collections/COLX', 'documents/foo.pdf')
    and bare collection names ('COLX' -> collections/COLX). Absolute paths
    must already be inside the dropbox."""
    p = Path(target)
    cands: list[Path] = []
    if p.is_absolute():
        cands = [p]
    else:
        cands = [cfg.dropbox / p]
        if "/" not in target and not target.startswith("."):
            cands.append(cfg.dropbox / "collections" / target)
            cands.append(cfg.dropbox / "documents" / target)
    for c in cands:
        if c.exists():
            return c
    return None


def _document_units(cfg, target: Path) -> list[Path]:
    """The document unit(s) a target covers: the file itself, an image-dir
    document as ONE unit, or every supported file under a collection dir."""
    if target.is_file():
        return [target] if is_supported(target.name) else []
    if _is_document_dir(target):
        return [target]
    return discover(cfg.dropbox, cfg.dir_documents, root=target)


# --------------------------------------------------------------------------- export

def export_bundle(
    cfg,
    targets: list[str],
    out: Path,
    force: bool = False,
    move: bool = False,
    verbose: bool = True,
) -> dict:
    """Export the given collections/documents into a portable bundle directory.

    Only documents that already have an archive record are included (the point
    is to move finished scan+edit results, not raw files); files without a DB
    row are reported and skipped. With `move=True` the bundled documents are
    DELETED from this archive after the bundle is fully written (the bundle is
    the backup) — a true move instead of a copy. Returns a summary dict.
    """
    cfg.ensure_dirs()
    out = Path(out)
    if out.exists() and any(out.iterdir()) and not force:
        raise FileExistsError(
            f"bundle directory {out} already exists and is not empty "
            f"(re-run with --force to overwrite)"
        )
    if out.exists() and force:
        shutil.rmtree(out)
    out.mkdir(parents=True, exist_ok=True)

    bdrop = out / "dropbox"
    blib = out / "library"
    brend = out / "renders"
    bdefs = {
        "models": out / "defs" / "models",
        "palaeographers": out / "defs" / "palaeographers",
        "editors": out / "defs" / "editors",
        "encoders": out / "defs" / "encoders",
        "prompts": out / "defs" / "prompts",
    }

    conn = db.connect(cfg.db_path)
    try:
        units: list[Path] = []
        coll_dirs: set[Path] = set()
        missing_targets: list[str] = []
        for t in targets:
            p = _resolve_target(cfg, t)
            if p is None:
                missing_targets.append(t)
                continue
            if p.is_dir() and not _is_document_dir(p):
                coll_dirs.add(p)  # a collection dir bundled wholesale
            for u in _document_units(cfg, p):
                if u not in units:
                    units.append(u)
        if missing_targets:
            print(f"  ! target not found in the dropbox: {', '.join(missing_targets)}")

        copied: set[Path] = set()
        defs_used: dict[str, list[str]] = {"models": [], "palaeographers": [],
                                           "editors": [], "encoders": [], "prompts": [],
                                           "filters": []}
        manifest_docs: list[dict] = []
        bundled: list[tuple] = []
        skipped: list[str] = []

        for u in sorted(units, key=str):
            row = db.get_document_by_path(conn, str(u))
            if row is None:
                skipped.append(str(u.relative_to(cfg.dropbox)))
                print(f"  ! {u.relative_to(cfg.dropbox)}: no archive record yet "
                      f"(run `pha scan` first); skipping", flush=True)
                continue
            rel = Path(row["path"]).relative_to(cfg.dropbox)
            bundled.append((row, u))

            # --- dropbox payload: the document itself + resolved selection files
            src = Path(row["path"])
            if src.is_dir():
                _copy_tree(src, bdrop / rel)
            else:
                _copy2(src, bdrop / rel)
            copied.add(src)
            stem = rel.stem
            fdir = src if src.is_dir() else src.parent
            pal_id, pal_src = resolve_palaeographer_id(stem, fdir, cfg.dropbox)
            ed_id, ed_src = resolve_editor_id(stem, fdir, cfg.dropbox)
            for s in (pal_src, ed_src):
                if not s or s.startswith("flag:"):
                    continue
                sp = Path(s)
                if sp.is_relative_to(cfg.dropbox) and sp not in copied:
                    _copy2(sp, bdrop / sp.relative_to(cfg.dropbox))
                    copied.add(sp)
            # --- pha.yaml sidecars: the configuration IS the sidecar. A bundle
            # or hand-out that carries the documents without it makes the target
            # resolve DIFFERENT stages (its own defaults), which is exactly the
            # bug that let a sidecar-configured collection travel unconfigured.
            # Copy the nearest-wins chain (dropbox root -> document dir) plus the
            # document-specific `<stem>.pha.yaml`.
            sc_paths = [d / "pha.yaml" for d in sidecar_chain(cfg.dropbox, fdir)]
            if not src.is_dir():
                sc_paths.append(fdir / f"{src.stem}.pha.yaml")
            for scp in sc_paths:
                if scp.is_file() and scp.is_relative_to(cfg.dropbox) and scp not in copied:
                    _copy2(scp, bdrop / scp.relative_to(cfg.dropbox))
                    copied.add(scp)
            # Encoder definitions for this document: the per-document
            # `<stem>.encoder.*` attachment, plus every id named explicitly in
            # the sidecar — naming is the opt-in, and it may point at an
            # ancestor `encoders/` folder. That definition must travel or the
            # worker cannot run the stage the sidecar configures.
            def _ship_encoder_dir(defn: Path) -> None:
                enc_dir = defn.parent
                if enc_dir.is_relative_to(cfg.dropbox) and enc_dir not in copied:
                    rel_enc = enc_dir.relative_to(cfg.dropbox)
                    _copy_tree(enc_dir, bdrop / rel_enc)
                    copied.add(enc_dir)
                    copied.update(enc_dir.rglob("*"))

            enc_files: list[Path] = list(encoder_files_for(stem, fdir, cfg.dropbox))
            try:
                esc = resolve_sidecar(cfg.dropbox, fdir,
                                      stem=(None if src.is_dir() else src.stem))
            except Exception:  # noqa: BLE001 - a broken sidecar must not abort a bundle
                esc = None
            for spec in (getattr(esc, "encoders", None) or []):
                ef = encoder_file_named(spec.rules, fdir, cfg.dropbox)
                if ef is not None and ef not in enc_files:
                    enc_files.append(ef)
            for enc in enc_files:
                _ship_encoder_dir(enc)
            # the resolved prompt file, when it lives in the dropbox
            prompt_src = row["prompt_source"]
            if prompt_src and not prompt_src.startswith("builtin"):
                pp = Path(prompt_src)
                if pp.is_relative_to(cfg.dropbox) and pp not in copied:
                    _copy2(pp, bdrop / pp.relative_to(cfg.dropbox))
                    copied.add(pp)

            # --- bibliographic sidecar: the reference travels WITH the document.
            # Without this a bundle silently drops it (the selection-file loop
            # above does not know about it), which is the failure mode that
            # ruled out a central bibliography file. A directory document's
            # sidecar sits inside the folder and is already carried by
            # _copy_tree; this covers the file case (and is a harmless no-op
            # overwrite for the directory case).
            bib_sidecars: list[str] = []
            for suffix in bibliography.SIDECAR_SUFFIXES:
                bp = Path(row["path"])
                base, stem = (bp, bp.name) if bp.is_dir() else (bp.parent, bp.stem)
                sidecar = base / f"{stem}{suffix}"
                if sidecar.is_file():
                    bib_sidecars.append(str(sidecar.relative_to(cfg.dropbox)))
                    if sidecar.is_relative_to(cfg.dropbox) and sidecar not in copied:
                        _copy2(sidecar, bdrop / sidecar.relative_to(cfg.dropbox))
                        copied.add(sidecar)

            # --- library folder (the finished transcriptions/edits/records)
            slug = _doc_slug(row)
            rel_dir = Path(row["dir_path"] or "")
            libdir = cfg.library / rel_dir / slug
            if libdir.is_dir():
                _copy_tree(libdir, blib / rel_dir / slug)

            # --- renders (page images, keyed by sha)
            rdir = cfg.renders / row["sha256"]
            if rdir.is_dir():
                _copy_tree(rdir, brend / row["sha256"])

            # --- model definitions used by this document
            # `pal`/`ed` remain the ROW's pair: the manifest describes the text the
            # payload carries. "what this document will run" is resolved below.
            pal = row["palaeographer"]
            ed = row["editor"]
            # Resolve the stages EXACTLY as a scan does (sidecar-aware) BEFORE
            # choosing which definition files travel. `row["palaeographer"]` is the
            # reader that produced the text this payload carries, which is not
            # necessarily the reader a `pha.yaml` sidecar selects for the run the
            # target will perform: changing the sidecar does not re-read anything,
            # so the row legitimately lags it. Shipping only the row's file left a
            # worker holding a sidecar that named a rules file it did not have
            # (issue #5) — the scan then fell back to the default palaeographer.
            try:
                if src.is_dir():
                    r_stages = resolve_stages(cfg, src, stem=None)
                else:
                    r_stages = resolve_stages(cfg, src.parent, stem=src.stem)
            except Exception as e:  # noqa: BLE001 - resolution must not abort the bundle
                if verbose:
                    print(f"  ! {rel}: could not resolve stages for definitions: {e}",
                          flush=True)
                r_stages = {}
            sc = r_stages.get("sidecar")
            side_pal = ((r_stages.get("palaeographer") or {}).get("id")
                        if sc is not None and sc.palaeographer else None)
            side_ed = ((r_stages.get("editor") or {}).get("id")
                       if sc is not None and sc.editor_set else None)
            # The sidecar's choice first (what the target will run), then the row's
            # (what produced the text already in the payload). When they differ the
            # payload is self-describing for both, instead of silently swapping one
            # for the other.
            for pid in dict.fromkeys(p for p in (side_pal, row["palaeographer"]) if p):
                if pid not in cfg.palaeographers:
                    continue
                pf = cfg.palaeographers[pid].prompt_file
                if pf and pf.exists() and pf.name not in defs_used["palaeographers"]:
                    _copy2(pf, bdefs["palaeographers"] / pf.name)
                    defs_used["palaeographers"].append(pf.name)
                _copy_stage_model(cfg, cfg.palaeographers[pid], bdefs["models"],
                                  defs_used["models"])
            for ed_id in dict.fromkeys(x for x in (side_ed, row["editor"]) if x):
                if ed_id not in cfg.editors:
                    continue
                ef = cfg.editors[ed_id].prompt_file
                if ef and ef.exists() and ef.name not in defs_used["editors"]:
                    _copy2(ef, bdefs["editors"] / ef.name)
                    defs_used["editors"].append(ef.name)
                _copy_stage_model(cfg, cfg.editors[ed_id], bdefs["models"],
                                  defs_used["models"])
            enc_ids: set[str] = set()
            for enc in enc_files:
                enc_ids.add(enc.stem)
                # collection-local encoder: also bundle the model it references
                coll_enc = cfg.encoder_from_file(enc)
                if coll_enc is not None:
                    _copy_stage_model(cfg, coll_enc, bdefs["models"], defs_used["models"])
            sel_enc, _esrc = resolve_encoder_id(stem, fdir, cfg.dropbox)
            if sel_enc:
                enc_ids.add(sel_enc)
            for eid in sorted(enc_ids):
                if eid in cfg.encoders:
                    encf = cfg.encoders[eid].prompt_file
                    if (encf and encf.exists() and encf.is_relative_to(cfg.encoders_dir)
                            and encf.name not in defs_used["encoders"]):
                        _copy2(encf, bdefs["encoders"] / encf.name)
                        defs_used["encoders"].append(encf.name)
                    _copy_stage_model(cfg, cfg.encoders[eid], bdefs["models"], defs_used["models"])
            # The model each pha.yaml stage names travels with it. `r_stages` was
            # resolved above (sidecar-aware), so the definitions copied just before
            # and the models copied here always describe the SAME stages.
            _copy_model_by_id(cfg, (r_stages.get("palaeographer") or {}).get("model_ref"),
                              bdefs["models"], defs_used["models"])
            _copy_model_by_id(cfg, (r_stages.get("editor") or {}).get("model_ref"),
                              bdefs["models"], defs_used["models"])
            for r_enc in r_stages.get("encoders") or []:
                _copy_model_by_id(cfg, r_enc.get("model"),
                                  bdefs["models"], defs_used["models"])
            if prompt_src and not prompt_src.startswith("builtin"):
                pp = Path(prompt_src)
                if pp.is_relative_to(cfg.prompts) and pp.exists() \
                        and pp.name not in defs_used["prompts"]:
                    _copy2(pp, bdefs["prompts"] / pp.name)
                    defs_used["prompts"].append(pp.name)
            # stage filters are archive-level and referenced by the sidecar, so
            # they do NOT travel with a collection unless we copy them: a
            # bundled collection whose editor has `pre: [x]` would otherwise
            # fail on import.
            for spec in _filter_specs_for(cfg, fdir):
                if spec.name in defs_used["filters"]:
                    continue
                src = cfg.filters_dir / spec.name
                if not src.is_dir():
                    continue
                _copy_tree(src, out / "defs" / "filters" / spec.name)
                defs_used["filters"].append(spec.name)

            manifest_docs.append({
                "relpath": str(rel),
                "filename": row["filename"],
                "kind": row["kind"],
                "sha256": row["sha256"],
                "size_bytes": row["size_bytes"],
                "mtime": row["mtime"],
                "page_count": row["page_count"],
                "dir_path": row["dir_path"] or "",
                "palaeographer": pal,
                "editor": ed,
                "prompt_source": prompt_src,
                "status": row["status"],
                "slug": slug,
                "created_at": row["created_at"],
                "updated_at": row["updated_at"],
                # dropbox-relative paths of the bibliographic sidecars carried
                # with this document (empty when it has no reference)
                "bibliography": bib_sidecars,
            })
            if verbose:
                print(f"  + {rel}  ({row['status']}, {row['page_count'] or 0} pages, "
                      f"pal: {pal or 'default'})", flush=True)

        manifest = {
            "format": BUNDLE_FORMAT,
            "version": BUNDLE_VERSION,
            "source_archive": str(cfg.archive_dir),
            "created_at": time.time(),
            "defs": defs_used,
            "documents": manifest_docs,
        }
        (out / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        moved = {}
        if move and manifest_docs:
            # the bundle is fully written — only now is it safe to delete the
            # originals from this archive (the bundle is the backup).
            moved = _remove_bundled(cfg, conn, bundled, copied, coll_dirs, verbose=verbose)
        return {
            "out": str(out),
            "documents": len(manifest_docs),
            "skipped": skipped,
            "defs": defs_used,
            "moved": moved,
        }
    finally:
        conn.close()


def _remove_bundled(
    cfg, conn, bundled: list, copied: set[Path], coll_dirs: set[Path],
    verbose: bool = True,
) -> dict:
    """Delete the bundled documents from the source archive (--move).

    Runs only after the bundle directory (including manifest.json) has been
    fully written, so the bundle is the backup. Removes:

    - the dropbox payload that was actually copied: for documents inside a
      collection that was bundled wholesale, every copied path under that
      collection (document files, selection files, encoders dir); for a
      single-document target, only the document itself (shared sidecars such
      as a collection's `palaeographer`/`editor`/`encoders/` are left for
      sibling documents). Stray files that were NOT bundled (no archive
      record) are never touched.
    - the library artifact folder and the database row for every bundled doc.
    """
    unit_paths = {u for _row, u in bundled}
    # A document's bibliographic sidecar moves with it: bundling removes the
    # document, and leaving its reference behind would orphan the file.
    for _row, u in bundled:
        base, stem = (u, u.name) if u.is_dir() else (u.parent, u.stem)
        for suffix in bibliography.SIDECAR_SUFFIXES:
            sidecar = base / f"{stem}{suffix}"
            if sidecar.exists():
                unit_paths.add(sidecar)
    covered = {c for c in coll_dirs if any(u != c and c in u.parents for u in unit_paths)}
    to_remove: set[Path] = set()
    if covered:
        for c in covered:
            for p in copied:
                if p == c or c in p.parents:
                    to_remove.add(p)
    else:
        to_remove = set(unit_paths)

    removed_paths = 0
    for p in sorted(to_remove, key=lambda x: -len(x.parts)):
        if p == cfg.dropbox or not p.exists():
            continue
        try:
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()
            removed_paths += 1
            if verbose:
                print(f"  - dropbox/{p.relative_to(cfg.dropbox)}", flush=True)
        except OSError as e:
            print(f"  ! could not remove dropbox/{p.relative_to(cfg.dropbox)}: {e}",
                  flush=True)
    # prune now-empty parent directories (never the dropbox root itself)
    for p in sorted(to_remove, key=lambda x: len(x.parts)):
        d = p if p.is_dir() else p.parent
        while d != cfg.dropbox and d.exists() and cfg.dropbox in d.parents:
            try:
                d.rmdir()
            except OSError:
                break
            d = d.parent

    docs = 0
    for row, _u in bundled:
        remove_library_artifact(cfg, row)
        db.delete_document(conn, row["id"])
        docs += 1
    conn.commit()
    # the bundle already carries a copy of these renders, so drop the source
    # cache (skipped when another live document still shares the content hash).
    for row, _u in bundled:
        remove_render_if_orphaned(cfg, conn, row["sha256"])
    return {"documents": docs, "dropbox_paths": removed_paths}


# --------------------------------------------------------------------------- import

def _files_identical(a: Path, b: Path) -> bool:
    """True when two regular files hold identical bytes."""
    try:
        if a.stat().st_size != b.stat().st_size:
            return False
        return a.read_bytes() == b.read_bytes()
    except OSError:
        return False


def _tree_identical(a: Path, b: Path) -> bool:
    """True when two directories hold the same relative files, byte for byte."""
    def rel_files(root: Path) -> dict[Path, Path]:
        return {p.relative_to(root): p for p in root.rglob("*") if p.is_file()}

    fa, fb = rel_files(a), rel_files(b)
    if set(fa) != set(fb):
        return False
    return all(_files_identical(fa[r], fb[r]) for r in fa)


def _install_defs(cfg, bundle_dir: Path, verbose: bool = True, *,
                  replace: bool = False) -> dict:
    """Install the definitions a bundle/hand-out carries into THIS archive.

    An existing definition is left untouched when it is byte-identical to the
    bundle's. When it DIFFERS:

    - ``replace=True`` — the bundle's copy wins. This is what a hand-out needs:
      its contract is that the worker resolves the OWNER's stages exactly, so a
      worker's own older filter/model must not win silently. That silent win is
      how a hand-out comes back carrying a different filter signature, gets
      reported stale, and is re-extracted on arrival.
    - ``replace=False`` (unbundle's contract) — this archive's copy is kept and
      reported under ``conflicts``; nothing is clobbered.

    Returns ``{"installed": …, "replaced": …, "conflicts": …}``, each mapping a
    definition kind to the names affected.
    """
    result: dict[str, dict[str, list[str]]] = {
        "installed": {}, "replaced": {}, "conflicts": {},
    }

    def _record(bucket: str, kind: str, name: str) -> None:
        result[bucket].setdefault(kind, []).append(name)

    def _handle_file(kind: str, src: Path, dst: Path) -> None:
        if not dst.exists():
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
            _record("installed", kind, dst.name)
            if verbose:
                print(f"  + def {kind}/{dst.name} installed", flush=True)
        elif _files_identical(src, dst):
            return
        elif replace:
            shutil.copy2(src, dst)
            _record("replaced", kind, dst.name)
            if verbose:
                print(f"  ~ def {kind}/{dst.name}: replaced with the hand-out's "
                      f"copy (it differed)", flush=True)
        else:
            _record("conflicts", kind, dst.name)
            if verbose:
                print(f"  ! def {kind}/{dst.name}: differs from the bundle; "
                      f"keeping this archive's copy", flush=True)

    targets = {
        "models": cfg.models_dir,
        "palaeographers": cfg.palaeographers_dir,
        "editors": cfg.editors_dir,
        "encoders": cfg.encoders_dir,
        "prompts": cfg.prompts,
    }
    # stage filters are directories (filter.py + filter.md), so they install
    # wholesale rather than file-by-file like the definitions above.
    fsrc = bundle_dir / "defs" / "filters"
    if fsrc.is_dir():
        for d in sorted(fsrc.iterdir()):
            if not d.is_dir():
                continue
            dst = cfg.filters_dir / d.name
            if not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(d, dst)
                _record("installed", "filters", d.name)
                if verbose:
                    print(f"  + def filters/{d.name} installed", flush=True)
            elif _tree_identical(d, dst):
                continue
            elif replace:
                shutil.rmtree(dst)
                shutil.copytree(d, dst)
                _record("replaced", "filters", d.name)
                if verbose:
                    print(f"  ~ def filters/{d.name}: replaced with the hand-out's "
                          f"copy (it differed)", flush=True)
            else:
                _record("conflicts", "filters", d.name)
                if verbose:
                    print(f"  ! def filters/{d.name}: differs from the bundle; "
                          f"keeping this archive's copy", flush=True)
    for kind, dst_dir in targets.items():
        src_dir = bundle_dir / "defs" / kind
        if not src_dir.is_dir():
            continue
        for f in sorted(src_dir.iterdir()):
            if f.is_file():
                _handle_file(kind, f, dst_dir / f.name)
    return result


def _copy_dropbox_payload(cfg, bundle_dir: Path, force: bool, verbose: bool = True) -> tuple[list[str], list[str]]:
    """Copy the bundle's dropbox payload into B. Returns (copied, skipped):
    files are skipped (not overwritten) when they already exist and --force
    is off."""
    copied: list[str] = []
    skipped: list[str] = []
    src_root = bundle_dir / "dropbox"
    if not src_root.is_dir():
        return copied, skipped
    for f in sorted(src_root.rglob("*")):
        if not f.is_file():
            continue
        rel = f.relative_to(src_root)
        dst = cfg.dropbox / rel
        if dst.exists() and not force:
            skipped.append(str(rel))
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(f, dst)
        copied.append(str(rel))
    if verbose:
        for r in copied:
            print(f"  + dropbox/{r}", flush=True)
        for r in skipped:
            print(f"  ~ dropbox/{r}: already present (--force to overwrite)", flush=True)
    return copied, skipped


def _pin_selections(cfg, target: Path, rel: Path, md: dict, verbose: bool = True) -> list[str]:
    """Ensure B resolves the recorded palaeographer/editor for an imported doc.

    Returns the list of pin files written. A pin is written ONLY when no
    selection file resolves the id in B (i.e. B would fall back to its active
    default); an existing selection file that resolves differently is a real
    conflict — reported, not overwritten."""
    pins: list[str] = []
    fdir = target if target.is_dir() else target.parent
    stem = target.stem
    dir_path = Path(md.get("dir_path") or "")

    def _pin_path(kind: str) -> Path:
        if dir_path and dir_path.parts:
            return cfg.dropbox / dir_path / kind
        return fdir / f"{stem}.{kind}"

    for kind, recorded in (("palaeographer", md.get("palaeographer")),
                           ("editor", md.get("editor"))):
        if not recorded:
            continue
        if kind == "palaeographer":
            rid, rsrc = resolve_palaeographer_id(stem, fdir, cfg.dropbox)
        else:
            rid, rsrc = resolve_editor_id(stem, fdir, cfg.dropbox)
        if rid == recorded:
            continue
        if rsrc is None:
            pin = _pin_path(kind)
            if not pin.exists():
                pin.write_text(recorded + "\n", encoding="utf-8")
                pins.append(str(pin.relative_to(cfg.dropbox)))
                if verbose:
                    print(f"  ~ {rel}: pinned {kind} {recorded} "
                          f"({pin.relative_to(cfg.dropbox)})", flush=True)
        elif verbose:
            print(f"  ! {rel}: B resolves {kind} {rid!r} but the record says "
                  f"{recorded!r}; a re-scan/edit would re-run this document", flush=True)
    return pins


def _import_document(cfg, conn, bundle_dir: Path, md: dict, embed_client, verbose: bool = True) -> dict | None:
    """Import one manifest document into B's DB and regenerate its outputs.
    Returns a summary dict, or a {'skipped': reason} dict when the document
    cannot be imported."""
    now = time.time()
    rel = Path(md["relpath"])
    target = cfg.dropbox / rel
    if not target.exists():
        print(f"  ! {rel}: file missing in the bundle/archive; skipping", flush=True)
        return {"skipped": "file missing"}

    sha = sha256_of_dir(target) if target.is_dir() else sha256_of(target)
    if sha != md.get("sha256"):
        print(f"  ! {rel}: content differs from the bundle (sha mismatch); "
              f"skipping (--force to overwrite from the bundle)", flush=True)
        return {"skipped": "content differs"}

    stat = target.stat()
    pal = md.get("palaeographer")
    ed = md.get("editor")
    # A bundle written on another platform (or by an older Windows build) may carry
    # a native-separator dir_path; store it POSIX-style like every other writer.
    md_dir = md.get("dir_path") or ""
    doc_id = db.add_document(
        conn, filename=md["filename"], path=str(target), sha256=sha,
        size_bytes=stat.st_size, mtime=stat.st_mtime, kind=md.get("kind"),
        now=now, dir_path=Path(md_dir).as_posix() if md_dir else "",
        palaeographer=pal, editor=ed,
    )
    db.set_document_status(conn, doc_id, "processing",
                           prompt_source=md.get("prompt_source"))
    conn.commit()

    # --- pin model selections so B resolves the SAME palaeographer/editor as A
    #     (otherwise `pha scan`/`pha edit` would see a resolution change and
    #     re-extract/re-edit). Done EARLY so the final status stamp leaves the
    #     document's updated_at newer than the pin files (a newer file in the
    #     prompt-selection chain would itself trigger re-extraction). Only
    #     write when no selection file resolves; an existing different
    #     selection is a real conflict, reported below.
    _pin_selections(cfg, target, rel, md, verbose=verbose)

    blib_dir = bundle_dir / "library" / Path(md.get("dir_path") or "") / md["slug"]
    pal = pal or "default"

    # --- pages (raw transcriptions) from transcription-<pal>/ files
    tdir = blib_dir / f"transcription-{pal}"
    if not tdir.is_dir():
        legacy = [d for d in blib_dir.glob("transcription*") if d.is_dir()]
        if legacy:
            tdir = legacy[0]
    pages_ok = 0
    if tdir.is_dir():
        for f in sorted(tdir.glob("*.md")):
            parsed = _parse_library_file(f)
            if not parsed:
                continue
            fm, body = parsed
            pno = fm.get("page")
            if pno is None:
                continue
            source_name = fm.get("source_name")
            if not source_name and f.stem != f"page-{int(pno):03d}":
                source_name = f.stem
            page_id = db.add_page(conn, doc_id, int(pno), source_name=source_name)
            if _is_waiting_stub(fm, body):
                # Keep the row (so the page number and source stem survive) but
                # leave it un-extracted: `add_page` defaults to 'pending' and
                # the document stays short of its page count, so a later
                # `pha scan` resumes it instead of skipping the document.
                continue
            db.set_page_result(conn, page_id, raw_text=body)
            if fm.get("reviewed"):
                conn.execute("UPDATE pages SET reviewed_at = ? WHERE id = ?", (now, page_id))
            pages_ok += 1
    conn.commit()

    # --- edits (editor output) from edited-<editor>[@<model>]/ files
    # The dir name carries the variant's identity: `edited-X` and `edited-X@Y`
    # are ONE variant (the bare name means the model was unknown at write time),
    # so parse the `@model` suffix off instead of storing it as part of the
    # editor id. Sorted order puts the bare dir first, so a qualified one wins
    # the row writes; the recorded model is what B should re-export with.
    editors: dict[str, str | None] = {}
    if blib_dir.is_dir():
        for edir in sorted(blib_dir.glob("edited-*")):
            if not edir.is_dir():
                continue
            parsed_variant = addresses.parse_variant(edir.name)
            if parsed_variant is None or parsed_variant[0] != "edited":
                continue
            editor, ed_model = parsed_variant[1], parsed_variant[2]
            if editor not in editors or ed_model:
                editors[editor] = ed_model
            for f in sorted(edir.glob("*.md")):
                parsed = _parse_library_file(f)
                if not parsed:
                    continue
                fm, body = parsed
                pno = fm.get("page")
                if pno is None:
                    continue
                page = conn.execute(
                    "SELECT id, raw_text FROM pages WHERE document_id = ? AND page_no = ?",
                    (doc_id, int(pno)),
                ).fetchone()
                if not page:
                    continue
                if _is_waiting_stub(fm, body):
                    continue  # a placeholder edit carries no text either
                db.set_page_edit(conn, page["id"], editor, text=body,
                                 raw_sha=_raw_sha(page["raw_text"] or ""))
                if fm.get("reviewed"):
                    conn.execute(
                        "UPDATE page_edits SET reviewed_at = ?, exported_at = ?, updated_at = ? "
                        "WHERE page_id = ? AND editor = ?",
                        (now, now, now, page["id"], editor),
                    )
    conn.commit()

    # --- structured records from records-<encoder>.json (carries created_at
    #     >= the pages' timestamps so `pha encode` sees them as current)
    encoders: set[str] = set()
    if blib_dir.is_dir():
        for rf in sorted(blib_dir.glob("records-*.json")):
            encoder = rf.name[len("records-"):-len(".json")]
            encoders.add(encoder)
            try:
                payload = json.loads(rf.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                print(f"  ! {rel}: unreadable {rf.name}; skipping records", flush=True)
                continue
            for kind, items in (payload.get("records") or {}).items():
                for item in items or []:
                    # the records file groups by the record's own kind; the
                    # DB kind column prefers that, with the group key as fallback.
                    rec_kind = (item or {}).get("kind") or (item or {}).get("class") or kind
                    db.add_record(conn, doc_id, encoder, rec_kind,
                                  json.dumps(item, ensure_ascii=False))
    # an encoder that ran but found nothing still counts as "done": keep a
    # records file with zero rows so `pha encode` does not re-run it.
    if blib_dir.is_dir():
        for cf in blib_dir.glob("concatenated-*.md"):
            encoders.add(cf.name[len("concatenated-"):-len(".md")])
    conn.commit()

    # --- status: done only when every carried page arrived; anything less
    #     stays pending/processing so a later `pha scan` resumes it.
    expected = md.get("page_count") or pages_ok
    if pages_ok == 0:
        status = "pending" if md.get("status") == "done" else (md.get("status") or "pending")
    else:
        status = "done" if pages_ok >= expected else "processing"
    db.set_document_status(conn, doc_id, status, prompt_source=md.get("prompt_source"))
    conn.commit()

    # --- regenerate library files in B: front matter now carries B's ids and
    #     paths, and exported_at is stamped (so `pha status` won't report the
    #     freshly written files as pending corrections).
    write_document_pages(cfg, conn, doc_id)
    for editor, ed_model in editors.items():
        write_edited_pages(cfg, conn, doc_id, editor, model=ed_model)
    for encoder in encoders:
        write_records_file(cfg, conn, doc_id, encoder)

    # --- index for search: chunks + FTS, embeddings best-effort (a missing
    #     embedding endpoint degrades to text-only, like `pha reindex`).
    n = 0
    try:
        n = index_document(cfg, conn, doc_id, embed_client=embed_client, verbose=False)
    except Exception as e:  # noqa: BLE001 - an index failure must not abort the import
        print(f"  ! {rel}: indexing failed ({e}); run `pha reindex` later", flush=True)
    conn.commit()

    if verbose:
        print(f"  + {rel} -> #{doc_id} ({status}, {pages_ok} pages, {n} chunks)", flush=True)
    return {
        "id": doc_id,
        "relpath": str(rel),
        "status": status,
        "pages": pages_ok,
        "chunks": n,
        "editors": sorted(editors),
        "encoders": sorted(encoders),
    }


def import_bundle(cfg, bundle_dir: Path, force: bool = False, verbose: bool = True) -> dict:
    """Import a pha bundle into the current archive. Existing documents are
    skipped unless --force (which replaces them). No model calls for the
    scan/edit stages; embeddings are best-effort."""
    bundle_dir = Path(bundle_dir)
    manifest_path = bundle_dir / "manifest.json"
    if not manifest_path.exists():
        raise FileNotFoundError(f"not a pha bundle (no manifest.json): {bundle_dir}")
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("format") != BUNDLE_FORMAT:
        raise ValueError(f"not a pha bundle (format {manifest.get('format')!r})")
    if manifest.get("version", 0) > BUNDLE_VERSION:
        raise ValueError(
            f"bundle version {manifest.get('version')} is newer than this pha "
            f"supports ({BUNDLE_VERSION}); update pha first"
        )

    # Importing indexes the documents it brings in, so the only model server
    # this job touches is the embedding model's.
    lock = locks.acquire(cfg, [locks.embed_key(cfg)], label="pha unbundle")
    if not lock.ok:
        reason = lock.reason()
        print(f"  {reason}", flush=True)
        return {"action": "skipped", "reason": reason}
    cfg.ensure_dirs()
    conn = db.connect(cfg.db_path)
    embed_client = ModelClient(cfg.embed_base_url, timeout_s=cfg.embed_timeout_s)
    try:
        defs_installed = _install_defs(cfg, bundle_dir, verbose=verbose)
        copied, skipped_files = _copy_dropbox_payload(cfg, bundle_dir, force, verbose=verbose)

        imported: list[dict] = []
        skipped_docs: list[str] = []
        for md in manifest.get("documents", []):
            rel = md.get("relpath")
            if not rel:
                continue
            target = cfg.dropbox / rel
            existing = db.get_document_by_path(conn, str(target))
            if existing is not None:
                if force:
                    remove_library_artifact(cfg, existing)
                    db.delete_document(conn, existing["id"])
                    conn.commit()
                    remove_render_if_orphaned(cfg, conn, existing["sha256"])
                else:
                    skipped_docs.append(rel)
                    if verbose:
                        print(f"  ~ {rel}: already in this archive (--force to replace)", flush=True)
                    continue
            res = _import_document(cfg, conn, bundle_dir, md, embed_client, verbose=verbose)
            if res is None:
                continue
            if "skipped" in res:
                skipped_docs.append(rel)
            else:
                imported.append(res)
        return {
            "action": "imported",
            "imported": imported,
            "skipped_documents": skipped_docs,
            "files_copied": copied,
            "files_skipped": skipped_files,
            "defs_installed": defs_installed,
        }
    finally:
        embed_client.close()
        conn.close()
        locks.release(lock)
