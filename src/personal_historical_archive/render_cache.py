"""The always-local reading copy of the page-image cache.

`renders/<sha>/` is a derived cache of page images. It serves the *reader*
(`pha serve`, the PHA view plugin, an agent asking "show me the original"), not
the palaeographer: the scan re-renders the pages it is about to read at the
collection's `render_dpi` (300 in most collections), so the cache may be reduced
to a much smaller reading resolution (`render.reading_dpi`, default 100) once a
document's text is settled.

To do that safely the cache must remember what each image is. Every folder may
carry a `.render.json`:

    {
      "schema": 1,
      "updated": 1764000000.0,
      "pages": {
        "7":  {"pt": 842.0, "dpi": 100, "px": 1169},
        "8":  {"pt": 842.0, "dpi": 300, "px": 2500}
      }
    }

`pt` is the page's LONG EDGE IN POINTS — its physical size, independent of the
resolution it was rendered at. It is what makes a correct reading target
possible: a page whose 300-dpi render was capped at `max_image_px` looks the
same size as a genuinely small page, so scaling "current px by the dpi ratio"
would undershoot. From `pt` the target is exact:

    target_px = min(round(pt * target_dpi / 72), max_image_px)

The file is dot-prefixed on purpose: `ingest._render_image_count()` counts
every non-hidden file as a page image, so a visible `render.json` would make a
half-rendered folder look complete.

A folder with no `.render.json` is "untracked" — a cache written before this
bookkeeping existed. An untracked image is treated as possibly under-resolved:
a scan re-renders the pages it reads, and the downscale sweep derives `pt` from
the source once and records it.

Nothing here reads or writes the database; the document-level operations live in
`render_maintenance.py`.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pymupdf

STATE_NAME = ".render.json"
SCHEMA = 1
IMAGE_SUFFIXES = {".jpg", ".jpeg"}


# --------------------------------------------------------------------------- state


def state_path(rdir: Path) -> Path:
    return Path(rdir) / STATE_NAME


def load(rdir: Path) -> dict:
    """The folder's state, or an empty one (missing/unreadable is not an error)."""
    empty = {"schema": SCHEMA, "pages": {}}
    p = state_path(rdir)
    if not p.is_file():
        return empty
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return empty
    if not isinstance(data, dict) or not isinstance(data.get("pages"), dict):
        return empty
    data.setdefault("schema", SCHEMA)
    return data


def save(rdir: Path, state: dict) -> None:
    """Write the state atomically: a reader never sees a half-written file."""
    rdir = Path(rdir)
    rdir.mkdir(parents=True, exist_ok=True)
    state["schema"] = SCHEMA
    state["updated"] = time.time()
    tmp = rdir / (STATE_NAME + ".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    os.replace(tmp, state_path(rdir))


def page_entry(state: dict, page_no: int) -> dict | None:
    e = (state.get("pages") or {}).get(str(int(page_no)))
    return e if isinstance(e, dict) else None


def note_page(state: dict, page_no: int, pt: float, dpi: int, px: int) -> None:
    """Record what an image is, in place (caller saves the state)."""
    state.setdefault("pages", {})[str(int(page_no))] = {
        "pt": round(float(pt), 2),
        "dpi": int(dpi),
        "px": int(px),
    }


# ----------------------------------------------------------------------- geometry


def target_px(pt: float, dpi: int, max_px: int = 0) -> int:
    """Pixel long edge a page of `pt` points gets at `dpi`, honouring the cap."""
    px = int(round(float(pt) * int(dpi) / 72.0))
    cap = int(max_px or 0)
    return min(px, cap) if cap > 0 else px


def needs_render(state: dict, page_no: int, path: Path, dpi: int, max_px: int = 0) -> bool:
    """Does this page need (re-)rendering before a model may read it?

    True when the image is missing, when the folder has no record of it, or when
    its recorded pixel size is below what the collection's settings would
    produce now. An image at or above the target is reused even if its nominal
    dpi differs (a capped render is the normal case)."""
    p = Path(path)
    if not p.is_file():
        return True
    e = page_entry(state, page_no)
    if e is None:
        return True
    pt = e.get("pt")
    if pt:
        target = target_px(float(pt), dpi, max_px)
    else:
        target = 0
    px = int(e.get("px") or 0)
    if target:
        return px < target
    return int(e.get("dpi") or 0) < int(dpi)


def doc_state(state: dict, total_pages: int, reading_dpi: int) -> str:
    """How a whole folder compares with its reading target.

    One of: `off` (no reduction configured), `unknown` (no state file),
    `partial` (fewer recorded pages than the document has), `reading` (every
    page at or below the target), `full` (every page above it) or `mixed`.
    """
    if int(reading_dpi) <= 0:
        return "off"
    pages = state.get("pages") or {}
    if not pages:
        return "unknown"
    if total_pages and len(pages) < int(total_pages):
        return "partial"
    above = sum(1 for e in pages.values()
                if isinstance(e, dict) and int(e.get("dpi") or 0) > int(reading_dpi))
    if above == 0:
        return "reading"
    if above == len(pages):
        return "full"
    return "mixed"


# -------------------------------------------------------------------------- images


def image_files(rdir: Path) -> list[Path]:
    """The page images of one cache folder (hidden bookkeeping excluded)."""
    d = Path(rdir)
    if not d.is_dir():
        return []
    return sorted(p for p in d.iterdir()
                  if p.is_file() and not p.name.startswith(".")
                  and p.suffix.lower() in IMAGE_SUFFIXES)


def page_image(rdir: Path, page_no: int, source_name: str | None = None) -> Path:
    """The image file for one page, following the cache's naming rule.

    A directory-of-images document is named after its source image stem, a PDF
    after the absolute page index. `render_document` and `addresses.render_path`
    use the same rule."""
    base = f"{source_name}.jpg" if source_name else f"p{int(page_no):03d}.jpg"
    return Path(rdir) / base


def image_size(path: Path) -> tuple[int, int] | None:
    """(width, height) from a JPEG header, without decoding the image.

    The cache is JPEG-only (`render_document` always encodes JPEG), so walking
    the marker segments to the first SOF is enough. Only the header is read."""
    try:
        with open(path, "rb") as fh:
            if fh.read(2) != b"\xff\xd8":
                return None
            while True:
                b = fh.read(1)
                if not b:
                    return None
                if b != b"\xff":
                    continue
                marker = fh.read(1)
                while marker == b"\xff":  # fill bytes
                    marker = fh.read(1)
                if not marker:
                    return None
                m = marker[0]
                if m in (0xD8, 0x01) or 0xD0 <= m <= 0xD7:  # standalone markers
                    continue
                if m in (0xD9, 0xDA):  # EOI / start of scan: no dimensions ahead
                    return None
                raw = fh.read(2)
                if len(raw) < 2:
                    return None
                seg = int.from_bytes(raw, "big")
                if seg < 2:
                    return None
                if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):
                    body = fh.read(5)  # precision, height, width
                    if len(body) < 5:
                        return None
                    h = int.from_bytes(body[1:3], "big")
                    w = int.from_bytes(body[3:5], "big")
                    return (w, h) if w and h else None
                fh.seek(seg - 2, 1)
    except OSError:
        return None


def downscale_image(path: Path, target_long_px: int, jpeg_quality: int = 88,
                    write: bool = True) -> dict:
    """Re-encode one JPEG at `target_long_px` on its long edge.

    The image is opened through PyMuPDF as a one-page document, so the resize is
    a proper resample and needs no extra dependency (Pillow is not installed).
    Nothing else is consulted: the reduction never touches the source PDF, which
    matters when that PDF is dataless on iCloud.

    Returns {"px", "bytes", "old_bytes"}. With `write=False` the new bytes are
    produced and measured but not written (the `--dry-run` estimate)."""
    p = Path(path)
    old_bytes = p.stat().st_size
    doc = pymupdf.open(str(p))
    try:
        page = doc[0]
        long_pt = max(page.rect.width, page.rect.height)
        if long_pt <= 0:
            raise ValueError(f"cannot determine the page size of {p}")
        zoom = float(target_long_px) / long_pt
        pix = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
        blob = pix.tobytes("jpeg", jpg_quality=int(jpeg_quality))
        px = max(pix.width, pix.height)
    finally:
        doc.close()
    if write:
        # Dot-prefixed: `ingest._render_image_count()` counts every NON-hidden
        # file as a page image, so a visible temporary file would make a folder
        # look complete one image early to a concurrent scan.
        tmp = p.with_name("." + p.name + ".tmp")
        tmp.write_bytes(blob)
        os.replace(tmp, p)
    return {"px": px, "bytes": len(blob), "old_bytes": old_bytes}


def folder_bytes(rdir: Path) -> int:
    """Bytes of the page images in one folder (bookkeeping excluded)."""
    return sum(p.stat().st_size for p in image_files(rdir))
