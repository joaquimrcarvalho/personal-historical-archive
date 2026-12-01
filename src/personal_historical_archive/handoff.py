"""Two-machine hand-over: lend a document, take the results back.

The archive machine can sleep for hours while a second, always-on machine does
the work. This module implements that round trip:

    pha handoff out    <targets> -o DIR    # lease + export (archive machine)
    pha handoff in     DIR                 # import + resume    (worker machine)
    pha handoff work   DIR                 # scan -> edit -> encode (worker)
    pha handoff back   DIR -o DIR2         # build the result    (worker)
    pha handoff fetch  DIR2                # apply in place      (archive)
    pha handoff status / cancel            # what is out, and releasing it

The payload is a directory; moving it (a shared folder, a USB stick, a zip —
whichever the owner finds easiest) is the user's business, and **no ssh, remote
login or open port is involved in any part of it**. Both machines are awake at
hand-out and at fetch by definition, which is what makes a file-based lease
sufficient.

Design of record: `enhancements/pha-handoff-enhancement-request.md`. Two
properties drive most of the code:

- **Identity is content, never ids.** Documents join on `sha256` (+ `relpath`
  as a human cross-check), so a returned result updates the local document in
  place: same `documents.id`, same slug, same citations. The worker's ids are
  meaningless here and are discarded on apply.
- **A `*waiting*` stub is the absence of a page, not content.** A partially
  processed document exports its un-extracted pages as stubs; they must never
  be imported as text (see `bundle._is_waiting_stub`), so the document stays
  short of its page count and the ordinary resume path finishes it.
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import db
from .bundle import (
    _copy_dropbox_payload,
    _raw_sha,
    _document_units,
    _install_defs,
    _is_waiting_stub,
    _parse_library_file,
    _resolve_target,
    export_bundle,
)
from . import locks
from .config import Config
from .extract import page_count
from .ingest import (_configured_filters_signature, _raw_sha, _resolve_library_dir,
                     index_document, is_supported, render_document_pages, sha256_of,
                     sha256_of_dir, write_document_pages, write_edited_pages)
from .sidecar import resolve_sidecar, resolve_stages

HANDOFF_FORMAT = "pha-handoff"
HANDOFF_VERSION = 1

MANIFEST_NAME = "handoff.json"
RESULT_NAME = "handoff-result.json"

STATE_OUT = "out"
STATE_IN = "in"          # this machine RECEIVED the document to work on (the worker)
STATE_APPLIED = "applied"
STATE_CANCELLED = "cancelled"


class HandoffError(RuntimeError):
    """A hand-off could not be created, imported or applied."""


# --------------------------------------------------------------------------- lease

def handoff_dir(cfg: Config) -> Path:
    """Where this archive records what it has lent out.

    `<archive>/.pha/` is the machine-local, gitignored area that also holds
    `location.json`. A lease is a fact about THIS machine's copy — it must not
    travel inside the archive, so it lives here and not in `library/`.
    """
    return cfg.archive_dir / ".pha" / "handoffs"


def lease_path(cfg: Config, handoff_id: str) -> Path:
    return handoff_dir(cfg) / f"{handoff_id}.json"


@dataclass
class Lease:
    """One hand-out: what is out, to whom, and since when."""

    handoff_id: str
    worker: str = ""
    state: str = STATE_OUT
    created_at: float = 0.0
    documents: list[dict] = field(default_factory=list)  # {sha256, relpath, doc_id}

    def shas(self) -> set[str]:
        return {d["sha256"] for d in self.documents if d.get("sha256")}

    def age_s(self, now: float | None = None) -> float:
        if not self.created_at:
            return 0.0
        return max(0.0, (now or time.time()) - self.created_at)


def new_handoff_id(label: str = "", taken: set[str] | None = None) -> str:
    """A sortable, UNIQUE id, e.g. `DI-vol04-20260920T2130Z`.

    The stamp is minute-resolution, which is not unique enough: handing the
    same collection out twice within a minute (a retry after a mistake, or two
    documents in sequence) would reuse the id and the second lease would
    overwrite the first. `taken` disambiguates with a numeric suffix.
    """
    stamp = time.strftime("%Y%m%dT%H%MZ", time.gmtime())
    base = "".join(
        c if (c.isalnum() or c in "-_") else "-" for c in (label or "handoff")
    ).strip("-")
    stem = f"{base or 'handoff'}-{stamp}"
    if not taken or stem not in taken:
        return stem
    n = 2
    while f"{stem}-{n}" in taken:
        n += 1
    return f"{stem}-{n}"


def write_lease(cfg: Config, lease: Lease) -> Path:
    d = handoff_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    p = lease_path(cfg, lease.handoff_id)
    payload = {
        "format": HANDOFF_FORMAT,
        "version": HANDOFF_VERSION,
        "handoff_id": lease.handoff_id,
        "state": lease.state,
        "worker": lease.worker,
        "created_at": lease.created_at or time.time(),
        "documents": lease.documents,
    }
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    return p


def _lease_from_payload(payload: dict) -> Lease:
    return Lease(
        handoff_id=str(payload.get("handoff_id") or ""),
        worker=str(payload.get("worker") or ""),
        state=str(payload.get("state") or STATE_OUT),
        created_at=float(payload.get("created_at") or 0.0),
        documents=list(payload.get("documents") or []),
    )


def read_lease(cfg: Config, handoff_id: str) -> Lease | None:
    p = lease_path(cfg, handoff_id)
    if not p.exists():
        return None
    try:
        return _lease_from_payload(json.loads(p.read_text(encoding="utf-8")))
    except (OSError, json.JSONDecodeError, ValueError):
        return None


def active_leases(cfg: Config) -> list[Lease]:
    """Every hand-out still OUT (applied/cancelled ones are history)."""
    d = handoff_dir(cfg)
    if not d.is_dir():
        return []
    out: list[Lease] = []
    for f in sorted(d.glob("*.json")):
        lease = read_lease(cfg, f.stem)
        if lease is not None and lease.state == STATE_OUT:
            out.append(lease)
    return out


def leased_shas(cfg: Config) -> dict[str, Lease]:
    """{sha256: Lease} for every document currently out on hand-over.

    The pipeline consults this to skip a lent document. Keyed by content
    because that is the only identity that means the same on both machines.
    """
    out: dict[str, Lease] = {}
    for lease in active_leases(cfg):
        for sha in lease.shas():
            out.setdefault(sha, lease)
    return out


def incoming_leases(cfg: Config) -> list[Lease]:
    """Hand-outs this archive RECEIVED and is still working on (the worker side).

    Written by `import_handoff`. An incoming marker is NOT an active out-lease:
    the pipeline must still process these documents here (the yes/no question
    "may I work on it" differs from "must I embed it"), so `active_leases` and
    `leased_shas` deliberately ignore it. What it drives is the index rule —
    the OWNER embeds when it applies the result, so embedding here duplicates
    hours of work (gap G1). `pha handoff cancel <id>` releases the marker and
    makes the document indexable here again.
    """
    d = handoff_dir(cfg)
    if not d.is_dir():
        return []
    out: list[Lease] = []
    for f in sorted(d.glob("*.json")):
        lease = read_lease(cfg, f.stem)
        if lease is not None and lease.state == STATE_IN:
            out.append(lease)
    return out


def incoming_shas(cfg: Config) -> dict[str, Lease]:
    """{sha256: Lease} for documents received here for a hand-over."""
    out: dict[str, Lease] = {}
    for lease in incoming_leases(cfg):
        for sha in lease.shas():
            out.setdefault(sha, lease)
    return out


def incoming_for_document(cfg: Config, doc) -> Lease | None:
    """The incoming hand-over holding this document (a row or a dict), if any."""
    sha = (doc["sha256"] if doc is not None else None) or ""
    return incoming_shas(cfg).get(str(sha)) if sha else None


def lease_for_document(cfg: Config, doc, conn=None) -> Lease | None:
    """The active lease holding this document, if any.

    `doc` is a document row (or a dict with `sha256`); `conn` is unused and
    accepted so call sites in the pipeline can pass their connection without
    special-casing.
    """
    if doc is None:
        return None
    try:
        sha = doc["sha256"]
    except (TypeError, KeyError, IndexError):
        return None
    return leased_shas(cfg).get(sha)


def release(cfg: Config, handoff_id: str, state: str) -> Lease:
    lease = read_lease(cfg, handoff_id)
    if lease is None:
        raise HandoffError(f"no hand-off {handoff_id!r} recorded in this archive")
    lease.state = state
    write_lease(cfg, lease)
    return lease


def _fmt_age(seconds: float) -> str:
    if seconds < 3600:
        return f"{int(seconds // 60)} min"
    if seconds < 86400:
        return f"{seconds / 3600:.1f} h"
    return f"{seconds / 86400:.1f} d"


def status_lines(cfg: Config) -> list[str]:
    """Human-readable 'what is out' lines (also feeds `pha status`)."""
    leases = active_leases(cfg)
    if not leases:
        return []
    lines: list[str] = []
    now = time.time()
    for lease in leases:
        where = f" to {lease.worker}" if lease.worker else ""
        lines.append(
            f"{lease.handoff_id}{where} — {len(lease.documents)} document(s), "
            f"out {_fmt_age(lease.age_s(now))}"
        )
        for d in lease.documents:
            lines.append(f"    {d.get('relpath') or (d.get('sha256') or '?')[:12]}")
    return lines


# ------------------------------------------------------------------ hand-out (out)

def _label_for(target: str) -> str:
    name = Path(str(target).rstrip("/")).name
    return name or "handoff"


def _doc_sha(cfg: Config, path: Path) -> str:
    return sha256_of_dir(path) if path.is_dir() else sha256_of(path)


def _supported_image_count(unit: Path) -> int:
    """The pages a directory-of-images document will have: its supported images."""
    return sum(1 for f in unit.iterdir()
               if f.is_file() and not f.name.startswith(".") and is_supported(f.name))


def _register_document(cfg: Config, conn, unit: Path, sha: str | None = None) -> int:
    """Create the archive record for a document that has none — a COLD START.

    A hand-out needs a `documents` row for two reasons: `export_bundle` only
    carries registered documents, and the lease is looked up *through* the row
    (`_leased_document`), so without one a local `pha scan` could not even see
    that the document is out on hand-over.

    This is ONLY the registration half of `ingest_file`: identity, the resolved
    stage ids and the real page count, left `processing` with no pages. It never
    renders and never transcribes — that is the worker's job.
    """
    if unit.is_dir():
        kind = "dir"
        total = _supported_image_count(unit)
    else:
        kind = "pdf" if unit.suffix.lower() == ".pdf" else "image"
        try:
            total = page_count(unit) if kind == "pdf" else 1
        except Exception:  # noqa: BLE001 - an unreadable source: the worker decides
            total = 0
    sha = sha or (sha256_of_dir(unit) if unit.is_dir() else sha256_of(unit))
    stat = unit.stat()
    try:
        # dir_path is a POSIX-style collection key (see db._dir_clause and the
        # migrate() repair): never the separators of this platform.
        rel_dir = unit.parent.relative_to(cfg.dropbox).as_posix()
    except ValueError:
        rel_dir = ""
    if rel_dir == ".":
        rel_dir = ""
    try:
        stages = resolve_stages(cfg, unit if unit.is_dir() else unit.parent,
                                stem=None if unit.is_dir() else unit.stem)
    except Exception:  # noqa: BLE001 - a broken sidecar must not block a hand-out
        stages = {}
    pal = stages.get("palaeographer") or {}
    ed = stages.get("editor") or {}
    doc_id = db.add_document(
        conn, filename=unit.name, path=str(unit), sha256=sha,
        size_bytes=stat.st_size, mtime=stat.st_mtime, kind=kind,
        now=time.time(), dir_path=rel_dir,
        palaeographer=pal.get("id"), editor=ed.get("id"),
        palaeographer_model=pal.get("model_ref"), editor_model=ed.get("model_ref"),
    )
    db.update_document(conn, doc_id, page_count=total)
    # `processing` is the resumable state: a later scan resumes the pages
    # instead of hitting the UNIQUE(path) constraint on a duplicate insert.
    db.set_document_status(conn, doc_id, "processing")
    conn.commit()
    return doc_id


def _configured_pair(cfg: Config, path: Path) -> dict:
    """The stages a `pha.yaml` sidecar selects for this document, if it selects any.

    Only a SIDECAR counts: with none, `resolve_stages` falls back to the legacy
    selection files (or the archive default), and the document row is the better
    record of what actually produced the text. A resolution failure is an
    annotation problem, never fatal.
    """
    try:
        if path.is_dir():
            stages = resolve_stages(cfg, path, stem=None)
        else:
            stages = resolve_stages(cfg, path.parent, stem=path.stem)
    except Exception:  # noqa: BLE001 - annotation only
        return {}
    sc = stages.get("sidecar")
    out: dict = {}
    pal = stages.get("palaeographer") or {}
    if sc is not None and sc.palaeographer:
        out["stage_palaeographer"] = pal.get("id")
        out["stage_palaeographer_model"] = pal.get("model_ref") or None
    ed = stages.get("editor") or {}
    if sc is not None and sc.editor_set and ed.get("id"):
        out["stage_editor"] = ed.get("id")
        out["stage_editor_model"] = ed.get("model_ref") or None
    return out


def _annotation(cfg: Config, conn, path: Path, rel: str, sha: str) -> dict:
    """The per-document hand-off record: identity + config + resume point.

    `palaeographer`/`editor` are the ROW's pair — the reader that produced the
    text this payload carries, which is what the worker's own row should start
    from. `stage_*` is the pair the shipped `pha.yaml` selects, i.e. what the
    worker will actually run; the two legitimately differ when the sidecar was
    changed after the reading (issue #5), and both are recorded rather than one
    silently standing in for the other.
    """
    doc = db.get_document_by_path(conn, str(path))
    done = []
    if doc is not None:
        done = [
            str(r["source_name"] or f"{int(r['page_no']):04d}")
            for r in conn.execute(
                "SELECT page_no, source_name FROM pages WHERE document_id = ? "
                "AND status = 'done' AND raw_text IS NOT NULL ORDER BY page_no",
                (int(doc["id"]),),
            )
        ]
    return {
        "relpath": rel,
        "sha256": sha,
        "doc_id": int(doc["id"]) if doc is not None else None,
        "page_count": int(doc["page_count"] or 0) if doc is not None else 0,
        "palaeographer": doc["palaeographer"] if doc is not None else None,
        "editor": doc["editor"] if doc is not None else None,
        "config_signature": _config_signature(cfg, path, doc),
        "pages_done": done,
        **_configured_pair(cfg, path),
    }


def _config_signature(cfg: Config, path: Path, doc=None) -> str:
    """The resolved configuration a document is processed with (for R9).

    Enough to answer "is the worker's output stale under MY current config?"
    at apply time. Encoded as one comparable string; a failure to resolve is
    reported as unknown rather than aborting the hand-out.

    The document's own recorded stages seed the signature, so it is never
    empty for a document that has been processed — a sidecar may be absent
    even when the archive recorded a palaeographer/editor on the row.
    """
    parts: list[str] = []
    if doc is not None:
        parts += [
            f"doc.pal={doc['palaeographer'] or ''}",
            f"doc.palmodel={doc['palaeographer_model'] or ''}",
            f"doc.ed={doc['editor'] or ''}",
            f"doc.edmodel={doc['editor_model'] or ''}",
        ]
    try:
        if path.is_dir():
            sc = resolve_sidecar(cfg.dropbox, path)
        else:
            # pass the stem so a document-specific `<stem>.pha.yaml` wins here
            # exactly as it does in `_doc_sidecar` at scan/edit time
            sc = resolve_sidecar(cfg.dropbox, path.parent, stem=path.stem)
    except Exception:  # noqa: BLE001 - a signature is diagnostic, never fatal
        return "|".join(parts)
    if sc.palaeographer is not None:
        parts.append(f"pal={sc.palaeographer.rules}")
        parts.append(f"palmodel={sc.palaeographer.model}")
        parts.append(f"palpost={_configured_filters_signature(cfg, sc.palaeographer.post)}")
    if sc.editor is not None:
        parts.append(f"ed={sc.editor.rules}")
        parts.append(f"edmodel={sc.editor.model}")
        parts.append(f"edpre={_configured_filters_signature(cfg, sc.editor.pre)}")
        parts.append(f"edpost={_configured_filters_signature(cfg, sc.editor.post)}")
    for enc in (sc.encoders or []):
        parts.append(
            f"enc={enc.rules}:{enc.model}:"
            f"{_configured_filters_signature(cfg, list(enc.pre) + list(enc.post))}"
        )
    return "|".join(parts)


def _drop_stub_pages(library_root: Path) -> int:
    """Remove `*waiting*` placeholder files from an exported payload.

    The worker must not receive a placeholder as if it were a page: with the
    file absent, the imported document is short of its page count, stays
    `processing`, and `pha scan` resumes the missing pages. Returns how many
    files were dropped (reported to the operator).
    """
    if not library_root.is_dir():
        return 0
    dropped = 0
    for f in sorted(library_root.rglob("*.md")):
        parsed = _parse_library_file(f)
        if parsed is None:
            continue
        fm, body = parsed
        if _is_waiting_stub(fm, body):
            f.unlink(missing_ok=True)
            dropped += 1
    return dropped


def export_handoff(
    cfg: Config,
    targets: list[str],
    out: Path,
    worker: str = "",
    force: bool = False,
    verbose: bool = True,
) -> dict:
    """Lease the targets and export a hand-out payload.

    Reuses `pha bundle` for the payload (definitions actually used, collection
    sidecars, finished library files) and then:

    - refuses a target already leased, unless `force` supersedes that hand-out,
    - drops the render cache (the worker re-renders from source) and the stub
      pages (so the worker resumes rather than importing placeholders),
    - writes `handoff.json` — the bundle manifest plus the hand-off fields —
      and removes `manifest.json`, so a reader cannot mistake the payload for a
      plain bundle, and
    - records the lease in `<archive>/.pha/handoffs/`.
    """
    out = Path(out)
    if not targets:
        raise HandoffError("no targets given")
    worker = (worker or "").strip()

    conn = db.connect(cfg.db_path)
    try:
        already = leased_shas(cfg)
        docs: list[dict] = []
        for t in targets:
            resolved = _resolve_target(cfg, t)
            if resolved is None:
                raise HandoffError(f"target not found in the dropbox: {t}")
            for unit in _document_units(cfg, resolved):
                if not unit.exists():
                    continue
                rel = str(unit.relative_to(cfg.dropbox))
                sha = _doc_sha(cfg, unit)
                # COLD START: a document with no archive record can still be
                # handed out. Register it first — the record is what the lease
                # is looked up through, so a local `pha scan` would otherwise
                # not even see that the document is out on hand-over.
                if db.get_document_by_path(conn, str(unit)) is None:
                    _register_document(cfg, conn, unit, sha=sha)
                    if verbose:
                        print(f"  + registered {rel} (no archive record yet; "
                              f"handing it out unscanned)", flush=True)
                docs.append(_annotation(cfg, conn, unit, rel, sha))
        if not docs:
            raise HandoffError("no documents found for the given targets")

        # A sidecar that was changed after the reading does not re-read anything:
        # the row still names the old reader. That is a normal state, but handing
        # such a document out means the worker does the re-read — say so, because
        # the returned reading will be recorded under the sidecar's reader
        # (issue #5). Silence here is what made the mismatch invisible.
        for d in docs:
            changes = []
            side_pal = d.get("stage_palaeographer")
            if side_pal and d.get("palaeographer") and side_pal != d["palaeographer"]:
                changes.append(f"palaeographer {d['palaeographer']!r} -> {side_pal!r}")
            side_ed = d.get("stage_editor")
            if side_ed and d.get("editor") and side_ed != d["editor"]:
                changes.append(f"editor {d['editor']!r} -> {side_ed!r}")
            if changes:
                print(
                    f"  ! {d['relpath']}: its text was produced under a different "
                    f"config ({'; '.join(changes)}); the worker will process it with "
                    f"the sidecar's stages and `pha handoff fetch` will record that "
                    f"pair as the producer",
                    file=sys.stderr,
                )

        clash = [d for d in docs if d["sha256"] in already]
        if clash:
            ids = sorted({already[d["sha256"]].handoff_id for d in clash})
            names = ", ".join(d["relpath"] for d in clash)
            if not force:
                raise HandoffError(
                    f"already out on hand-over {'/'.join(ids)}: {names} "
                    f"(use --force to supersede)"
                )
            for old in ids:
                release(cfg, old, STATE_CANCELLED)
                if verbose:
                    print(f"  superseded hand-over {old}", flush=True)

        handoff_id = new_handoff_id(
            _label_for(targets[0]),
            taken={p.stem for p in handoff_dir(cfg).glob("*.json")},
        )
        res = export_bundle(cfg, targets, out, force=force, verbose=verbose)

        renders = out / "renders"
        if renders.is_dir():
            shutil.rmtree(renders)
        dropped = _drop_stub_pages(out / "library")

        payload = {
            "format": HANDOFF_FORMAT,
            "version": HANDOFF_VERSION,
            "handoff_id": handoff_id,
            "worker": worker,
            "origin_archive": str(cfg.archive_dir),
            "created_at": time.time(),
            "documents": docs,
            "stubs_dropped": dropped,
        }
        (out / MANIFEST_NAME).write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (out / "manifest.json").unlink(missing_ok=True)

        lease = Lease(
            handoff_id=handoff_id,
            worker=worker,
            state=STATE_OUT,
            created_at=time.time(),
            documents=[
                {"sha256": d["sha256"], "relpath": d["relpath"], "doc_id": d["doc_id"]}
                for d in docs
            ],
        )
        write_lease(cfg, lease)
        return {
            "handoff_id": handoff_id,
            "out": str(out),
            "documents": docs,
            "stubs_dropped": dropped,
            "bundled": res,
        }
    finally:
        conn.close()


# --------------------------------------------------------- worker import (in)

def read_manifest(handoff_dir_path: Path) -> dict:
    """Read and validate a hand-out payload's manifest."""
    p = Path(handoff_dir_path) / MANIFEST_NAME
    if not p.exists():
        raise HandoffError(
            f"not a pha hand-off (no {MANIFEST_NAME}): {handoff_dir_path}"
        )
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise HandoffError(f"unreadable {p}: {e}") from e
    if payload.get("format") != HANDOFF_FORMAT:
        raise HandoffError(
            f"not a pha hand-off (format {payload.get('format')!r}): {handoff_dir_path}"
        )
    if int(payload.get("version") or 0) > HANDOFF_VERSION:
        raise HandoffError(
            f"hand-off version {payload.get('version')} is newer than this pha "
            f"understands ({HANDOFF_VERSION}); upgrade the worker's pha"
        )
    return payload


def import_handoff(
    cfg: Config, handoff_dir_path: Path, verbose: bool = True, dry_run: bool = False,
    *, keep_defs: bool = False,
) -> dict:
    """Import a hand-out into the WORKER archive and leave it resumable.

    This is `pha unbundle`'s opposite in three ways, and each one matters:

    - the document is created or **reused by `sha256`** (repeated hand-overs of
      one document do not multiply it),
    - pages that arrived are imported as `done`; every page the manifest
      expected but the payload did not carry becomes a **`waiting` row** (with
      no text), so the document is short of its page count and the worker's
      `pha scan` finishes it instead of skipping it,
    - a `*waiting*` placeholder is never imported as text, even if an older
      pha wrote one into the payload.

    A hand-out is also authoritative for the CONFIG: a definition the worker
    already has is **replaced** when it differs (the shipped `pha.yaml`
    sidecars and the `defs/` this payload carries), so the worker resolves the
    owner's stages exactly. `keep_defs=True` opts out and keeps the worker's
    own (then the pages may come back `stale` — see `apply_result`).

    No renders travel, so the worker renders from source exactly as a normal
    scan does. Returns a summary dict.
    """
    handoff_dir_path = Path(handoff_dir_path)
    payload = read_manifest(handoff_dir_path)
    handoff_id = str(payload.get("handoff_id") or "")
    docs = list(payload.get("documents") or [])

    if dry_run:
        return {
            "handoff_id": handoff_id,
            "dry_run": True,
            "documents": [
                {"relpath": d.get("relpath"), "sha256": d.get("sha256"),
                 "page_count": d.get("page_count"), "pages_done": len(d.get("pages_done") or [])}
                for d in docs
            ],
        }

    installed = _install_defs(cfg, handoff_dir_path, verbose=verbose,
                              replace=not keep_defs)
    # The hand-out is authoritative for the CONFIG as well as the definitions:
    # replace this archive's older sidecars so the worker resolves the OWNER's
    # stages. Forcing the source files too is safe — a hand-out document is
    # identified by sha256, so an identical file is just rewritten.
    copied, skipped = _copy_dropbox_payload(cfg, handoff_dir_path, force=True,
                                            verbose=verbose)

    conn = db.connect(cfg.db_path)
    results: list[dict] = []
    try:
        for d in docs:
            res = _import_one(cfg, conn, handoff_dir_path, d, verbose=verbose)
            if res is not None:
                results.append(res)
        conn.commit()
    finally:
        conn.close()
    # Mark this document set as RECEIVED here (state "in"). The worker scans and
    # edits it but must not embed it: the owner re-indexes when it applies the
    # result, so embedding on both machines is the same hours of work twice
    # (gap G1). `pha handoff cancel <id>` releases the marker.
    marker = None
    existing = read_lease(cfg, handoff_id) if handoff_id else None
    if handoff_id and (doc_results := [r for r in results if r.get("sha256")]):
        if existing is not None and existing.state == STATE_OUT:
            # Importing a payload into the archive that CREATED it: keep the
            # out-lease, which is the authoritative record of what is lent.
            if verbose:
                print(f"  ! this archive created {handoff_id}; keeping its "
                      f"out-lease (not marking it received)", file=sys.stderr)
        else:
            marker = write_lease(cfg, Lease(
                handoff_id=handoff_id,
                worker=str(payload.get("worker") or ""),
                state=STATE_IN,
                created_at=float(payload.get("created_at") or time.time()),
                documents=[{"sha256": r["sha256"], "relpath": r.get("relpath"),
                            "doc_id": r["id"]} for r in doc_results],
            ))
    return {
        "handoff_id": handoff_id,
        "installed_defs": installed,
        "dropbox": {"copied": copied, "skipped": skipped},
        "documents": results,
        "incoming_marker": str(marker) if marker else None,
    }


def _payload_library_dir(handoff_dir_path: Path, doc: dict) -> Path | None:
    """The payload's library folder for one document (newest version wins).

    Version folders are `<stem>_<date>` and a re-scan adds a new one, so take
    the newest — mirroring `_library_doc_dir()` on the archive side.
    """
    root = Path(handoff_dir_path) / "library"
    if not root.is_dir():
        return None
    rel = Path(str(doc.get("relpath") or ""))
    # library folders are named from the document PATH's stem: a document
    # `vol04.pdf` lives at `vol04_<date>/`, a directory-of-images document
    # `vol04/` at `vol04_<date>/`. Either way the stem has no extension.
    stem = rel.stem
    base = root / rel.parent
    real = [p for p in base.glob(f"{stem}_*") if p.is_dir()]
    plain = base / stem
    if plain.is_dir():
        real.append(plain)
    if not real:
        return None
    real.sort(key=lambda p: p.stat().st_mtime)
    return real[-1]


def _import_one(cfg: Config, conn, handoff_dir_path: Path, doc: dict,
                verbose: bool = True) -> dict | None:
    """Import one handed-out document: reuse by sha, resume by page.

    Creates the document row when the worker has never seen this content, and
    reuses it otherwise (so handing the same document over twice does not
    multiply rows). Renders are absent by design, so the worker's `pha scan`
    will render and transcribe whatever is still `waiting`.
    """
    rel = str(doc.get("relpath") or "")
    sha = str(doc.get("sha256") or "")
    src = cfg.dropbox / rel
    if not src.exists():
        raise HandoffError(f"payload is missing the source document {rel}")

    existing = None
    if sha:
        existing = conn.execute(
            "SELECT id, status FROM documents WHERE sha256 = ?", (sha,)
        ).fetchone()
    if existing is not None:
        doc_id = int(existing["id"])
    else:
        is_dir = src.is_dir()
        doc_id = db.add_document(
            conn,
            filename=src.name,
            path=str(src),
            sha256=sha or _doc_sha(cfg, src),
            size_bytes=src.stat().st_size,
            mtime=src.stat().st_mtime,
            kind="dir" if is_dir else ("pdf" if src.suffix.lower() == ".pdf" else "image"),
            now=time.time(),
            dir_path=Path(rel).parent.as_posix() if str(Path(rel).parent) != "." else "",
            palaeographer=doc.get("palaeographer"),
            editor=doc.get("editor"),
        )
        conn.commit()

    lib = _payload_library_dir(handoff_dir_path, doc)
    pages_done = 0
    stubs = 0
    if lib is not None:
        for tdir in sorted(p for p in lib.glob("transcription-*") if p.is_dir()):
            for f in sorted(tdir.glob("*.md")):
                parsed = _parse_library_file(f)
                if parsed is None:
                    continue
                fm, body = parsed
                pno = fm.get("page")
                if pno is None:
                    continue
                if _is_waiting_stub(fm, body):
                    stubs += 1  # an older pha may still have shipped one
                    continue
                source_name = fm.get("source_name")
                if not source_name and f.stem != f"page-{int(pno):03d}":
                    source_name = f.stem
                page_id = db.add_page(conn, doc_id, int(pno), source_name=source_name)
                db.set_page_result(conn, page_id, raw_text=body)
                if fm.get("reviewed"):
                    # carry the WORKER's stamp (not "now"), so a reviewer can
                    # see when the correction was actually made
                    conn.execute(
                        "UPDATE pages SET reviewed_at = ? WHERE id = ?",
                        (float(fm.get("reviewed_at") or time.time()), page_id),
                    )
                pages_done += 1

    expected = int(doc.get("page_count") or 0)
    # Every expected page gets a row, so the resume path knows what is missing
    # and the document cannot look complete while pages are outstanding.
    for n in range(1, expected + 1):
        db.add_page(conn, doc_id, n)
    if expected:
        db.update_document(conn, doc_id, page_count=expected)
    have = conn.execute(
        "SELECT COUNT(*) n FROM pages WHERE document_id = ? AND status = 'done'",
        (doc_id,),
    ).fetchone()["n"]
    status = "done" if (expected and have >= expected) else "processing"
    db.set_document_status(conn, doc_id, status)
    conn.commit()
    if verbose:
        print(
            f"  + {rel} -> #{doc_id} ({status}, {have}/{expected} pages done"
            + (f", {stubs} placeholder(s) ignored" if stubs else "") + ")",
            flush=True,
        )
    return {
        "id": doc_id,
        "sha256": str(doc.get("sha256") or ""),
        "relpath": rel,
        "status": status,
        "pages_done": int(have),
        "page_count": expected,
        "stubs_ignored": stubs,
    }


# --------------------------------------------------- worker result (back)

def _worker_document(conn, sha: str):
    return conn.execute(
        "SELECT * FROM documents WHERE sha256 = ?", (sha,)
    ).fetchone()


def _page_payload(conn, page_row, doc) -> dict:
    """One page's text + provenance, as the archive machine will apply it.

    Provenance travels PER PAGE (issue #5). A page carries its own pair only when
    it was re-read on its own (`pha scan --page N`), so the page row is the truth
    when set; otherwise the worker's document row names the reader that produced
    the text. Without this the owner could only guess, and it guessed wrong: the
    merged text kept the OLD reader's identity in the library and the DB.
    """
    pid = int(page_row["id"])
    edits = [
        {
            "editor": r["editor"],
            "editor_model": db.row_get(r, "editor_model"),
            "text": r["text"],
            "raw_sha": r["raw_sha"],
            "filters": r["filters"],
            "status": r["status"],
            "reviewed_at": r["reviewed_at"],
        }
        for r in conn.execute(
            "SELECT editor, text, raw_sha, filters, status, reviewed_at, editor_model "
            "FROM page_edits WHERE page_id = ? ORDER BY editor",
            (pid,),
        )
    ]
    page_pal = db.row_get(page_row, "palaeographer")
    if page_pal:
        pal, pal_model = page_pal, db.row_get(page_row, "palaeographer_model")
    else:
        pal, pal_model = doc["palaeographer"], doc["palaeographer_model"]
    return {
        "page_no": int(page_row["page_no"]),
        "source_name": page_row["source_name"],
        "status": page_row["status"],
        "raw_text": page_row["raw_text"],
        "filters": page_row["filters"],
        "reviewed_at": page_row["reviewed_at"],
        "palaeographer": pal,
        "palaeographer_model": pal_model,
        "edits": edits,
    }


def plan_work(cfg: Config, handoff_dir_path: Path, pages=None, resume: bool = False,
              ) -> list[dict]:
    """What `pha handoff work` would run, per document — the STATELESS resume.

    `--resume` must survive an interrupted page list without a progress file:
    the database already knows which pages are done, so it is read directly.
    Per named page (or every page, when none is named):

    * it needs the TRANSCRIPTION pass when it has no text and no human
      correction (`reviewed_at` — a reviewed page is never re-read);
    * it needs the EDITOR pass when the reading the archive serves for it is
      missing, not `done`, or was produced from different raw text
      (`raw_sha`), and it is not a human correction.

    Without `resume`, a named page is a deliberate re-do: every named page is
    planned for both passes. Returns one entry per document:
    `{relpath, doc_id, scan_pages, edit_pages, kept_reviewed, kept_edits,
    reason}` — `None`
    page lists mean "run the stage without `--page`".
    """
    manifest = read_manifest(handoff_dir_path)
    wanted = sorted({int(p) for p in pages}) if pages else None
    conn = db.connect(cfg.db_path)
    try:
        out: list[dict] = []
        for d in manifest.get("documents") or []:
            rel = str(d.get("relpath") or "")
            sha = str(d.get("sha256") or "")
            doc = _worker_document(conn, sha) if sha else None
            if doc is None:
                out.append({"relpath": rel, "doc_id": None, "scan_pages": [],
                            "edit_pages": [], "kept_reviewed": [],
                            "kept_edits": [],
                            "reason": "not imported in this archive — run `pha handoff in`"})
                continue
            doc_id = int(doc["id"])
            rows = [p for p in db.get_pages(conn, doc_id)
                    if wanted is None or int(p["page_no"]) in wanted]
            scan_pages: list[int] = []
            edit_pages: list[int] = []
            kept: list[int] = []          # human-corrected transcriptions
            kept_edits: list[int] = []    # human-corrected edits
            for p in rows:
                pno = int(p["page_no"])
                raw = (p["raw_text"] or "").strip()
                if p["reviewed_at"] is not None:
                    kept.append(pno)          # a human read this page: hands off
                    continue
                if not resume or not raw:
                    scan_pages.append(pno)
                if not doc["editor"]:
                    continue                  # no editor configured: nothing to edit
                eff = db.effective_edit_for_page(conn, int(p["id"]), doc["editor"])
                stale = (eff is None or eff["status"] != "done"
                         or (eff["raw_sha"] or "") != _raw_sha(raw))
                if eff is not None and eff["reviewed_at"]:
                    kept_edits.append(pno)    # a human corrected this edit: keep it
                    continue
                if not resume or stale:
                    edit_pages.append(pno)
            out.append({"relpath": rel, "doc_id": doc_id,
                        "scan_pages": scan_pages, "edit_pages": edit_pages,
                        "kept_reviewed": kept, "kept_edits": kept_edits,
                        "reason": None})
        return out
    finally:
        conn.close()


def build_result(
    cfg: Config, handoff_dir_path: Path, out: Path, verbose: bool = True,
    dry_run: bool = False,
) -> dict:
    """Build the return payload from the WORKER's DB rows.

    Rows, not library files: the DB is where per-page provenance lives
    (palaeographer/editor, the filter chain, `raw_sha`, `reviewed_at`), and the
    archive machine regenerates its own library files on apply. No source bytes
    and no renders travel back — the archive already has both.

    `dry_run` reports what would travel (page/edit counts per document) and
    writes nothing.
    """
    payload = read_manifest(handoff_dir_path)
    handoff_id = str(payload.get("handoff_id") or "")
    out = Path(out)

    conn = db.connect(cfg.db_path)
    try:
        docs_out: list[dict] = []
        missing: list[str] = []
        for d in payload.get("documents") or []:
            sha = str(d.get("sha256") or "")
            doc = _worker_document(conn, sha) if sha else None
            if doc is None:
                missing.append(str(d.get("relpath") or sha[:12]))
                continue
            pages = [
                _page_payload(conn, p, doc)
                for p in conn.execute(
                    "SELECT * FROM pages WHERE document_id = ? ORDER BY page_no",
                    (int(doc["id"]),),
                )
            ]
            records = _records_payload(conn, int(doc["id"]))
            doc_chunks = (db.chunk_stats(conn, int(doc["id"])) or {}).get(
                int(doc["id"]), {}).get("chunks", 0)
            docs_out.append({
                "relpath": d.get("relpath"),
                "sha256": sha,
                "status": doc["status"],
                "page_count": int(doc["page_count"] or 0),
                # Chunks built HERE. 0 is the expected value while the document is
                # under an incoming hand-over marker: the owner embeds on fetch
                # (gap G1), so a 0 here is a deliberate omission, not a failure.
                "chunks": int(doc_chunks),
                "palaeographer": doc["palaeographer"],
                "palaeographer_model": doc["palaeographer_model"],
                "editor": doc["editor"],
                "editor_model": doc["editor_model"],
                # The WORKER's signature is what actually produced these pages;
                # recording it (rather than copying the out-manifest's) is what
                # lets `fetch` catch a worker that resolved a DIFFERENT filter or
                # model and report the pages stale, instead of silently applying
                # them and re-extracting on the next scan.
                "config_signature": _config_signature(
                    cfg, cfg.dropbox / str(d.get("relpath") or ""), doc),
                "pages": pages,
                "records": records,
            })
        counts = {
            "documents": len(docs_out),
            "pages": sum(len(d["pages"]) for d in docs_out),
            "pages_done": sum(
                1 for d in docs_out for p in d["pages"] if p["status"] == "done"
            ),
            "edits": sum(len(p["edits"]) for d in docs_out for p in d["pages"]),
            "reviewed": sum(
                1 for d in docs_out for p in d["pages"] if p["reviewed_at"]
            ),
            "records": sum(len(d["records"]) for d in docs_out),
            # Documents returned with NO chunks built here: the deliberate
            # omission the owner must make good with `pha reindex --doc N`
            # (or `handoff fetch`, which indexes unless told otherwise).
            "index_omitted": sum(1 for d in docs_out if not d.get("chunks")),
        }
        if dry_run:
            return {"handoff_id": handoff_id, "dry_run": True, "counts": counts,
                    "missing": missing}
        if not docs_out:
            raise HandoffError(
                "none of the hand-off's documents are in this archive; run "
                "`pha handoff in` here first"
            )
        result = {
            "format": HANDOFF_FORMAT,
            "version": HANDOFF_VERSION,
            "kind": "result",
            "handoff_id": handoff_id,
            "worker": cfg.archive_dir.name,
            "created_at": time.time(),
            "documents": docs_out,
            "counts": counts,
        }
        out.mkdir(parents=True, exist_ok=True)
        (out / RESULT_NAME).write_text(
            json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        if verbose:
            print(
                f"  back: {counts['documents']} document(s), "
                f"{counts['pages_done']}/{counts['pages']} pages done, "
                f"{counts['edits']} edit(s), {counts['reviewed']} reviewed",
                flush=True,
            )
            for m in missing:
                print(f"  ! {m}: not in this archive; skipped", flush=True)
            if counts.get("index_omitted"):
                print(f"  index: no chunks built on this machine for "
                      f"{counts['index_omitted']} document(s) (the owner embeds them "
                      f"when it applies this result — the hand-over rule)", flush=True)
        return {"handoff_id": handoff_id, "out": str(out), "counts": counts,
                "missing": missing}
    finally:
        conn.close()


def _records_payload(conn, doc_id: int) -> list[dict]:
    """The worker's encoder records, with the timestamp that judges staleness."""
    try:
        rows = conn.execute(
            "SELECT encoder, kind, data, source, created_at FROM records "
            "WHERE document_id = ? ORDER BY id",
            (doc_id,),
        ).fetchall()
    except Exception:  # noqa: BLE001 - records are optional
        return []
    out: list[dict] = []
    for r in rows:
        try:
            data = json.loads(r["data"])
        except (TypeError, json.JSONDecodeError):
            continue
        out.append({
            "encoder": r["encoder"],
            "kind": r["kind"],
            "source": r["source"],
            "created_at": r["created_at"],
            "record": data,
        })
    return out


def read_result(result_dir: Path) -> dict:
    """Read and validate a return payload."""
    p = Path(result_dir) / RESULT_NAME
    if not p.exists():
        raise HandoffError(f"not a hand-off result (no {RESULT_NAME}): {result_dir}")
    try:
        payload = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        raise HandoffError(f"unreadable {p}: {e}") from e
    if payload.get("format") != HANDOFF_FORMAT or payload.get("kind") != "result":
        raise HandoffError(f"not a pha hand-off result: {result_dir}")
    if int(payload.get("version") or 0) > HANDOFF_VERSION:
        raise HandoffError(
            f"result version {payload.get('version')} is newer than this pha "
            f"understands ({HANDOFF_VERSION}); upgrade this machine's pha"
        )
    return payload


# ------------------------------------------------------ apply in place (fetch)

# merge outcomes, reported per page
KEPT_LOCAL = "kept-local"
TOOK_WORKER = "took-worker"
CONFLICT = "conflict"
SKIPPED = "skipped"
# A page that came back with NO text. Two very different things look identical
# in the payload unless you read `status`, and conflating them is a real bug (see
# `_decide_merge`): BLANK is an ANSWER, UNREAD is unfinished work.
BLANK = "blank"
UNREAD = "unread"


def _decide_merge(conn, local, wp: dict) -> tuple[str, dict | None]:
    """Decide what a worker page means here WITHOUT writing anything.

    This is the whole of §3.5/R5/R6 as a pure function of the local row and the
    worker's page, so `fetch --dry-run` reports the same numbers the real apply
    produces. Returns `(outcome, detail)`; `detail` is non-None only for
    TOOK_WORKER and carries what would be written.

    A locally `reviewed` page is never overwritten by machine work; a worker
    page that is itself `reviewed` is carried back as a human correction. Two
    different human readings are a CONFLICT — reported, never resolved.

    `local` may be a synthetic `{"id": None, ...}` for a page this archive has
    never had (the caller decides whether to create it).
    """
    w_text = (wp.get("raw_text") or "").strip()
    w_status = (wp.get("status") or "").strip()
    w_reviewed = wp.get("reviewed_at")
    l_reviewed = local["reviewed_at"]
    l_text = (local["raw_text"] or "").strip()
    # Who produced this page, as the worker recorded it. Absent in a payload from
    # an older pha: leave the page's provenance alone rather than writing NULL.
    w_pal = wp.get("palaeographer") or None
    provenance = {
        "palaeographer": w_pal,
        "palaeographer_model": (wp.get("palaeographer_model") or None) if w_pal else None,
    }

    if l_reviewed and w_reviewed:
        # two human readings: identical is agreement, different is a conflict
        return (KEPT_LOCAL, None) if l_text == w_text else (CONFLICT, None)
    if l_reviewed:
        return KEPT_LOCAL, None
    if not w_text:
        # NO TEXT CAME BACK. `build_result` exports EVERY page of the worker's
        # document (`SELECT * FROM pages`, no status filter), so a page the
        # worker never read — left `pending` by a stalled or interrupted pass —
        # arrives here byte-identical to a page it read and found blank. Only
        # `status` tells them apart, and the difference is the whole point: one
        # is an answer, the other is unfinished work.
        #
        # Conflating them is how a document gets stuck: leave both `pending` and
        # the page count never reaches `page_count`, so the document stays
        # `processing` for ever and `pha reindex` skips it (silently, before
        # this fix). Treat both as an answer and never-read pages are recorded
        # as transcribed pages — a fabricated reading, which is worse.
        if l_text:
            # this archive already holds a reading: a blank never wipes it
            return KEPT_LOCAL, None
        if w_status == "done":
            # The worker READ this page and there is nothing on it. Resolve it
            # exactly as a local scan would — `set_page_result` with empty text
            # IS `done` (db.py) — so the document can reach `done` at all, and
            # so a blank page is not a permanent hole in the page count.
            return BLANK, {"raw_text": "", "filters": wp.get("filters"),
                           "reviewed_at": None, "edits": [], **provenance}
        # never read here or there: say so, and leave it as the unfinished work
        # it is (the caller reports it, so the operator is not left guessing)
        return UNREAD, None

    lid = local["id"]
    edits: list[tuple[str, dict | None]] = []
    for we in wp.get("edits") or []:
        editor = we.get("editor")
        text = (we.get("text") or "").strip()
        if not editor or not text:
            continue
        row = db.get_page_edit(conn, lid, editor) if lid else None
        if row is not None and row["reviewed_at"]:
            edits.append((KEPT_LOCAL, None))  # a human edit here: never overwrite
            continue
        # the edit must belong to the raw text we just applied, or it was made
        # from a different reading and is meaningless here
        if we.get("raw_sha") and we["raw_sha"] != _raw_sha(w_text):
            edits.append((SKIPPED, None))
            continue
        edits.append((TOOK_WORKER, {
            "editor": editor, "text": text, "filters": we.get("filters"),
            "editor_model": we.get("editor_model"),
            "reviewed_at": we.get("reviewed_at"),
        }))
    return TOOK_WORKER, {
        "raw_text": w_text, "filters": wp.get("filters"),
        "reviewed_at": w_reviewed, "edits": edits, **provenance,
    }


def _tally_decisions(decided: list[tuple[str, dict | None]], counts: dict) -> None:
    """Fold a list of (outcome, detail) into `counts`, including edit outcomes."""
    for outcome, detail in decided:
        counts[outcome] += 1
        for e_outcome, _ in (detail or {}).get("edits") or []:
            counts[e_outcome] += 1


def _merge_page(conn, doc_id: int, wp: dict, counts: dict, page_counts: dict,
                verbose: bool) -> int | None:
    """Apply one worker page onto the local document (R5/R6, and §3.5).

    `counts` accumulates every outcome (pages and edits) for the run's summary;
    `page_counts` is PAGE outcomes only, which is what decides whether the whole
    reading came back (see `_adoption_fields`) — an edit kept from a human must
    not be confused with a page kept from a human.

    Returns the page number when the merge was a CONFLICT (both sides hold a
    human reading), so the caller can name it — a bare count is not enough to
    act on.
    """
    pno = int(wp.get("page_no") or 0)
    if not pno:
        return None
    local = conn.execute(
        "SELECT * FROM pages WHERE document_id = ? AND page_no = ?", (doc_id, pno)
    ).fetchone()
    if local is None:
        # the archive never had this page (a document handed out before its
        # first scan): create it, so the result is not silently dropped
        local_id = db.add_page(conn, doc_id, pno, source_name=wp.get("source_name"))
        local = conn.execute("SELECT * FROM pages WHERE id = ?", (local_id,)).fetchone()

    outcome, detail = _decide_merge(conn, local, wp)
    counts[outcome] += 1
    page_counts[outcome] += 1
    for e_outcome, _ in (detail or {}).get("edits") or []:
        counts[e_outcome] += 1
    if outcome not in (TOOK_WORKER, BLANK) or detail is None:
        return pno if outcome == CONFLICT else None

    lid = int(local["id"])
    db.set_page_result(conn, lid, raw_text=detail["raw_text"], filters=detail["filters"])
    if detail.get("palaeographer"):
        # WHICH reader produced this page (issue #5). The document row also gets
        # the worker's pair when the whole reading came back; this is what keeps a
        # mixed or page-level re-read honest, and it protects the front matter from
        # naming the document's old reader.
        db.set_page_provenance(
            conn, lid,
            palaeographer=detail["palaeographer"],
            model=detail.get("palaeographer_model"),
        )
    if detail["reviewed_at"]:
        # a human corrected this on the worker: carry it back as reviewed,
        # with THEIR timestamp
        conn.execute(
            "UPDATE pages SET reviewed_at = ? WHERE id = ?", (detail["reviewed_at"], lid)
        )
    for e_outcome, e_detail in detail["edits"]:
        if e_outcome != TOOK_WORKER or e_detail is None:
            continue
        db.set_page_edit(conn, lid, e_detail["editor"], text=e_detail["text"],
                         raw_sha=_raw_sha(detail["raw_text"]),
                         filters=e_detail["filters"],
                         editor_model=e_detail.get("editor_model"))
        if e_detail["reviewed_at"]:
            conn.execute(
                "UPDATE page_edits SET reviewed_at = ? WHERE page_id = ? AND editor = ?",
                (e_detail["reviewed_at"], lid, e_detail["editor"]),
            )


def _decide_records(conn, doc_id: int, result_doc: dict) -> int:
    """How many of the worker's records would actually be applied (no writes).

    The same "newest run wins" rule as `_apply_records`, so the dry run and the
    real apply agree.
    """
    incoming = result_doc.get("records") or []
    if not incoming:
        return 0
    total = 0
    by_encoder: dict[str, list[dict]] = {}
    for r in incoming:
        by_encoder.setdefault(str(r.get("encoder") or ""), []).append(r)
    for encoder, rows in by_encoder.items():
        if not encoder:
            continue
        newest = max((float(r.get("created_at") or 0) for r in rows), default=0.0)
        have = conn.execute(
            "SELECT MAX(created_at) m FROM records WHERE document_id = ? AND encoder = ?",
            (doc_id, encoder),
        ).fetchone()
        if have is not None and (have["m"] or 0) >= newest:
            continue  # the local run is at least as new
        total += len(rows)
    return total


def _apply_records(conn, doc, result_doc: dict, counts: dict) -> None:
    """Import the worker's encoder records for a document, newest run wins."""
    incoming = result_doc.get("records") or []
    if not incoming:
        return
    doc_id = int(doc["id"])
    by_encoder: dict[str, list[dict]] = {}
    for r in incoming:
        by_encoder.setdefault(str(r.get("encoder") or ""), []).append(r)
    for encoder, rows in by_encoder.items():
        if not encoder:
            continue
        newest = max((float(r.get("created_at") or 0) for r in rows), default=0.0)
        have = conn.execute(
            "SELECT MAX(created_at) m FROM records WHERE document_id = ? AND encoder = ?",
            (doc_id, encoder),
        ).fetchone()
        if have is not None and (have["m"] or 0) >= newest:
            continue  # the local run is at least as new
        db.clear_records(conn, doc_id, encoder)
        for r in rows:
            db.add_record(
                conn, doc_id, encoder,
                str(r.get("kind") or "record"),
                json.dumps(r.get("record") or {}, ensure_ascii=False),
                str(r.get("source") or ""),
            )
        counts["records"] += len(rows)


def _adoption_fields(result_doc: dict, page_counts: dict,
                     edits_skipped: int) -> dict:
    """The document-level provenance to record when the WHOLE reading came back.

    The returned text belongs to the worker's reader, not to whatever this
    archive recorded before the loan (issue #5). Adopting the pair is what makes
    `write_document_pages` put the reading in the right variant folder (leaving
    the previous folder on disk), and what stops the next bulk scan from seeing
    row != sidecar and re-reading every page.

    Anything kept here — a human page, a conflict, a page the worker never read —
    makes this a MIXED document: the row must not claim the worker's pair, and
    per-page provenance carries the pages that came back. The EDITOR pair is
    adopted only when the worker actually returned edits (a worker that ran no
    edit pass still carries the owner's editor on its row, with no model): taking
    it then would rename the variant folder of edits the worker never produced,
    splitting one logical edit into two folders. A skipped EDIT keeps the local
    pair for the same reason.
    """
    pal = result_doc.get("palaeographer")
    if not pal:
        return {}  # no reader in the payload: behave exactly as before
    if result_doc.get("status") != "done":
        # An unfinished worker run (a scan that failed or stalled after updating
        # its row) can carry the OLD text under the NEW pair: adopting it would
        # relabel a reading nobody made. Only a finished document is a statement
        # about all of its pages.
        return {}
    if page_counts[KEPT_LOCAL] or page_counts[CONFLICT] or page_counts[UNREAD]:
        return {}
    fields = {
        "palaeographer": pal,
        "palaeographer_model": result_doc.get("palaeographer_model"),
    }
    has_edits = any((wp.get("edits") or []) for wp in result_doc.get("pages") or [])
    editor = result_doc.get("editor")
    if editor and has_edits and not edits_skipped:
        fields["editor"] = editor
        fields["editor_model"] = result_doc.get("editor_model")
    return fields


def _pair(doc) -> tuple:
    """`(palaeographer, palaeographer_model)`, for before/after comparisons."""
    return (_doc_get(doc, "palaeographer"), _doc_get(doc, "palaeographer_model"))


def _doc_get(doc, key: str):
    try:
        return doc[key]
    except (IndexError, KeyError):
        return None


def _variant_dir(cfg: Config, doc) -> Path:
    """The library variant folder the CURRENT row names (`transcription-…`)."""
    pal = _doc_get(doc, "palaeographer") or "default"
    model = _doc_get(doc, "palaeographer_model") or None
    return _resolve_library_dir(cfg, doc) / (
        f"transcription-{pal}" + (f"@{model}" if model else ""))


def apply_result(
    cfg: Config, result_dir: Path, verbose: bool = True, dry_run: bool = False,
    index: bool = False, wait_s: float = 0.0,
) -> dict:
    """Apply a returned hand-off onto THIS archive, in place.

    Joins by `sha256`, so the document keeps its id, slug, library version and
    citations. Per page the merge follows the design's table (locally reviewed
    wins; a worker's human correction is carried back as reviewed; two human
    readings are a conflict). Then the library files are regenerated from the
    DB and the lease is cleared.

    **The reading is recorded under the reader that produced it.** Each page's
    palaeographer/model (and each edit's editor/model) is written from the
    payload; when the WHOLE document came back — nothing kept locally, nothing
    conflicting, nothing unread — the document row adopts the worker's pair
    before the library files are written, so the new text lands in its own
    `transcription-<reader>@<model>/` folder and the previous reading stays on
    disk, and the next bulk scan sees row = sidecar and reports `unchanged`
    instead of re-reading every page (issue #5).

    **Applying does NOT embed by default** (gap G3). Merging rows, regenerating
    the library files and rebuilding missing renders touch no model, so the only
    reason `fetch` ever needed the embedding server's lock was the re-index it
    folded in — which made applying a finished hand-over impossible while a scan
    was running (the owner had to *stop* the scan, or defer the fetch). Now the
    text is applied with no lock at all and the result names the documents to
    re-index (`index_doc_ids`); pass `index=True` (`pha handoff fetch --index`)
    to embed in the same command, which takes the lock and honours `wait_s`.

    `dry_run` prints the plan and touches nothing.
    """
    result = read_result(result_dir)
    handoff_id = str(result.get("handoff_id") or "")
    lease = read_lease(cfg, handoff_id)
    if lease is None:
        raise HandoffError(
            f"no lease for hand-off {handoff_id!r} in this archive — refusing to "
            f"apply a result that does not belong here"
        )
    if lease.state != STATE_OUT:
        raise HandoffError(
            f"hand-off {handoff_id!r} is already {lease.state}; nothing to apply"
        )

    conn = db.connect(cfg.db_path)
    try:
        # A lock is needed ONLY when this command embeds (`--index`): the merge,
        # the library rewrite and the render rebuild touch no model. Without
        # `--index` an apply can therefore never be refused by a running scan —
        # which is the whole point of the split (gap G3). A dry run writes
        # nothing, so it is never gated either.
        lock = None
        if index and not dry_run:
            lock = locks.acquire(cfg, [locks.embed_key(cfg)],
                                 label="pha handoff fetch", wait_s=wait_s,
                                 verbose=verbose)
            if not lock.ok:
                raise HandoffError(lock.reason())

        counts = {KEPT_LOCAL: 0, TOOK_WORKER: 0, CONFLICT: 0, SKIPPED: 0,
                  BLANK: 0, UNREAD: 0, "records": 0}
        stale: list[str] = []
        applied: list[dict] = []
        conflicts: list[dict] = []
        refused: list[str] = []
        # Documents whose text was applied but NOT embedded here (`--index` was
        # not passed): the caller tells the user the exact reindex command.
        pending_index: list[int] = []

        for rd in result.get("documents") or []:
            rel = str(rd.get("relpath") or "")
            sha = str(rd.get("sha256") or "")
            local = db.get_document_by_path(conn, str(cfg.dropbox / rel)) if rel else None
            if local is not None and sha and local["sha256"] != sha:
                refused.append(rel or sha[:12])
                continue  # the source was replaced while it was away
            if local is None:
                # a document the archive never had: create it from the result
                src = cfg.dropbox / rel
                if not src.exists():
                    refused.append(rel or sha[:12])
                    continue
                doc_id = db.add_document(
                    conn, filename=src.name, path=str(src), sha256=sha or _doc_sha(cfg, src),
                    size_bytes=src.stat().st_size, mtime=src.stat().st_mtime,
                    kind="dir" if src.is_dir() else ("pdf" if src.suffix.lower() == ".pdf" else "image"),
                    now=time.time(),
                    dir_path=Path(rel).parent.as_posix() if str(Path(rel).parent) != "." else "",
                    palaeographer=rd.get("palaeographer"), editor=rd.get("editor"),
                )
                local = db.get_document(conn, doc_id)
            doc_id = int(local["id"])

            # PAGE outcomes for this document decide whether the WHOLE reading
            # came back; `counts` (pages + edits) still drives the summary.
            page_counts = {KEPT_LOCAL: 0, TOOK_WORKER: 0, CONFLICT: 0,
                           BLANK: 0, UNREAD: 0}
            skipped_before = counts[SKIPPED]
            if dry_run:
                # the same decisions the real apply makes, minus every write
                decided: list[tuple[str, dict | None]] = []
                for wp in rd.get("pages") or []:
                    pno = int(wp.get("page_no") or 0)
                    if not pno:
                        continue
                    lp = conn.execute(
                        "SELECT * FROM pages WHERE document_id = ? AND page_no = ?",
                        (doc_id, pno),
                    ).fetchone()
                    if lp is None:
                        lp = {"id": None, "raw_text": None, "reviewed_at": None}
                    outcome, detail = _decide_merge(conn, lp, wp)
                    decided.append((outcome, detail))
                    if outcome == CONFLICT:
                        conflicts.append({"relpath": rel, "page": pno})
                _tally_decisions(decided, counts)
                for outcome, _detail in decided:
                    page_counts[outcome] += 1
                counts["records"] += _decide_records(conn, doc_id, rd)
            else:
                for wp in rd.get("pages") or []:
                    conflicted = _merge_page(conn, doc_id, wp, counts, page_counts,
                                             verbose)
                    if conflicted is not None:
                        conflicts.append({"relpath": rel, "page": conflicted})
                _apply_records(conn, local, rd, counts)

            # Issue #5: record the reader that ACTUALLY produced the returned
            # text, before the library files are written from the row. Only when
            # nothing here was kept — a mixed document keeps its row and lets
            # per-page provenance name the pages that came back.
            adopted = _adoption_fields(rd, page_counts,
                                       counts[SKIPPED] - skipped_before)
            provenance_changed = bool(adopted) and _pair(local) != _pair(adopted)
            previous = None
            if adopted and not dry_run:
                old_variant = _variant_dir(cfg, local) if provenance_changed else None
                if old_variant is not None and old_variant.is_dir():
                    previous = old_variant.relative_to(cfg.library).as_posix()
                db.update_document(conn, doc_id, **adopted)
                local = db.get_document(conn, doc_id)

            # R9: is the reading stale under MY current config? Compared AFTER the
            # provenance is recorded, so a correct apply is not called stale (the
            # row would otherwise still name the previous reader). A sidecar that
            # changed during the loan still differs, and is still reported.
            if rd.get("config_signature"):
                sig_doc = local
                if adopted and dry_run:
                    sig_doc = dict(local)
                    sig_doc.update(adopted)
                cur = _config_signature(cfg, cfg.dropbox / rel, sig_doc)
                if cur and cur != rd["config_signature"]:
                    stale.append(rel)

            if dry_run:
                applied.append({"relpath": rel, "id": doc_id,
                                "pages": len(rd.get("pages") or []),
                                "would_record": adopted or None})
                continue

            expected = int(rd.get("page_count") or 0)
            if expected:
                # The owner's row may carry NO page count: it can have been
                # registered but never rendered (handed out unscanned, or a scan
                # interrupted right after registration). Adopt the worker's count
                # so `pha status`/MCP and the library front matter agree with the
                # pages that just arrived.
                db.update_document(conn, doc_id, page_count=expected)
            have = conn.execute(
                "SELECT COUNT(*) n FROM pages WHERE document_id = ? AND status = 'done'",
                (doc_id,),
            ).fetchone()["n"]
            # Pages that are STILL not done after the merge: the worker never
            # read them (see UNREAD). Counted separately from `expected - have`
            # so the report can say "the worker did not read these" instead of
            # implying the work is merely unfinished here.
            open_pages = conn.execute(
                "SELECT COUNT(*) n FROM pages WHERE document_id = ? AND status != 'done'",
                (doc_id,),
            ).fetchone()["n"]
            doc_status = "done" if (expected and have >= expected) else "processing"
            db.set_document_status(conn, doc_id, doc_status)
            conn.commit()
            write_document_pages(cfg, conn, doc_id)
            doc_after = db.get_document(conn, doc_id)
            for ed_row in _all_editors(conn, doc_id):
                ed_id = ed_row["editor"]
                # The document's own editor names its variant folder, with the
                # model just recorded; an override-only editor keeps its model in
                # the per-page front matter (write_edited_pages does that).
                ed_model = (_doc_get(doc_after, "editor_model")
                            if ed_id == _doc_get(doc_after, "editor") else None)
                write_edited_pages(cfg, conn, doc_id, ed_id, model=ed_model)
            if index:
                index_document(cfg, conn, doc_id, verbose=False)
            else:
                pending_index.append(doc_id)
            # A hand-over ships no renders, so a document this archive never
            # scanned has no page images when its text comes back — the viewer
            # would show text and no picture. Rebuild them from the source here
            # (local, cheap, sidecar settings); a render failure is REPORTED and
            # never fails the apply.
            rr = render_document_pages(cfg, conn, doc_id, verbose=verbose)
            if rr.get("action") == "error":
                print(f"  ! could not render page images for {rel}: {rr.get('error')} "
                      f"(run `pha render --doc {doc_id}` once the source is readable)",
                      file=sys.stderr)
            if provenance_changed and verbose:
                pair = _doc_get(doc_after, "palaeographer")
                model = _doc_get(doc_after, "palaeographer_model")
                where = f"; previous reading kept at {previous}" if previous else ""
                print(f"  {rel}: reading recorded as {pair}"
                      + (f" @ {model}" if model else "") + f"{where}", flush=True)
            applied.append({"relpath": rel, "id": doc_id, "pages_done": have,
                            "page_count": expected, "status": doc_status,
                            "open_pages": open_pages,
                            "palaeographer": _doc_get(doc_after, "palaeographer"),
                            "palaeographer_model": _doc_get(doc_after,
                                                            "palaeographer_model"),
                            "editor": _doc_get(doc_after, "editor"),
                            "editor_model": _doc_get(doc_after, "editor_model"),
                            "provenance_changed": provenance_changed,
                            "previous_reading": previous})

        if dry_run:
            return {
                "handoff_id": handoff_id,
                "dry_run": True,
                "documents": applied,
                "counts": counts,
                "conflicts": conflicts,
                "refused": refused,
                "stale": stale,
            }

        release(cfg, handoff_id, STATE_APPLIED)
        if pending_index and verbose:
            ids = " ".join(f"--doc {i}" for i in pending_index)
            print(f"  applied without embedding: search still shows the OLD text for "
                  f"{len(pending_index)} document(s) — run\n"
                  f"    pha reindex {ids}", flush=True)
        return {
            "handoff_id": handoff_id,
            "documents": applied,
            "counts": counts,
            "conflicts": conflicts,
            "refused": refused,
            "indexed": bool(index),
            "index_doc_ids": pending_index,
            "stale": stale,
        }
    finally:
        conn.close()
        locks.release(lock)


def _all_editors(conn, doc_id: int):
    return conn.execute(
        "SELECT DISTINCT editor FROM page_edits WHERE page_id IN "
        "(SELECT id FROM pages WHERE document_id = ?)", (doc_id,)
    ).fetchall()
