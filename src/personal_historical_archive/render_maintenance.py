"""Document-level render-cache maintenance: the reading-copy sweep and its report.

`render_cache.py` owns one folder's state and the JPEG re-encoding; this module
owns the decisions that need the database and the collection sidecars:

* which pages of a document are above the reading resolution (`status_report`);
* the sweep that reduces them, reading only the cached JPEGs (`downscale_document`);
* the warning printed when the disk runs low (`space_hint`).

The sweep resizes the image already in the cache, so a document whose source is
dataless on iCloud is not downloaded just to shrink a picture. The physical page
size needed for an exact target comes from `.render.json`; only an UNTRACKED
folder (written before that bookkeeping existed) is measured from the source
once, because a 300-dpi render capped at `max_image_px` cannot reveal its true
page size from its pixels alone. That first pass therefore opens each source
once — run it per collection if the sources are cloud-evicted.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pymupdf

from . import db, render_cache
from .config import Config
from .extract import is_supported
from .sidecar import effective_reading, effective_render, resolve_sidecar

# How many bytes a page keeps when its pixels are reduced to a target size.
# Measured on this archive (350 sampled pages): a 100-dpi copy keeps 0.28 of the
# model-resolution bytes, a 200-dpi copy 0.63 — close to (target_px/current_px)
# ** 1.1. Used only for the "about Y GiB" lines; the exact figure per document
# comes from `pha render --downscale --dry-run`.
SIZE_EXPONENT = 1.1


def surviving_share(state: dict, reading_dpi: int, max_px: int = 0) -> float | None:
    """Estimated fraction of the bytes a folder keeps at `reading_dpi`.

    Per page, from the recorded points and pixels: a page whose model
    resolution was capped barely shrinks at 200 dpi (a capped A4 is 2500 px and
    its 200-dpi copy 2339), while a small octavo drops a third. Averaging the
    per-page ratio keeps the estimate honest across a collection; `None` when
    the folder has no recorded page to compute from."""
    shares = []
    for entry in (state.get("pages") or {}).values():
        if not isinstance(entry, dict):
            continue
        pt = float(entry.get("pt") or 0)
        px = int(entry.get("px") or 0)
        if pt <= 0 or px <= 0:
            continue
        target = render_cache.target_px(pt, reading_dpi, max_px)
        if target < px:
            shares.append((target / px) ** SIZE_EXPONENT)
    return (sum(shares) / len(shares)) if shares else None


def doc_sidecar(cfg: Config, path: Path):
    """The merged pha.yaml for a document path (same rule as `ingest`)."""
    path = Path(path)
    if path.is_dir():
        return resolve_sidecar(cfg.dropbox, path)
    return resolve_sidecar(cfg.dropbox, path.parent, stem=path.stem)


def render_settings(cfg: Config, doc) -> tuple[int, int, int]:
    return effective_render(cfg, doc_sidecar(cfg, Path(doc["path"] or "")))


def reading_settings(cfg: Config, doc) -> tuple[int, int, int]:
    return effective_reading(cfg, doc_sidecar(cfg, Path(doc["path"] or "")))


def _render_dir(cfg: Config, doc) -> Path | None:
    sha = doc["sha256"] or ""
    return (cfg.renders / sha) if sha else None


def _page_images(rdir: Path, rows) -> list[tuple[int, Path]]:
    """(page_no, image path) pairs that actually exist in the folder."""
    out: list[tuple[int, Path]] = []
    if rows:
        for r in rows:
            n = int(r["page_no"])
            p = render_cache.page_image(rdir, n, r["source_name"])
            if p.is_file():
                out.append((n, p))
        return out
    # no page rows yet (a received document rendered before its first scan):
    # fall back to the files in page order.
    for i, p in enumerate(render_cache.image_files(rdir), 1):
        out.append((i, p))
    return out


def _source_points(path: Path, pages: list[int]) -> dict[int, float]:
    """Long edge in POINTS for the named pages, read from the source once.

    Only called for images the cache has no record of; a failure is not fatal —
    those pages are reported and left alone rather than resized on a guess."""
    out: dict[int, float] = {}
    try:
        if path.is_dir():
            images = [f for f in sorted(path.iterdir())
                      if f.is_file() and not f.name.startswith(".") and is_supported(f.name)]
            for n in pages:
                if 1 <= n <= len(images):
                    with pymupdf.open(str(images[n - 1])) as d:
                        r = d[0].rect
                    out[n] = max(r.width, r.height)
        else:
            with pymupdf.open(str(path)) as d:
                for n in pages:
                    if 1 <= n <= d.page_count:
                        r = d[n - 1].rect
                        out[n] = max(r.width, r.height)
    except Exception:  # noqa: BLE001 - a bad source must not break the sweep
        return out
    return out


# ----------------------------------------------------------------------- sweep


def downscale_document(cfg: Config, conn, doc, *, to_dpi: int | None = None,
                       dry_run: bool = False, sample_pages: int = 3) -> dict:
    """Reduce one document's page images to its reading resolution.

    `to_dpi` overrides the configured `reading_dpi` (never above the collection's
    `render_dpi`). With `dry_run` nothing is written: up to `sample_pages`
    changed images are re-encoded in memory and the saving is extrapolated over
    the images that would change.

    Safe to interrupt: each replacement is atomic and the state file is written
    every hundred pages, so a killed sweep leaves a truthful (if mixed) cache."""
    doc_id = int(doc["id"])
    name = doc["filename"]
    rdir = _render_dir(cfg, doc)
    if rdir is None or not rdir.is_dir():
        return {"doc_id": doc_id, "filename": name, "action": "skipped",
                "reason": "no render folder", "before": 0, "saved": 0}
    render_dpi, _render_max, _ = render_settings(cfg, doc)
    read_dpi, read_max, read_quality = reading_settings(cfg, doc)
    if to_dpi:
        target_dpi = min(int(render_dpi), int(to_dpi))
    else:
        target_dpi = int(read_dpi)
    if target_dpi <= 0:
        return {"doc_id": doc_id, "filename": name, "action": "skipped",
                "reason": "reading reduction disabled", "before": 0, "saved": 0}
    if target_dpi >= int(render_dpi) and not to_dpi:
        return {"doc_id": doc_id, "filename": name, "action": "skipped",
                "reason": "already at the render resolution", "before": 0, "saved": 0}

    state = render_cache.load(rdir)
    items = _page_images(rdir, db.get_pages(conn, doc_id))
    if not items:
        return {"doc_id": doc_id, "filename": name, "action": "skipped",
                "reason": "no images", "before": 0, "saved": 0}
    # Page size for images the cache never recorded: measure the source once,
    # for those pages only.
    unrecorded = [n for n, _p in items if render_cache.page_entry(state, n) is None]
    points = _source_points(Path(doc["path"] or ""), unrecorded) if unrecorded else {}

    before = after = changed = skipped = failed = 0
    ratios: list[float] = []
    for n, img in items:
        entry = render_cache.page_entry(state, n)
        size = img.stat().st_size
        if entry and entry.get("pt"):
            pt = float(entry["pt"])
            cur_px = int(entry.get("px") or 0)
        else:
            pt = points.get(n) or 0.0
            dims = render_cache.image_size(img)
            cur_px = max(dims) if dims else 0
        if pt <= 0 or cur_px <= 0:
            failed += 1
            continue
        target_px = render_cache.target_px(pt, target_dpi, read_max)
        if cur_px <= target_px:
            skipped += 1
            continue
        changed += 1
        before += size
        if dry_run:
            if len(ratios) < max(1, sample_pages):
                r = render_cache.downscale_image(img, target_px, read_quality, write=False)
                if r["old_bytes"]:
                    ratios.append(r["bytes"] / r["old_bytes"])
        else:
            r = render_cache.downscale_image(img, target_px, read_quality, write=True)
            after += r["bytes"]
            render_cache.note_page(state, n, pt, target_dpi, r["px"])
            if changed % 100 == 0:
                state["bytes"] = render_cache.folder_bytes(rdir)
                render_cache.save(rdir, state)

    if dry_run:
        ratio = (sum(ratios) / len(ratios)) if ratios else 1.0
        saved = int(before * (1.0 - ratio))
        estimated = True
    else:
        if changed:
            state["bytes"] = render_cache.folder_bytes(rdir)
            render_cache.save(rdir, state)
        saved = before - after
        estimated = False
    return {"doc_id": doc_id, "filename": name, "action": "downscaled" if changed else "skipped",
            "reason": "" if changed else "already at the reading resolution",
            "pages": changed, "skipped": skipped, "failed": failed,
            "before": before, "after": after, "saved": saved, "estimated": estimated,
            "target_dpi": target_dpi}


# ----------------------------------------------------------------------- report


def _summarise(cfg: Config, conn, sizes: bool = True) -> dict:
    """Per-document sizes and states, plus the sweep's candidates.

    `sizes=False` is the cheap pass used by the scan/status HINT: it reads each
    folder's `.render.json` (303 small files) instead of stat-ing every image,
    and uses the size recorded there when the cache has one. An untracked
    folder has no recorded size, so `candidate_bytes_exact` is False and the
    hint reports a count instead of a fabricated number."""
    docs = conn.execute(
        "SELECT id, filename, path, sha256, page_count FROM documents ORDER BY id"
    ).fetchall()
    # Resolving a sidecar walks (and validates) the whole pha.yaml chain. Every
    # document in a collection resolves to the same sidecar unless it has its
    # own `<stem>.pha.yaml`, so cache per directory for this pass only.
    sidecars: dict[Path, object] = {}
    buckets: dict[str, dict] = {}
    candidates = 0
    candidate_bytes = 0
    candidate_saved = 0
    candidate_exact = True
    images = 0
    total_bytes = 0
    for doc in docs:
        rdir = _render_dir(cfg, doc)
        path = Path(doc["path"] or "")
        own = (not path.is_dir()) and (path.parent / f"{path.stem}.pha.yaml").is_file()
        if own:
            sidecar = doc_sidecar(cfg, path)
        elif path.parent in sidecars:
            sidecar = sidecars[path.parent]
        else:
            sidecar = sidecars[path.parent] = doc_sidecar(cfg, path)
        render_dpi, _render_max, _q = effective_render(cfg, sidecar)
        read_dpi, read_max, _rq = effective_reading(cfg, sidecar)
        render_dpi = int(render_dpi); read_dpi = int(read_dpi)
        reducible = read_dpi > 0 and read_dpi < render_dpi
        if rdir is None or not rdir.is_dir():
            bucket = "no images"
            size = 0
            n_images = 0
        else:
            state = render_cache.load(rdir)
            if sizes:
                files = render_cache.image_files(rdir)
                n_images = len(files)
                size = sum(p.stat().st_size for p in files)
            else:
                n_images = 0
                size = int(state.get("bytes") or 0)
            # Classify by the PAGES' resolution, not by coverage: a folder
            # missing a page record is still "at the reading resolution" if
            # every recorded page is at or below it.
            pages = [e for e in (state.get("pages") or {}).values()
                     if isinstance(e, dict)]
            if not reducible:
                bucket = "reduction off"
            elif not pages:
                bucket = "untracked"
            elif any(int(e.get("dpi") or 0) > read_dpi for e in pages):
                bucket = "above reading"
            else:
                bucket = "reading copy"
        images += n_images
        total_bytes += size
        b = buckets.setdefault(bucket, {"docs": 0, "bytes": 0})
        b["docs"] += 1
        b["bytes"] += size
        if reducible and bucket in ("above reading", "untracked"):
            candidates += 1
            candidate_bytes += size
            share = None
            if bucket != "untracked":
                share = surviving_share(state, read_dpi, read_max)
            if share is None or size <= 0:
                candidate_exact = False
            else:
                candidate_saved += int(size * (1.0 - share))
    return {"buckets": buckets, "documents": len(docs), "images": images,
            "bytes": total_bytes, "candidates": candidates,
            "candidate_bytes": candidate_bytes,
            "candidate_saved": candidate_saved,
            "candidate_bytes_exact": candidate_exact}


def _gib(n: int | float) -> str:
    return f"{n / 2**30:.1f} GiB"


def _freed(n: int | float) -> str:
    """A saving, worded honestly when it rounds below a tenth of a GiB."""
    v = n / 2**30
    return "less than 0.1 GiB" if 0 < v < 0.05 else _gib(n)


def status_report(cfg: Config, conn) -> str:
    """The `pha render --status` text."""
    s = _summarise(cfg, conn)
    root = cfg.renders if cfg.renders.exists() else cfg.archive_dir
    free = shutil.disk_usage(root).free
    lines = [
        f"render cache: {_gib(s['bytes'])} in {s['images']:,} image(s) — "
        f"{s['documents']} document(s)",
    ]
    order = ["reading copy", "above reading", "untracked", "reduction off", "no images"]
    labels = {
        "reading copy": "at the reading resolution",
        "above reading": "ABOVE the reading resolution",
        "untracked": "no .render.json (state unknown)",
        "reduction off": "no reduction applicable",
        "no images": "no page images",
    }
    for key in order:
        b = s["buckets"].get(key)
        if not b:
            continue
        lines.append(f"  {labels[key]:34} {b['docs']:4} doc(s)  {_gib(b['bytes']):>10}")
    lines.append(f"free disk: {_gib(free)}")
    if s["candidates"]:
        line = (f"`pha render --downscale --all` would reduce {s['candidates']} "
                f"document(s) ({_gib(s['candidate_bytes'])})")
        if s["candidate_saved"] > 0:
            line += f"; roughly {_freed(s['candidate_saved'])} freed"
        if not s["candidate_bytes_exact"]:
            line += " — some folders have no recorded pages, so the saving is not estimated"
        lines.append(line + " — run with --dry-run for the exact figure")
    else:
        lines.append("every document with a reduction configured is already at its "
                     "reading resolution")
    return "\n".join(lines)


def _cached_images(rdir: Path) -> int:
    """Page images present in one `renders/<sha256>` folder (dot-files excluded)."""
    try:
        return sum(1 for f in rdir.iterdir()
                   if f.is_file() and not f.name.startswith("."))
    except OSError:
        return 0


def render_missing_documents(cfg: Config, conn) -> list[dict]:
    """`done` documents whose render cache holds no page image at all.

    The image twin of `ingest.library_missing_documents`: once a document is
    finished, nothing re-derives `renders/<sha256>/`, so a cache that was pruned
    to free disk — or never rebuilt after a hand-over shipped text only —
    stays missing silently. `pha serve` then shows a page with its text and no
    picture, and the only trace is `pha render --status`'s aggregate count,
    which names nothing. `pha status` reports it per document so the loss
    surfaces without opening the one page that would reveal it.

    A document still `processing` is deliberately NOT reported: handed out
    before its first scan, it has no images here by design (the 2026-12-14
    hand-over batches). Cheap enough for `pha status`: one `listdir` per
    finished document, each a single flat folder.
    """
    rows = conn.execute(
        "SELECT id, filename, path, dir_path, sha256, page_count FROM documents "
        "WHERE status = 'done' ORDER BY id"
    ).fetchall()
    out: list[dict] = []
    for r in rows:
        pages = int(r["page_count"] or 0)
        sha = str(r["sha256"] or "")
        if pages <= 0 or not sha:
            continue
        if _cached_images(Path(cfg.renders) / sha):
            continue
        out.append({"id": int(r["id"]), "filename": r["filename"],
                    "dir_path": r["dir_path"] or "", "pages": pages})
    return out


def missing_renders_report(cfg: Config, conn) -> str:
    """The `pha render --status --missing` text: the documents, named."""
    docs = render_missing_documents(cfg, conn)
    if not docs:
        return "no page images missing: every finished document has its render cache"
    total = sum(d["pages"] for d in docs)
    lines = [f"no page images: {len(docs)} document(s), {total:,} page(s) — "
             "each rebuilds from its own source, no model call"]
    for d in sorted(docs, key=lambda m: (-m["pages"], m["id"])):
        where = (str(Path(d["dir_path"]) / d["filename"])
                 if d["dir_path"] else d["filename"])
        lines.append(f"  #{d['id']:<5d} {d['pages']:>5d} p  {where}")
        lines.append(f"           rebuild: pha render --doc {d['id']}")
    return "\n".join(lines)


def space_hint(cfg: Config, conn=None) -> str | None:
    """The one-line warning printed when disk space is scarce, or None."""
    low_gb = int(getattr(cfg, "disk_low_gb", 0) or 0)
    if low_gb <= 0:
        return None
    root = cfg.renders if cfg.renders.exists() else cfg.archive_dir
    try:
        free = shutil.disk_usage(root).free
    except OSError:
        return None
    if free >= low_gb * 2**30:
        return None
    own = conn is None
    if own:
        conn = db.connect(cfg.db_path, readonly=True)
    try:
        s = _summarise(cfg, conn, sizes=False)
    finally:
        if own:
            conn.close()
    if not s["candidates"]:
        return None
    if s["candidate_bytes_exact"] and s["candidate_saved"] > 0:
        return (f"disk: {_gib(free)} free; {s['candidates']} document(s) still hold "
                f"full-resolution page images ({_gib(s['candidate_bytes'])}) — "
                f"`pha render --downscale --all` would free about "
                f"{_freed(s['candidate_saved'])}")
    return (f"disk: {_gib(free)} free; {s['candidates']} document(s) still hold "
            f"full-resolution page images — `pha render --status` sizes them and "
            f"`pha render --downscale --all` reduces them to the reading resolution")
