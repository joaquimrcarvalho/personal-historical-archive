from __future__ import annotations

import argparse
import os
import json
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from . import addresses
from . import bibliography
from . import db
from . import manage
from .config import EMBED_SOURCE_TEXT, Config, user_settings_file
from .extract import is_supported, resolve_editor_id, resolve_encoder_id, resolve_palaeographer_id, resolve_prompt, encoder_files_for
from .ingest import (
    encode_pages,
    edit_all,
    encode_documents,
    make_vision_client,
    plan_page_rescan,
    prune_orphan_renders,
    prune_redundant_edited_dirs,
    reindex_all,
    scan_once,
    sync_bibliography,
    unpin_pages,
    watch,
    write_document_pages,
    write_records_file,
)
from .model_client import ModelClient, ModelError
from .filters import FilterError
from .sidecar import resolve_sidecar
from .subproc import harden_stdio, run_text, run_utf8, utf8_child_env
from .doctor import ENGINES as DOCTOR_ENGINES


def _client(cfg: Config, base_url: str, timeout_s: int) -> ModelClient:
    return ModelClient(base_url, timeout_s=timeout_s)


def _fmt_ts(ts: float | None) -> str:
    if not ts:
        return "-"
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


# A 'processing' document whose row has not moved for this long is called out in
# `pha status`: without it, a stalled request is indistinguishable from a
# healthy one (see enhancements/pha-request-stall-timeout-bug-report.md, F3).
_STALL_STATUS_S = float(os.environ.get("PHA_STALL_WARN_S", "1800"))


def _age_str(seconds: float) -> str:
    """Compact age: `45s`, `12m`, `4h17m`, `2d`."""
    seconds = max(0, int(seconds))
    if seconds < 90:
        return f"{seconds}s"
    if seconds < 5400:
        return f"{seconds // 60}m"
    if seconds < 172800:
        return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"
    return f"{seconds // 86400}d"


# --------------------------------------------------------------------------- commands

def _parse_pages(values) -> set[int] | None:
    """Parse repeated `--page N` / `--page N,M` into a set (None when absent).

    Tolerates a bare int/str as well as the list argparse's `action="append"`
    produces, so callers that build the args namespace by hand work too."""
    if not values:
        return None
    if isinstance(values, (int, str)):
        values = [values]
    out: set[int] = set()
    for raw in values:
        for tok in str(raw).replace(";", ",").split(","):
            tok = tok.strip()
            if not tok:
                continue
            try:
                n = int(tok)
            except ValueError:
                print(f"error: --page expects page numbers, got {tok!r}", file=sys.stderr)
                sys.exit(2)
            if n < 1:
                print(f"error: --page must be >= 1 (got {n})", file=sys.stderr)
                sys.exit(2)
            out.add(n)
    return out or None


# Default ceiling for `--wait` (seconds). A bound is mandatory: on a typical
# machine the embedding endpoint is the SAME LM Studio that serves a scan's
# vision model, so "wait for the embed server" can mean "wait for the scan".
LOCK_WAIT_DEFAULT_S = 300.0


def _add_wait_args(p) -> None:
    """`--wait[=SECONDS]` / `--no-wait` for a lock-taking command."""
    p.add_argument("--wait", nargs="?", type=float, const=LOCK_WAIT_DEFAULT_S,
                   default=None, metavar="SECONDS",
                   help="queue for a busy model server instead of refusing, up to "
                        f"SECONDS (default {LOCK_WAIT_DEFAULT_S:.0f}s when the flag is "
                        "bare; PHA_LOCK_WAIT sets the default for every command)")
    p.add_argument("--no-wait", action="store_true",
                   help="refuse immediately even when PHA_LOCK_WAIT asks to wait")


def _lock_wait_s(args) -> float:
    """This run's lock-queue ceiling: `--wait[=SECONDS]` > `PHA_LOCK_WAIT` > 0.

    `--no-wait` forces 0 (today's refuse-immediately behaviour) even when the
    environment asks to wait."""
    if getattr(args, "no_wait", False):
        return 0.0
    wait = getattr(args, "wait", None)
    if wait is not None:
        return max(0.0, float(wait))
    env = os.environ.get("PHA_LOCK_WAIT", "").strip()
    if env:
        try:
            return max(0.0, float(env))
        except ValueError:
            print(f"warning: ignoring PHA_LOCK_WAIT={env!r} (not a number)",
                  file=sys.stderr)
    return 0.0


def cmd_scan(cfg: Config, args) -> None:
    pages = _parse_pages(getattr(args, "page", None))
    if pages and args.watch:
        print("error: --page cannot be combined with --watch (watching is whole-dropbox)",
              file=sys.stderr)
        sys.exit(2)
    if args.watch and (getattr(args, "dry_run", False) or getattr(args, "unpin", False)):
        print("error: --watch cannot be combined with --dry-run/--unpin", file=sys.stderr)
        sys.exit(2)
    if getattr(args, "dry_run", False) and not pages:
        print("error: --dry-run is only meaningful with --page (nothing else to plan)",
              file=sys.stderr)
        sys.exit(2)
    client, pal = make_vision_client(cfg, args.palaeographer)
    print(f"palaeographer: {pal.id} ({pal.description or pal.model})")
    if getattr(args, "path", None):
        print(f"target: {args.path}")
    if pages:
        print(f"page(s): {', '.join(str(p) for p in sorted(pages))}"
              + (" (dry run)" if getattr(args, "dry_run", False) else ""))
    try:
        if args.watch:
            watch(cfg, client, pal, explicit_prompt=args.prompt, debounce_s=args.debounce,
                  path=getattr(args, "path", None))
            return
        res = scan_once(cfg, client, pal, explicit_prompt=args.prompt, reprocess=args.reprocess,
                        path=getattr(args, "path", None),
                        include_leased=getattr(args, "include_leased", False),
                        pages=pages, pal_override=args.palaeographer,
                        model_override=getattr(args, "model", None),
                        dry_run=getattr(args, "dry_run", False),
                        unpin=getattr(args, "unpin", False),
                        pin=not getattr(args, "no_pin", False),
                        force_index=getattr(args, "index", False),
                        wait_s=_lock_wait_s(args))
    finally:
        client.close()
    # a dry run / unpin prints its own report; nothing else to summarise
    if getattr(args, "dry_run", False):
        _print_scan_plan(res)
        return
    if getattr(args, "unpin", False):
        for r in res["results"]:
            if r["action"] == "unpinned":
                print(f"  unpinned {r['unpinned']} page(s) of {r['filename']} "
                      f"— the text is kept; a later scan may re-read them")
            else:
                print(f"  {r.get('reason', 'nothing to unpin')}")
        return
    summary = {"ingested": 0, "skipped": 0, "error": 0, "stalled": 0, "rescanned": 0}
    for r in res["results"]:
        summary[r["action"]] = summary.get(r["action"], 0) + 1
        if r["action"] == "ingested":
            print(f"  + {r['filename']} ({r['pages']} pages, prompt: {r['prompt']})")
            for p in r.get("kept_pinned") or []:
                print(f"    · kept pinned page {p} (re-read earlier with a chosen model; "
                      f"`pha scan --unpin --path …` releases it)")
        elif r["action"] == "rescanned":
            _print_page_rescan(r)
        elif r["action"] == "error":
            print(f"  ! {r['filename']}: {r['error']}", file=sys.stderr)
        elif r["action"] == "stalled":
            # Pages the provider never answered for: abandoned for THIS pass,
            # nothing recorded as failed, the document stays 'processing'.
            stalled_pages = ", ".join(str(p) for p in (r.get("stalled") or []))
            print(f"  ⏱ {r['filename']}: {len(r.get('stalled') or [])} page(s) abandoned "
                  f"(model stalled): {stalled_pages} — re-run `pha scan` to retry them",
                  file=sys.stderr)
    print(f"scanned {res['scanned']} file(s): {summary}")
    _print_space_hint(cfg)


def _print_space_hint(cfg: Config) -> None:
    """Offer the reading-copy sweep when the disk is nearly full (see
    render_maintenance.space_hint). Never a prompt: a scan runs unattended."""
    from .render_maintenance import space_hint

    try:
        hint = space_hint(cfg)
    except Exception:  # noqa: BLE001 - a hint must never fail the command
        return
    if hint:
        print(f"  ⚠ {hint}")


def _print_scan_plan(res: dict) -> None:
    """`pha scan --page N --dry-run`: what would happen, with no model call."""
    for r in res["results"]:
        if r["action"] != "planned":
            print(f"  ! {r.get('error') or r.get('reason') or r['action']}", file=sys.stderr)
            continue
        print(f"plan for {r['filename']} ({r['path']}):")
        for e in r["plan"]:
            if e["action"] == "error":
                print(f"  page {e['page']}: ! {e['reason']}")
            elif e["action"] == "refused":
                print(f"  page {e['page']}: refused — {e['reason']}")
            else:
                frm = e["from"]
                kept = " (human edit kept)" if e["human_edit_kept"] else ""
                pin = " [pinned]" if e["pinned"] else ""
                print(f"  page {e['page']}: re-read (was "
                      f"{frm['palaeographer'] or '?'}@{frm['model'] or '?'}, "
                      f"{e['chars']} chars){pin}{kept}")


def _print_page_rescan(r: dict) -> None:
    """One line per re-read page: before → after, and what followed."""
    for d in r.get("details") or []:
        frm, to = d["from"], d["to"]
        print(f"  ↻ {r['filename']} page {d['page']}: "
              f"{frm['palaeographer'] or '?'}@{frm['model'] or '?'} → "
              f"{to['palaeographer']}@{to['model'] or '?'} "
              f"({d['chars']['before']} → {d['chars']['after']} chars"
              + (", pinned" if d["pinned"] else ", not pinned") + ")")
    if r.get("edited_pages"):
        print(f"  ↻ page(s) {', '.join(str(p) for p in r['pages'])} re-edited and re-indexed")
    for p in r.get("refused_reviewed") or []:
        print(f"  ! page {p}: human-reviewed — not re-read "
              f"(run `pha review --unset --doc <doc> --page {p}` to release it)",
              file=sys.stderr)
    for f in r.get("failed") or []:
        print(f"  ! page {f['page']}: {f['error']} (previous text kept; retried by a later scan)",
              file=sys.stderr)
    for p in r.get("stalled") or []:
        print(f"  ⏱ page {p}: model stalled — abandoned for this pass; "
              f"re-run `pha scan --page {p}`", file=sys.stderr)
    if r.get("index_error"):
        print(f"  ! re-read but not re-indexed: {r['index_error']} — "
              f"run: pha reindex --doc <doc>", file=sys.stderr)


def cmd_search(cfg: Config, args) -> None:
    client = _client(cfg, cfg.embed_base_url, cfg.embed_timeout_s)
    source = (getattr(args, "source", "all") or "all").lower()
    mode = (args.mode or cfg.default_mode or "hybrid").lower()
    # The notes are memory, so they must be as current as the question — even
    # when THIS query does not read them. A page-only or collection-scoped
    # search is still a moment when the archive is being used, and the note
    # added just before it must be indexed; tying the refresh to `--source`
    # meant a researcher who always searched one collection never indexed a
    # note at all. `ensure_indexed` probes read-only and writes only when a
    # note actually changed, so an unchanged archive pays a hash pass.
    sync_note: str | None = None
    try:
        from . import notes as notes_memory

        sync_note = notes_memory.describe(notes_memory.ensure_indexed(
            cfg,
            embed_client=None if mode == "keyword" else client,
            allow_embed=bool(getattr(args, "force", False)),
            verbose=bool(getattr(args, "verbose", False)),
        ))
    except Exception as e:  # noqa: BLE001 - a stale index must not fail a query
        sync_note = f"notes index could not be refreshed ({e})"
    conn = db.connect(cfg.db_path, readonly=True)
    try:
        res = None
        fields = None
        raw_fields = getattr(args, "field_filters", None) or []
        if raw_fields:
            fields = {}
            for raw in raw_fields:
                name, sep, value = str(raw).partition("=")
                if not sep or not name:
                    print(f"error: --field expects NAME=VALUE (got {raw})", file=sys.stderr)
                    sys.exit(2)
                fields[name] = value
        if not str(args.query or "").strip() and not fields:
            print("error: a query is required unless --field is given", file=sys.stderr)
            sys.exit(2)
        if fields and getattr(args, "source", "all") not in ("records", "all"):
            print("error: --field only applies to --source records or all", file=sys.stderr)
            sys.exit(2)
        try:
            from .search import search as run_search

            res = run_search(conn, client, cfg, args.query, mode=args.mode, limit=args.limit,
                             collection=args.collection,
                             allow_embed=bool(getattr(args, "force", False)),
                             source=getattr(args, "source", "all"),
                             encoder=getattr(args, "encoder", None),
                             record_kind=getattr(args, "record_kind", None),
                             fields=fields,
                             ignore_case=bool(getattr(args, "ignore_case", False)))
        except ModelError as e:
            print(f"model error: {e}", file=sys.stderr)
            sys.exit(2)
        if sync_note and res is not None:
            parts = [n for n in (sync_note, res.get("note")) if n]
            res["note"] = " | ".join(parts) if parts else None
        # Point each hit at its full page: the library file + the pha page cmd.
        # A note hit is not a page — it points at the note file instead.
        if res and res.get("results"):
            from .ingest import library_page_path

            for r in res["results"]:
                r["page_file"] = None
                if r.get("kind") == "note":
                    r["note_file"] = r.get("path")
                    continue
                doc = db.get_document(conn, r["document_id"])
                if doc is None:
                    continue
                if r.get("page_no") is None:
                    continue
                doc = dict(doc)
                pg = conn.execute(
                    "SELECT source_name FROM pages WHERE document_id=? AND page_no=?",
                    (doc["id"], r["page_no"]),
                ).fetchone()
                edited = r.get("variant") == "edited"
                r["page_file"] = library_page_path(
                    cfg, doc, r["page_no"], variant="edited" if edited else "raw",
                    source_name=pg["source_name"] if pg else None,
                    editor_id=doc.get("editor") or None)
                if r["page_file"] is not None:
                    r["page_file"] = str(r["page_file"])
    finally:
        client.close()
        conn.close()
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    _print_search(res, args, source=source)


def _short_collection(value) -> str:
    """A readable shelf: 'reference-works/francisco-rodrigues-hcjap'."""
    parts = [p for p in str(value or "").split("/") if p]
    if parts and parts[0] == "collections":
        parts = parts[1:]          # every collection is under collections/
    return "/".join(parts[-2:]) if parts else "(root)"


def _one_line(text, width: int = 104) -> str:
    flat = " ".join(str(text or "").split())
    return flat if len(flat) <= width else flat[: width - 1] + "\u2026"


def _print_search(res: dict, args, source: str = "all") -> None:
    """Search hits, readable: the citation first, the snippet under it.

    The old layout put two bracketed tags and the full collection path on one
    line, then the snippet, then a library path and a command — four wrapping
    lines per hit. What a historian needs first is *which document and page*,
    so the citation leads and everything else is short or behind --verbose.
    Equal scores are marked `=` because they are a tie, not a ranking.
    """
    if res.get("note"):
        print(f"note: {res['note']}")
    if not res.get("results"):
        print("no results")
        return
    scope = [f'mode: {res.get("mode")}', f"source: {source}"]
    collection = getattr(args, "collection", None)
    if collection:
        scope.append(f"collection: {collection}")
    scope.append(f"hits: {len(res['results'])}")
    print(f'query: "{getattr(args, "query", "")}"  ·  ' + "  ·  ".join(scope))
    print()
    previous = None
    for i, r in enumerate(res["results"], 1):
        kind = r.get("kind") or "page"
        score = r.get("score")
        tie = (score is not None and previous is not None
               and abs(float(score) - float(previous)) < 1e-12)
        previous = score
        if kind == "note":
            tag = "note"
            name = r.get("note") or ""
            ident = ""
            where = ""
            detail = _short_collection(r.get("note_file") or r.get("path") or "")
            command = ""
        elif kind == "record":
            tag = f"rec:{r.get('record_kind') or 'record'}"
            name = r.get("filename") or ""
            ident = f"doc {r.get('document_id')}"
            where = (f"p.{r['page_no']}" if r.get("page_no") is not None
                     else "no page")
            detail = _short_collection(r.get("collection"))
            command = (f"  ·  pha page {r.get('document_id')} {r['page_no']}"
                       if r.get("page_no") is not None
                       else f"  ·  pha records --doc {r.get('document_id')}")
        else:
            tag = r.get("variant") or "raw"
            name = r.get("filename") or ""
            ident = f"doc {r.get('document_id')}"
            where = (f"p.{r['page_no']}" if r.get("page_no") is not None else "")
            detail = _short_collection(r.get("collection"))
            command = ""
            if r.get("page_no") is not None:
                command = (f"  ·  pha page {r['document_id']} {r['page_no']}"
                           + (" --edited" if r.get("variant") == "edited" else ""))
        score_txt = ""
        if score is not None:
            score_txt = f'  {"= " if tie else "  "}{float(score):.4f}'
        print(f"{i:2d}  {tag:9s} {name[:54]:54s} {ident:7s} {where:7s}{score_txt}")
        if detail or command:
            print(f"    {detail}{command}".rstrip())
        snippet = _one_line(r.get("snippet"))
        if snippet:
            print(f'    \u201c{snippet}\u201d')
        if getattr(args, "verbose", False) and r.get("page_file"):
            print(f"    file: {r['page_file']}")
    print(f"\n{len(res['results'])} result(s) in mode '{res['mode']}'")


def cmd_skills(cfg: Config, args) -> None:
    """`pha skills [status|update]` — the bundled skills inside the archive.

    pha ships skills *into* the archive, and it keeps improving them. A file the
    owner has not touched is refreshed; a file they edited is reported and left
    alone until they say otherwise — `--replace` takes pha's version after
    backing theirs up.
    """
    from . import archive_skills

    archive_dir = cfg.archive_dir
    action = getattr(args, "skills_cmd", None) or "status"
    # In the pha checkout the `skills/` folder IS the authored source, not a
    # seeded copy: stamping or replacing it here would edit pha's own payload.
    try:
        if archive_dir.resolve() == cfg.root.resolve():
            print("this archive is the pha checkout: skills/ here is the source "
                  "pha ships from, so there is nothing to update.")
            return
    except OSError:
        pass

    if action == "update":
        report = archive_skills.apply_skill_updates(
            archive_dir,
            replace=bool(getattr(args, "replace", False)),
            only=list(getattr(args, "skill", None) or []),
        )
        if getattr(args, "json", False):
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return
        changed = (len(report["created"]) + len(report["stamped"])
                   + len(report["updated"]) + len(report["replaced"]))
        kept = [p for p in report["kept"] if p != "README.md"]
        if changed:
            print(f"skills: {len(report['created'])} created, "
                  f"{len(report['stamped'])} stamped, "
                  f"{len(report['updated'])} updated, "
                  f"{len(report['replaced'])} replaced")
        elif kept:
            print("skills: nothing to update automatically")
        else:
            print("skills: already up to date")
        if report["backup"]:
            print(f"  your previous versions are in {report['backup']}")
        if kept:
            print(f"  {len(kept)} file(s) kept because they were edited here "
                  f"(or predate the stamp):")
            for p in kept:
                print(f"    skills/{p}")
            print("  take pha's version with "
                  "`pha skills update --replace <path>` (yours is backed up first)")
        return

    states = archive_skills.skill_states(archive_dir)
    if getattr(args, "json", False):
        print(json.dumps(states, ensure_ascii=False, indent=2))
        return
    labels = {
        "current": "up to date",
        "stamp": "up to date (stamp missing)",
        "update": "update available (unmodified — `pha skills update`)",
        "modified": "edited here; pha's version differs (`--replace` to take it)",
        "unverified": "predates pha's stamp; cannot tell whether edited (`--replace` to take pha's)",
        "missing": "missing from the archive (re-created on the next run)",
    }
    counts: dict[str, int] = {}
    for s in states:
        counts[s["state"]] = counts.get(s["state"], 0) + 1
    for s in states:
        if s["state"] == "current":
            continue
        print(f"  {s['state']:<10s} {s['path']}")
        print(f"             {labels[s['state']]}")
    if counts.get("current") == len(states):
        print(f"skills: all {len(states)} bundled files are up to date")
    else:
        print()
        print(f"skills: {counts.get('current', 0)} up to date, "
              f"{len(states) - counts.get('current', 0)} need attention "
              f"(of {len(states)} bundled files)")
        print("  `pha skills update` applies the unmodified updates; "
              "`--replace` also takes pha's version of the files you edited.")


def cmd_notes(cfg: Config, args) -> None:
    """`pha notes [list|index|show]` — the notes folder as the archive's memory.

    Notes are the researcher's own conclusions (identifications, rejected
    hypotheses, drafts). They are never documents: this command only indexes
    them for search, so a later question can find what was already worked out.
    """
    from . import notes as notes_memory

    action = getattr(args, "notes_cmd", None) or "list"

    if action == "index":
        names = [str(n).strip() for n in (getattr(args, "names", None) or [])
                 if str(n).strip()]
        if names:
            # A typo must not look like success: a name with neither a file nor
            # an indexed row is reported before anything is written.
            files = {p.stem for p in notes_memory.note_files(cfg)}
            inspect = db.connect(cfg.db_path, readonly=True)
            try:
                indexed = {r["name"] for r in db.all_notes(inspect)}
            finally:
                inspect.close()
            unknown = [n for n in names if n not in files and n not in indexed]
            if unknown:
                print("error: no note named " + ", ".join(repr(n) for n in unknown)
                      + f" in {cfg.notes}", file=sys.stderr)
                sys.exit(2)
        client = _client(cfg, cfg.embed_base_url, cfg.embed_timeout_s)
        try:
            conn = db.connect(cfg.db_path)
            try:
                res = notes_memory.index_notes(
                    cfg, conn, embed_client=client,
                    force=bool(getattr(args, "force", False)),
                    verbose=not bool(getattr(args, "json", False)),
                    only=names or None,
                )
            finally:
                conn.close()
        finally:
            client.close()
        if getattr(args, "json", False):
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return
        if res.get("error"):
            print(f"! {res['error']}", file=sys.stderr)
        if not res["indexed"] and not res["removed"]:
            scope = "the named note(s)" if names else "notes"
            print(f"{scope}: already up to date ({res['unchanged']} unchanged)")
            return
        chunks = f" in {res.get('chunks', 0)} chunk(s)" if res.get("chunks") else ""
        print(f"notes: {res['indexed']} indexed ({res['embedded']} embedded"
              f"{chunks}, {res['text_only']} text-only), {res['removed']} removed, "
              f"{res['unchanged']} unchanged")
        return

    if action == "show":
        name = str(getattr(args, "name", "") or "").strip()
        if not name:
            print("error: a note name is required", file=sys.stderr)
            sys.exit(2)
        path = Path(cfg.notes) / (name if name.endswith(".md") else name + ".md")
        if not path.is_file():
            print(f"error: no note named {name!r} in {cfg.notes}", file=sys.stderr)
            sys.exit(2)
        print(path.read_text(encoding="utf-8", errors="replace"))
        return

    conn = db.connect(cfg.db_path, readonly=True)
    try:
        rows = db.all_notes(conn)
    finally:
        conn.close()
    if getattr(args, "json", False):
        print(json.dumps([
            {"name": r["name"], "title": r["title"], "path": r["path"],
             "embedded": r["embedding"] is not None}
            for r in rows
        ], ensure_ascii=False, indent=2))
        return
    if not rows:
        print("no notes indexed yet; run `pha notes index` "
              "(or just `pha search`, which indexes them on demand)")
        return
    for r in rows:
        mark = "" if r["embedding"] is not None else "   (text-only)"
        print(f"  {r['name']:<46s} {r['title'] or ''}{mark}")
    print(f"\n{len(rows)} note(s) — `pha notes show <name>` to read one, "
          f"`pha search \"…\" --source notes` to query them")


def _resolve_doc_for_page(conn, target: str):
    """Find a document by numeric id or filename substring; returns (doc, matches)
    where matches lists candidates when the target is ambiguous."""
    from . import db as _db

    docs = _db.list_documents(conn, limit=10000)
    try:
        doc_id = int(str(target).strip())
        for d in docs:
            if d["id"] == doc_id:
                return d, []
    except ValueError:
        pass
    matches = [d for d in docs if str(target).lower() in (d["filename"] or "").lower()]
    if len(matches) == 1:
        return matches[0], []
    return None, matches


def cmd_page(cfg: Config, args) -> None:
    """Print the FULL transcription of one page: `pha page <doc> <page> [--edited]`."""
    from .ingest import library_page_path

    conn = db.connect(cfg.db_path, readonly=True)
    try:
        doc, matches = _resolve_doc_for_page(conn, args.doc)
        if doc is None:
            if matches:
                names = ", ".join(f"#{d['id']} {d['filename']}" for d in matches[:8])
                print(f"ambiguous document {args.doc!r} — matches: {names}", file=sys.stderr)
            else:
                print(f"no document matching {args.doc!r}", file=sys.stderr)
            sys.exit(1)
        page = conn.execute(
            "SELECT * FROM pages WHERE document_id=? AND page_no=?",
            (doc["id"], args.page)).fetchone()
        if page is None:
            print(f"document #{doc['id']} ({doc['filename']}) has no page {args.page}",
                  file=sys.stderr)
            sys.exit(1)
        edited = bool(getattr(args, "edited", False))
        editor_id = None
        variant_editor = None   # the editor whose FOLDER holds the file
        edit_model = None
        edit_pinned = False
        text = page["raw_text"] or ""
        if edited:
            editor_id = args.editor or doc["editor"]
            variant_editor = editor_id
            # A missing edited variant is a config/state problem, not a crash: name the
            # pass that produces it. Callers (the GUI, MCP clients) show this verbatim.
            edit_hint = (f"pha edit --path {doc['dir_path']}" if doc["dir_path"] else "pha edit")
            if not editor_id:
                print("this document has no editor configured; nothing to show for --edited"
                      " — set an editor in the collection's pha.yaml",
                      file=sys.stderr)
                sys.exit(1)
            if args.editor:
                # An explicit --editor asks for THAT reading, folder-selected.
                e = db.get_page_edit(conn, page["id"], args.editor)
            else:
                # Otherwise serve the page's EFFECTIVE edit: a human correction,
                # else a deliberate per-page override (`pha edit --page N
                # --editor X --model Y`), else the document's editor.
                e = db.effective_edit_for_page(conn, page["id"], doc["editor"])
            if e is not None and e["text"]:
                text = e["text"]
                editor_id = e["editor"]
                edit_model = db.row_get(e, "editor_model")
                edit_pinned = bool(db.row_get(e, "pinned_at"))
            else:
                print(f"no edited text for page {args.page} (editor {editor_id})"
                      f" — run: {edit_hint}",
                      file=sys.stderr)
                sys.exit(1)
        pf = library_page_path(cfg, doc, args.page,
                               variant="edited" if edited else "raw",
                               source_name=page["source_name"], editor_id=variant_editor)
        # Stable identity + everything an external consumer needs (the render, and
        # the full variant set) so it never re-derives the sha256 join or the
        # `edited-<editor>[@model]` directory grammar itself.
        rel_path = addresses.document_rel_path(cfg, doc)
        slug = addresses.doc_slug(rel_path)
        render = addresses.render_path(cfg, doc, args.page, page["source_name"])
        total = doc["page_count"] or 0
        bib, _bib_warning = bibliography.load_bibliography(doc)
        meta = {
            "document_id": doc["id"],
            "filename": doc["filename"],
            "collection": doc["dir_path"] or "(root)",
            "source": doc["path"],
            "page_no": args.page,
            "variant": "edited" if edited else "raw",
            "editor": editor_id,
            "palaeographer": doc["palaeographer"],
            # Per-page reading provenance: a targeted re-read (`pha scan --page N`)
            # records the pair that read THIS page and pins it. They are None on a
            # page read by the document's configured pair.
            "page_palaeographer": db.row_get(page, "palaeographer"),
            "page_model": db.row_get(page, "palaeographer_model"),
            "pinned": bool(db.row_get(page, "pinned_at")),
            "reviewed": bool(db.row_get(page, "reviewed_at")),
            # Per-page EDIT provenance: the editor/model that produced the served
            # edited text, and whether it is a deliberate per-page override.
            "page_editor": editor_id if edited else None,
            "page_editor_model": edit_model if edited else None,
            "edit_pinned": edit_pinned if edited else False,
            "page_file": str(pf) if pf else None,
            "slug": slug,
            "rel_path": rel_path,
            "sha256": doc["sha256"],
            "render": str(render) if render else None,
            "render_exists": render is not None,
            "variants": addresses.variant_files(cfg, doc, args.page, page["source_name"]),
            # Navigation: the served viewer flips pages, and these are the same
            # links so an agent can walk a document without a second lookup.
            "page_count": total,
            "prev_page": args.page - 1 if args.page > 1 else None,
            "next_page": args.page + 1 if (total and args.page < total) else None,
            # The document's bibliographic reference, when it has a sidecar.
            "reference": bibliography.compose_reference(bib) if bib else None,
            "reference_source": bib.source_path if bib else None,
            "reference_verified": (not bib.is_unverified()) if bib else None,
            "bibliography": bib.to_dict() if bib else None,
            "page_url": addresses.viewer_url(cfg.serve_base_url, slug, args.page),
            "overview_url": addresses.overview_url(cfg.serve_base_url, slug),
            # Encoder records for this page, as served JSON (the inline
            # `encoded` list below is the same set of records).
            "records_url": addresses.records_url(cfg.serve_base_url, slug, args.page),
        }
        if getattr(args, "json", False):
            # `encoded`: the encoder records that START on this page, parsed
            # (same shape as MCP pha_get_page). Always a list, so a consumer
            # can iterate without a null check.
            print(json.dumps({**meta,
                              "encoded": db.page_records(conn, doc["id"], args.page),
                              "text": text}, ensure_ascii=False, indent=2))
            return
        print(f"== {doc['filename']} — page {args.page}"
              + (f" [{editor_id}]" if edited else " [raw]") + " ==")
        print(f"   slug: {slug}")
        if pf:
            print(f"   file: {pf}")
        print("")
        print(text or "(no text)")
    finally:
        conn.close()


def cmd_records(cfg: Config, args) -> None:
    """List the structured records the encoders produced (`pha records`).

    The browse counterpart of `pha search --source records`: no text query and
    no model call, so it also works on an archive whose record index was never
    rebuilt. Filters combine (document, collection, encoder, kind, exact JSON
    field); --limit/--offset page through a large encoder output, and --json is
    the stable shape for agents and the view.
    """
    raw_fields = getattr(args, "field_filters", None) or []
    fields: dict[str, str] = {}
    for raw in raw_fields:
        name, sep, value = str(raw).partition("=")
        if not sep or not name:
            print(f"error: --field expects NAME=VALUE (got {raw})", file=sys.stderr)
            sys.exit(2)
        fields[name] = value
    limit = getattr(args, "limit", None)
    limit = 20 if limit is None else max(1, min(int(limit), 1000))
    offset = max(0, int(getattr(args, "offset", 0) or 0))
    doc = None
    conn = db.connect(cfg.db_path, readonly=True)
    try:
        if getattr(args, "doc", None) is not None:
            doc = db.get_document(conn, args.doc)
            if doc is None:
                print(f"no document #{args.doc}", file=sys.stderr)
                sys.exit(2)
        try:
            listing = db.record_listing(
                conn, limit=limit, offset=offset,
                document_id=doc["id"] if doc is not None else None,
                collection=getattr(args, "collection", None),
                encoder=getattr(args, "encoder", None),
                record_kind=getattr(args, "record_kind", None),
                fields=fields or None,
                ignore_case=bool(getattr(args, "ignore_case", False)),
                page=getattr(args, "page", None),
            )
        except ValueError as exc:
            # An invalid --field name is a usage error, not a crash.
            print(f"error: {exc}", file=sys.stderr)
            sys.exit(2)
        records = [db.record_public(row) for row in listing["records"]]
        total = listing["total"]
    finally:
        conn.close()

    if getattr(args, "json", False):
        print(json.dumps({
            "total": total,
            "limit": limit,
            "offset": offset,
            "records": records,
        }, ensure_ascii=False, indent=2))
        return

    if not total:
        filtered = bool(fields or getattr(args, "doc", None) is not None
                        or getattr(args, "encoder", None)
                        or getattr(args, "record_kind", None)
                        or getattr(args, "collection", None))
        if filtered:
            print("no records match the filters")
        else:
            print("no encoder records yet — add an encoder and run `pha encode`")
        return

    width = _term_width()
    shown_from = offset + 1
    shown_to = offset + len(records)
    if not records:
        # An offset past the end: say so instead of printing an empty page or
        # a nonsensical "showing 100-99" range.
        print(f"no records at offset {offset} (total {total})")
        return
    print(f"records: {total}   (showing {shown_from}-{shown_to})")
    for rec in records:
        where = (f"p.{rec['page_no']}" if rec["page_no"] is not None
                 else "not page-grounded")
        # `pin` = deliberately extracted from one page (`pha encode --page N`);
        # a bulk encode will keep it until `pha encode --unpin`.
        marks = "  [pinned]" if rec.get("pinned") else ""
        print(_fit(
            f"  #{rec['id']:>5d}  [{rec['encoder']}/{rec['kind'] or 'record'}]  "
            f"{rec['filename']}  [{rec['collection']}]  {where}{marks}", width))
        text = str(rec["data"].get("text") or "").strip().replace("\n", " ")
        if text:
            print(_fit(f"           {text}", width))
    if shown_to < total:
        print(f"  … next page: --offset {shown_to}")


def cmd_cite(cfg: Config, args) -> None:
    """Print a durable citation for one page: `pha cite <doc> <page> [--edited]`.

    The citation names the exact FILLED variant (never an empty `*waiting*`
    stub) and carries the stable slug — so the footnote survives a re-scan and
    still says which reading the claim rests on.
    """
    conn = db.connect(cfg.db_path, readonly=True)
    try:
        doc, matches = _resolve_doc_for_page(conn, args.doc)
        if doc is None:
            if matches:
                names = ", ".join(f"#{d['id']} {d['filename']}" for d in matches[:8])
                print(f"ambiguous document {args.doc!r} — matches: {names}", file=sys.stderr)
            else:
                print(f"no document matching {args.doc!r}", file=sys.stderr)
            sys.exit(1)
        if args.editor and args.palaeographer:
            print("give only one of --editor / --palaeographer", file=sys.stderr)
            sys.exit(2)
        page = conn.execute(
            "SELECT * FROM pages WHERE document_id=? AND page_no=?",
            (doc["id"], args.page)).fetchone()
        if page is None:
            print(f"document #{doc['id']} ({doc['filename']}) has no page {args.page}",
                  file=sys.stderr)
            sys.exit(1)

        stage = "edited" if (args.edited or args.editor) else "transcription"
        wanted_id = args.editor if stage == "edited" else args.palaeographer
        variants = addresses.variant_files(cfg, doc, args.page, page["source_name"])
        selected = {k: v for k, v in variants.items() if v["stage"] == stage}
        if wanted_id:
            selected = {k: v for k, v in selected.items() if v["id"] == wanted_id}
        filled = {k: v for k, v in selected.items() if v["filled"]}

        if not filled:
            if selected:
                names = ", ".join(sorted(selected))
                print(f"the {stage} variant(s) for doc {doc['id']} p.{args.page} exist "
                      f"but are empty (waiting): {names}\n"
                      f"run the pass that fills them first "
                      f"(`pha {'edit' if stage == 'edited' else 'scan'} --path {doc['dir_path'] or '.'}`).",
                      file=sys.stderr)
            else:
                hint = f" (with id {wanted_id!r})" if wanted_id else ""
                print(f"no {stage} variant{hint} for doc {doc['id']} p.{args.page}",
                      file=sys.stderr)
            sys.exit(1)

        if len(filled) > 1:
            # Prefer the document's configured id for the stage, but never guess
            # between two filled readings: the caller must say which one.
            preferred = (doc["editor"] if stage == "edited" else doc["palaeographer"]) or None
            narrowed = {k: v for k, v in filled.items() if preferred and v["id"] == preferred}
            if narrowed:
                filled = narrowed
            if len(filled) > 1:
                listed = "\n".join(f"  {k}" for k in sorted(filled))
                flag = "--editor" if stage == "edited" else "--palaeographer"
                print(f"several filled {stage} variants for doc {doc['id']} "
                      f"p.{args.page} — choose one:\n{listed}\n  re-run with {flag} <id>",
                      file=sys.stderr)
                sys.exit(2)

        name = next(iter(filled))
        variant = filled[name]
        rel_path = addresses.document_rel_path(cfg, doc)
        slug = addresses.doc_slug(rel_path)
        label = addresses.variant_label(name)
        # A citation must name the reading the text actually IS. A page overridden
        # per page (`pha scan --page N --palaeographer X` / `pha edit --page N
        # --editor X --model Y`) keeps the document's variant FOLDER but carries
        # its own pair, so label it from the page, not from the folder name.
        page_pair = {"palaeographer": db.row_get(page, "palaeographer") or doc["palaeographer"],
                     "palaeographer_model": (db.row_get(page, "palaeographer_model")
                                             or doc["palaeographer_model"])}
        edit_row = None
        if stage == "edited" and not args.editor:
            edit_row = db.effective_edit_for_page(conn, page["id"], doc["editor"])
            if edit_row is not None and edit_row["text"]:
                label = addresses.variant_label(
                    f"edited-{edit_row['editor']}"
                    + (f"@{db.row_get(edit_row, 'editor_model')}"
                       if db.row_get(edit_row, "editor_model") else ""))
        elif (stage == "transcription" and not args.palaeographer
              and db.row_get(page, "palaeographer")):
            label = addresses.variant_label(
                f"transcription-{page_pair['palaeographer']}"
                + (f"@{page_pair['palaeographer_model']}" if page_pair["palaeographer_model"]
                   else ""))
        render = addresses.render_path(cfg, doc, args.page, page["source_name"])
        # The sidecar on disk is the source of truth, read live so an edited
        # reference shows up without a scan. Absent a sidecar this is exactly
        # the citation `pha cite` has always printed.
        bib, bib_warning = bibliography.load_bibliography(doc)
        if bib_warning:
            print(f"warning: {bib_warning}", file=sys.stderr)
        citation = bibliography.format_citation(
            bib, doc_id=doc["id"], page_no=args.page, variant_label=label,
            filename=doc["filename"])
        payload = {
            "ok": True,
            "citation": citation,
            "slug": slug,
            "rel_path": rel_path,
            "sha256": doc["sha256"],
            "document_id": doc["id"],
            "filename": doc["filename"],
            "page": args.page,
            "stage": stage,
            "variant": name,
            "label": label,
            "filled": True,
            # Per-page provenance of the cited reading (None when the document's
            # own pair produced it), so a client can see a page-level override.
            "page_palaeographer": db.row_get(page, "palaeographer"),
            "page_model": db.row_get(page, "palaeographer_model"),
            "page_editor": (edit_row["editor"] if edit_row is not None else None),
            "page_editor_model": (db.row_get(edit_row, "editor_model")
                                  if edit_row is not None else None),
            "edit_pinned": bool(edit_row is not None
                                and db.row_get(edit_row, "pinned_at")),
            "file": variant["file"],
            "render": str(render) if render else None,
            "render_exists": render is not None,
            # The bibliographic reference behind the citation, so a client can
            # format its own house style without re-parsing the sidecar.
            "reference": bibliography.compose_reference(bib) if bib else None,
            "reference_source": bib.source_path if bib else None,
            "reference_verified": (not bib.is_unverified()) if bib else None,
            "bibliography": bib.to_dict() if bib else None,
            # The viewer (not the bare jpg): a citation should land somewhere the
            # reader can page forward/back from.
            "url": addresses.viewer_url(cfg.serve_base_url, slug, args.page),
            "overview_url": addresses.overview_url(cfg.serve_base_url, slug),
        }
        if getattr(args, "json", False):
            print(json.dumps(payload, ensure_ascii=False, indent=2))
            return
        print(citation)
        print(f"  slug:  {slug}")
        print(f"  page:  {args.page}")
        print(f"  file:  {variant['file']}")
        if bib:
            print(f"  ref:   {bib.source_path}")
        print(f"  url:   {payload['url']}")
    finally:
        conn.close()


def _bib_emit(cfg: Config, conn, args) -> None:
    """`pha bib --to-json | --to-bibtex [<doc>] [--write]` — rewrite a reference
    in the format that suits its next reader.

    MODS is what Zotero exports (a machine interchange format); JSON is the
    structured form a person edits; **BibTeX is the one an agent can draft from
    a scan** with no external tool, and a human can still correct. Without
    `--write` it prints; with it, the sidecar is written beside the document and
    the other formats are removed (they would otherwise win the lookup) unless
    `--keep-others`.
    """
    write = bool(getattr(args, "write", False))
    keep_others = bool(getattr(args, "keep_others", False))
    qualified = bool(getattr(args, "qualified", False))
    origin = getattr(args, "origin", None)
    to_bibtex = bool(getattr(args, "to_bibtex", False))
    target_fmt = "bib" if to_bibtex else "dc"

    if args.doc:
        doc, matches = _resolve_doc_for_page(conn, args.doc)
        if doc is None:
            if matches:
                names = ", ".join(f"#{d['id']} {d['filename']}" for d in matches[:8])
                print(f"ambiguous document {args.doc!r} — matches: {names}", file=sys.stderr)
            else:
                print(f"no document matching {args.doc!r}", file=sys.stderr)
            sys.exit(1)
        docs = [doc]
    else:
        docs = conn.execute("SELECT * FROM documents ORDER BY id").fetchall()

    converted = 0
    skipped = 0
    for doc in docs:
        bib, _warning = bibliography.load_bibliography(doc)
        if bib is None:
            if args.doc:
                print(f"{doc['filename']}: no reference to convert", file=sys.stderr)
                sys.exit(1)
            skipped += 1
            continue
        text = (bibliography.to_bibtex(bib, origin=origin) if to_bibtex
                else bibliography.to_dc_json_text(bib, qualified=qualified))
        if not write:
            print(text, end="")
            return
        target = bibliography.sidecar_path_for(doc, target_fmt)
        target.write_text(text, encoding="utf-8")
        removed = []
        if not keep_others:
            for fmt in bibliography.FORMAT_PRECEDENCE:
                if fmt == target_fmt:
                    continue
                other = bibliography.sidecar_path_for(doc, fmt)
                if other.is_file():
                    other.unlink()
                    removed.append(other.name)
        converted += 1
        print(f"  {doc['filename']}: wrote {target.name}"
              + (f" (removed {', '.join(removed)})" if removed else ""))
    if write:
        sync_bibliography(cfg, conn, verbose=False)
        print(f"{converted} written as {'BibTeX' if to_bibtex else 'JSON'}"
              + (f", {skipped} without a reference" if skipped else ""))


def cmd_bib(cfg: Config, args) -> None:
    """Bibliographic references: coverage, one document's reference, or problems.

    `pha bib`            refresh the stored snapshot and summarise coverage
    `pha bib <doc>`      one document's reference, field by field
    `pha bib --check`    report broken / empty / duplicated sidecars (exit 1)

    The sidecar on disk is the source of truth; this reads it live, and also
    refreshes the DB snapshot that `pha serve` and the MCP tools read.
    """
    conn = db.connect(cfg.db_path)
    try:
        if getattr(args, "to_json", False) or getattr(args, "to_bibtex", False):
            _bib_emit(cfg, conn, args)
            return
        if getattr(args, "doc", None):
            doc, matches = _resolve_doc_for_page(conn, args.doc)
            if doc is None:
                if matches:
                    names = ", ".join(f"#{d['id']} {d['filename']}" for d in matches[:8])
                    print(f"ambiguous document {args.doc!r} — matches: {names}", file=sys.stderr)
                else:
                    print(f"no document matching {args.doc!r}", file=sys.stderr)
                sys.exit(1)
            path, fmt, conflict = bibliography.find_sidecar(doc)
            bib, err = bibliography.load_bibliography(doc)
            warning = conflict or err
            payload = {
                "ok": bib is not None,
                "document_id": doc["id"],
                "filename": doc["filename"],
                "collection": doc["dir_path"] or "(root)",
                "sidecar": str(path) if path else None,
                "source_format": fmt,
                "reference": bibliography.compose_reference(bib) if bib else None,
                "verified": (not bib.is_unverified()) if bib else None,
                "warning": warning,
                "bibliography": bib.to_dict() if bib else None,
            }
            if getattr(args, "json", False):
                print(json.dumps(payload, ensure_ascii=False, indent=2))
                return
            print(f"{doc['filename']}  (#{doc['id']})")
            if bib is None:
                print("  reference: none" + (f" — {warning}" if warning else ""))
                print("  (pha cite falls back to the filename-only citation)")
                return
            print(f"  reference: {payload['reference']}")
            print(f"  sidecar:   {path}  [{fmt}]")
            if bib.creators:
                print("  creators:  " + "; ".join(
                    n.name + (f" ({n.role})" if n.role else "") for n in bib.creators))
            rows = (
                ("volume", bib.part_number),
                ("host", bib.host.title if bib.host else None),
                ("imprint", ", ".join(x for x in (bib.place, bib.publisher, bib.date_issued) if x)),
                ("shelfmark", bib.shelfmark),
                ("repository", bib.repository),
                ("identifiers", "; ".join(
                    f"{i.type}:{i.value}" if i.type else i.value for i in bib.identifiers)),
                ("origin", bib.record_origin),
            )
            for label, value in rows:
                if value:
                    print(f"  {label + ':':<11}{value}")
            print("  verified:  " + ("yes" if payload["verified"]
                                    else "NO — machine-drafted; confirm it or fix the source"))
            if warning:
                print(f"  warning:   {warning}")
            return

        stats = sync_bibliography(cfg, conn, verbose=False)
        docs = conn.execute("SELECT * FROM documents ORDER BY id").fetchall()
        entries: list[dict] = []
        problems: list[tuple] = []
        for d in docs:
            path, fmt, conflict = bibliography.find_sidecar(d)
            bib, err = bibliography.load_bibliography(d)
            entries.append({
                "document_id": d["id"],
                "filename": d["filename"],
                "collection": d["dir_path"] or "(root)",
                "sidecar": str(path) if path else None,
                "source_format": fmt,
                "reference": bibliography.compose_reference(bib) if bib else None,
                "verified": (not bib.is_unverified()) if bib else None,
                "warning": conflict or err,
            })
            if conflict:
                problems.append((d["id"], d["filename"], "two sidecars", conflict))
            elif err:
                problems.append((d["id"], d["filename"], "unreadable sidecar", err))
            elif path is not None and bib is None:
                problems.append((d["id"], d["filename"], "empty sidecar", str(path)))

        referenced = [e for e in entries if e["reference"]]
        unverified = [e for e in entries if e["verified"] is False]
        missing = [e for e in entries if not e["reference"]]

        if getattr(args, "json", False):
            print(json.dumps({
                "ok": not problems,
                "documents": len(entries),
                "referenced": len(referenced),
                "unreferenced": len(missing),
                "unverified": len(unverified),
                "refreshed": stats["parsed"],
                "problems": [{"document_id": i, "filename": f, "kind": k, "detail": det}
                             for i, f, k, det in problems],
                "entries": entries,
            }, ensure_ascii=False, indent=2))
            return

        if getattr(args, "check", False):
            if problems:
                for _i, name, kind, detail in problems:
                    print(f"{name}: {kind} — {detail}")
                sys.exit(1)
            print(f"bibliographic sidecars: {len(referenced)} reference(s), "
                  f"all readable and unambiguous")
            return

        print(f"bibliographic references: {len(referenced)}/{len(entries)} documents"
              f"   ({stats['parsed']} refreshed)")
        if unverified:
            print(f"  {len(unverified)} unverified (machine-drafted) — marked in `pha cite`")
        if problems:
            print("\nproblems")
            for _i, name, kind, detail in problems:
                print(f"  {name}: {kind} — {detail}")
        if missing:
            print(f"\nno reference ({len(missing)})")
            for e in missing:
                print(f"  #{e['document_id']:<4} {e['collection']}/{e['filename']}")
    finally:
        conn.close()


def cmd_open(cfg: Config, args) -> None:
    """Open a page, archive file, or a document's SOURCE in the OS-default application.

    `pha open <doc> <page> [--edited]` resolves a page exactly like `pha page`
    and opens its library .md; `pha open <path>` opens an existing markdown
    file anywhere under the archive (a library page, a note, ...). The OS
    decides which app handles the file — e.g. your markdown editor. pha never
    edits the text itself; the human edits and `pha review` imports.

    `pha open --source <doc|path>` opens the original instead: the PDF, the
    single image, or the directory of page images that was scanned (the OS
    opens a PDF in its viewer and a folder in the file manager). `--source`
    accepts an absolute path, a path relative to the current directory, a
    document id, or a filename substring; the target must still be inside the
    archive."""
    from .ingest import library_page_path

    source = bool(getattr(args, "source", False))
    if source and (args.page is not None or getattr(args, "edited", False)
                   or getattr(args, "editor", None)):
        print("--source opens the original document, not one page: give just "
              "<doc|path> with --source", file=sys.stderr)
        sys.exit(2)

    conn = None
    try:
        if source:
            raw = str(args.doc)
            raw_path = Path(raw).expanduser()
            path_like = raw_path.is_absolute() or "/" in raw or "\\" in raw
            path = raw_path if raw_path.is_absolute() else Path.cwd() / raw_path
            if not path.exists():
                # A path-shaped argument that is gone is a missing source, not a
                # document search: say so plainly.
                if path_like:
                    print(f"no such file or directory: {path}", file=sys.stderr)
                    sys.exit(1)
                # Otherwise accept a document id or filename substring, resolved
                # by the same rule as `pha page`.
                conn = db.connect(cfg.db_path)
                doc, matches = _resolve_doc_for_page(conn, raw)
                if doc is None:
                    if matches:
                        names = ", ".join(f"#{d['id']} {d['filename']}" for d in matches[:8])
                        print(f"ambiguous document {raw!r} — matches: {names}", file=sys.stderr)
                    else:
                        print(f"no document or path matching {raw!r}", file=sys.stderr)
                    sys.exit(1)
                stored = doc["path"]
                if not stored:
                    print(f"document #{doc['id']} ({doc['filename']}) has no source path",
                          file=sys.stderr)
                    sys.exit(1)
                path = Path(stored)
                if not path.is_absolute():
                    path = cfg.dropbox / path
        elif args.page is None:
            path = Path(args.doc).expanduser()
            if not path.is_absolute():
                path = Path.cwd() / path
        else:
            conn = db.connect(cfg.db_path)
            doc, matches = _resolve_doc_for_page(conn, args.doc)
            if doc is None:
                if matches:
                    names = ", ".join(f"#{d['id']} {d['filename']}" for d in matches[:8])
                    print(f"ambiguous document {args.doc!r} — matches: {names}", file=sys.stderr)
                else:
                    print(f"no document matching {args.doc!r}", file=sys.stderr)
                sys.exit(1)
            page = conn.execute(
                "SELECT * FROM pages WHERE document_id=? AND page_no=?",
                (doc["id"], args.page)).fetchone()
            if page is None:
                print(f"document #{doc['id']} ({doc['filename']}) has no page {args.page}",
                      file=sys.stderr)
                sys.exit(1)
            edited = bool(getattr(args, "edited", False))
            editor_id = getattr(args, "editor", None) or (doc["editor"] if edited else None)
            path = library_page_path(cfg, doc, args.page,
                                     variant="edited" if edited else "raw",
                                     source_name=page["source_name"], editor_id=editor_id)
            if path is None:
                # `pha scan` does not rewrite a finished document (nothing is
                # stale), so it is not a cure: name the command that rebuilds
                # library files from the database, scoped to this document.
                print(f"no library file on disk for {doc['filename']} page {args.page}"
                      + (" (edited)" if edited else "")
                      + f" — run `pha export --doc {doc['id']}` to rewrite it "
                        "from the database", file=sys.stderr)
                sys.exit(1)
        target = path.resolve()
        arc = Path(cfg.archive_dir).resolve()
        try:
            target.relative_to(arc)
        except ValueError:
            print(f"{target} is not inside the archive ({arc})", file=sys.stderr)
            sys.exit(1)
        if source:
            # A directory of page images is as valid a source as a single file.
            if not target.exists():
                print(f"no such file or directory: {target}", file=sys.stderr)
                sys.exit(1)
        else:
            if not target.is_file():
                print(f"no such file: {target}", file=sys.stderr)
                sys.exit(1)
            if target.suffix.lower() not in (".md", ".yaml", ".yml"):
                print(f"can only open markdown or yaml files in the archive: {target}",
                      file=sys.stderr)
                sys.exit(1)
        _open_with_os_default(target)
    finally:
        if conn is not None:
            conn.close()


def _open_with_os_default(path: Path) -> None:
    """Open `path` with the OS-default application (fire and forget).

    macOS uses `open`, Linux `xdg-open`, Windows `os.startfile`; the OS
    decides which app handles the file (e.g. a markdown editor for .md).
    Exits non-zero with a message when no opener is available (headless or
    remote runs) or the opener fails."""
    if os.name == "nt":
        os.startfile(str(path))  # type: ignore[attr-defined]
        return
    opener = "open" if sys.platform == "darwin" else "xdg-open"
    try:
        r = run_text([opener, str(path)], timeout=30)
    except FileNotFoundError:
        print(f"no '{opener}' opener on this system — open {path} yourself", file=sys.stderr)
        sys.exit(1)
    except subprocess.TimeoutExpired:
        print(f"'{opener}' did not return — open {path} yourself", file=sys.stderr)
        sys.exit(1)
    if r.returncode != 0:
        print(f"could not open {path}: {(r.stderr or r.stdout or '').strip() or 'opener failed'}",
              file=sys.stderr)
        sys.exit(1)
    print(f"opened: {path}")


def cmd_pending(cfg: Config, args) -> None:
    """List library page files a human edited that are not yet imported into the DB.

    This is where the database is out of sync with the library files on disk: the
    file was edited (in an external editor, say) but `pha review` has not imported
    the correction. `--doc N` limits the walk to one document (cheap); otherwise
    every library page file is checked. The `--json` form is what the PHA view
    uses to mark pages that need attention.
    """
    from .ingest import pending_review_files

    conn = db.connect(cfg.db_path, readonly=True)
    try:
        pending = pending_review_files(cfg, conn, doc_id=getattr(args, "doc", None))
        needs_edit = any(x["variant"].startswith("transcription-") for x in pending)
        if getattr(args, "json", False):
            print(json.dumps({
                "ok": True,
                "count": len(pending),
                # the pha passes that bring the DB back in sync, in order
                "needs": {"review": bool(pending), "edit": needs_edit, "reindex": bool(pending)},
                "pending": [
                    {"document_id": x["document_id"], "page_no": x["page_no"],
                     "variant": x["variant"], **({"editor": x["editor"]} if "editor" in x else {})}
                    for x in pending
                ],
            }, ensure_ascii=False, indent=2))
            return
        if not pending:
            print("up to date: no library corrections are waiting to be imported")
            return

        def get_doc(d_id):
            return conn.execute(
                "SELECT filename, dir_path FROM documents WHERE id=?", (d_id,)).fetchone()

        print("\n".join(_pending_summary_lines(pending, get_doc)))
    finally:
        conn.close()


def cmd_info(cfg: Config, args) -> None:
    """Print the archive's resolved paths (read-only and fast).

    Config only — it opens no database and probes no engines. That matters for
    callers that just need to LOCATE the archive (the PHA view, an agent):
    `pha status` walks every library page file (minutes on a large archive) and
    `pha doctor` probes the engine binaries, while this is just config loading.

    It also ANSWERS "is there an archive here?" instead of refusing to: the
    fresh-install guard prompts (and on a non-interactive run, exits) for most
    commands, which left a discovery caller with prose on stderr and no
    structured answer — the DSH PHA View died on exactly that. So `info`
    reports `configured` plus a machine-readable source and always emits its
    JSON; `pha info` on a bare directory is a successful report, not an error.
    See D3 in enhancements/pha-archive-pointer-loss-bug-report.md.
    """
    # WHERE the archive came from is recorded by `Config.load`, where the
    # precedence (env > legacy .env > config.yaml > default) is decided, so this
    # cannot disagree with what was actually used.
    source = _ARCHIVE_SOURCE_TEXT.get(cfg.archive_source_kind, "default (project root)")
    configured = not _archive_unconfigured(cfg)
    info = {
        "archive_dir": str(cfg.archive_dir),
        "archive_source": source,
        # stable, machine-readable twin of `archive_source` (prose is for humans
        # and must stay parseable-by-eye, not by string-matching)
        "archive_source_kind": cfg.archive_source_kind,
        # False = the project-root fallback, i.e. no archive is configured AND
        # the default one holds no documents. Discovery must not treat the
        # directory as usable on this answer alone.
        "configured": configured,
        "db_path": str(cfg.db_path),
        "dropbox": str(cfg.dropbox),
        "library": str(cfg.library),
        "renders": str(cfg.renders),
        "bin": str(cfg.bin),
        "notes": str(cfg.notes),
        "models": str(cfg.models_dir),
        "palaeographers": str(cfg.palaeographers_dir),
        "editors": str(cfg.editors_dir),
        "encoders": str(cfg.encoders_dir),
        "filters": str(cfg.filters_dir),
    }
    # WHERE the tool itself is on this machine: the archive's agent-facing
    # trace (pha-location.md / .pha/location.json) says the same thing, but an
    # agent that can already run pha should not have to read a file to learn
    # how to run pha. Best-effort: never let discovery break `pha info`.
    try:
        from .location import build_location

        loc = build_location(cfg)
        info["pha_version"] = loc["pha"]["version"]
        info["pha_command"] = loc["pha"]["command"] or " ".join(loc["pha"]["module"])
        info["pha_module_command"] = " ".join(loc["pha"]["module"])
        info["pha_python"] = loc["pha"]["python"]
        info["location_file"] = loc["location_file"]
    except Exception:  # noqa: BLE001 - info must stay read-only and unbreakable
        pass
    if getattr(args, "json", False):
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return
    for key, value in info.items():
        print(f"{key}: {value}")
    if not configured:
        # stderr, never stdout: the paths above stay pipeable, and this is a
        # NOTICE about them rather than part of them.
        print(f"warning: no archive is configured — this is the project-root "
              f"default ({cfg.archive_dir}). Point pha at one with "
              f"`pha set archive-dir <path>`, or create one with "
              f"`pha init-archive ~/pha-home`.", file=sys.stderr)


def _shown_sidecar_path(cfg: Config, path) -> str:
    """A sidecar path shown dropbox-relative when it lives inside the dropbox."""
    try:
        return Path(path).resolve().relative_to(cfg.dropbox.resolve()).as_posix()
    except (ValueError, OSError):
        return str(path)


def cmd_config(cfg: Config, args) -> None:
    """Show (and if needed generate) how a document/collection is processed.

    Resolves the effective palaeographer / editor / prompt, preferring a `pha.yaml`
    sidecar over the legacy `palaeographer` / `editor` selection files. With
    `--write` — or automatically when no pha.yaml exists or legacy selection files
    are still present — it generates the pha.yaml from the resolved configuration,
    so the collection stops relying on the legacy layout.

    Encoders are deliberately not written: leaving them out keeps the current
    directory-discovery behaviour for the encoder stage.
    """
    import yaml

    from .migrate import _SCHEMA_MODELINE
    from .sidecar import resolve_stages

    conn = None
    document = None
    try:
        if getattr(args, "path", None):
            p = (cfg.dropbox / args.path).resolve()
            is_dir = p.is_dir()
            sel_dir, stem = (p, None) if is_dir else (p.parent, p.stem)
            label = args.path
        else:
            if not getattr(args, "doc", None):
                print("give --doc <id|filename substring> or --path <dropbox-relative path>",
                      file=sys.stderr)
                sys.exit(2)
            conn = db.connect(cfg.db_path, readonly=True)
            doc, matches = _resolve_doc_for_page(conn, args.doc)
            if doc is None:
                if matches:
                    names = ", ".join(f"#{d['id']} {d['filename']}" for d in matches[:8])
                    print(f"ambiguous document {args.doc!r} — matches: {names}", file=sys.stderr)
                else:
                    print(f"no document matching {args.doc!r}", file=sys.stderr)
                sys.exit(1)
            p = Path(doc["path"]).resolve()
            sel_dir, stem = p.parent, p.stem
            label = doc["filename"]
            rel_path = addresses.document_rel_path(cfg, doc)
            document = {
                "id": doc["id"],
                "filename": doc["filename"],
                "slug": addresses.doc_slug(rel_path),
                "rel_path": rel_path,
                "sha256": doc["sha256"],
                "page_count": doc["page_count"],
            }

        resolved = resolve_stages(cfg, sel_dir, stem=stem, sidecar_stem=stem)
        sc = resolved.pop("sidecar")

        # the legacy layout: a `palaeographer` / `editor` file next to the documents
        legacy = [f.name for f in
                  [sel_dir / n for n in ("palaeographer", "palaeographer.txt", "palaeographer.md",
                                         "editor", "editor.txt", "editor.md")]
                  if f.is_file()]
        target = sc.source if sc.source is not None else (sel_dir / "pha.yaml")

        generated = False
        # Generate only when the collection has no pha.yaml anywhere on its chain.
        # Regenerating whenever the legacy files merely still exist would clobber a
        # pha.yaml the historian has since edited (the sidecar already wins over
        # them), so the write is idempotent.
        if getattr(args, "write", False) and sc.source is None:
            body: dict = {}
            # `model:` in pha.yaml is the model ID (the file stem in models/), which
            # is `model_ref` — not the server-side model name in `model`.
            if resolved["palaeographer"]["id"]:
                body["palaeographer"] = {
                    "rules": resolved["palaeographer"]["id"],
                    "model": (resolved["palaeographer"]["model_ref"]
                              or resolved["palaeographer"]["model"]),
                }
            if resolved["editor"]["id"]:
                body["editor"] = {
                    "rules": resolved["editor"]["id"],
                    "model": (resolved["editor"]["model_ref"] or resolved["editor"]["model"]),
                }
            text = _SCHEMA_MODELINE + "\n" + yaml.safe_dump(
                body, sort_keys=False, default_flow_style=False, allow_unicode=True)
            target = sel_dir / "pha.yaml"
            target.write_text(text, encoding="utf-8")
            generated = True

        content = target.read_text(encoding="utf-8") if target.is_file() else None
        # A document/collection that inherits its pha.yaml from an upper folder is
        # NEVER given one of its own: that would freeze the inherited values locally
        # and shadow later changes to the parent. `inherited` tells the reader the
        # file shown is in scope from above, not owned by this directory.
        inherited = (sc.source is not None
                     and sc.source.parent.resolve() != sel_dir.resolve())
        if getattr(args, "json", False):
            print(json.dumps({
                "ok": True, "target": label, "path": str(target),
                "document_dir": str(sel_dir), "inherited": inherited,
                "generated": generated, "legacy_files": legacy,
                "document": document,
                "resolved": resolved, "content": content,
            }, ensure_ascii=False, indent=2))
            return
        print(("generated: " if generated else "config: ") + str(target))
        if inherited:
            print(f"  (inherited from an upper folder — this directory has no pha.yaml of its own)")
        sources = resolved.get("key_sources") or {}
        if sources:
            print("  which sidecar set each key (nearest wins, one key at a time):")
            for key in ("palaeographer", "editor", "encoders", "render"):
                if key in sources:
                    print(f"    {key:<14} {_shown_sidecar_path(cfg, sources[key])}")
        if "encoders" not in sources and resolved.get("encoders"):
            dirs = sorted({str(Path(e["source_file"]).parent)
                           for e in resolved["encoders"] if e.get("source_file")})
            if dirs:
                shown = ", ".join(_shown_sidecar_path(cfg, d) for d in dirs)
                print(f"    {'encoders':<14} (discovered) {shown}")
        if legacy and not generated:
            print(f"  (note: legacy selection file(s) present: {', '.join(legacy)})")
        print("")
        print(content or "(no pha.yaml — run `pha config --doc … --write` to generate it)")
    finally:
        if conn is not None:
            conn.close()


def _pending_summary_lines(pending: list[dict], get_doc) -> list[str]:
    """Build the 'corrections not yet imported' section of `pha status`.

    Groups pending corrections (from `pending_review_files`) by document so the
    user sees WHICH documents (and which pages) need review, not just a count.
    `get_doc(document_id)` returns a row-like with filename/dir_path or None.
    """
    if not pending:
        return []
    total_pages = len({(x['document_id'], x['page_no']) for x in pending})
    by_doc: dict[int, dict] = {}
    for x in pending:
        by_doc.setdefault(x['document_id'], set()).add(x['page_no'])
    lines = [
        f"  ✏️  {total_pages} page(s) with corrections in the library files not yet imported",
        f"     (across {len(by_doc)} document(s)):",
    ]
    for d_id in sorted(by_doc):
        doc = get_doc(d_id)
        name = doc["filename"] if doc else f"doc#{d_id}"
        col = doc["dir_path"] if doc and doc["dir_path"] else "(root)"
        pages = ", ".join(str(p) for p in sorted(by_doc[d_id]))
        lines.append(f"       #{d_id:<3d} [{col}] {name}  — pages {pages}")
    # Scope the reindex hint to the document when there is exactly one, so a
    # single correction does not send the historian to an archive-wide pass
    # (`pha reindex --doc N` re-embeds only what changed).
    doc_ids = sorted(by_doc)
    scope = f" --doc {doc_ids[0]}" if len(doc_ids) == 1 else ""
    if any(x.get("variant", "").startswith("transcription-") for x in pending):
        lines.append("     Run:  pha review   (imports your corrections)")
        lines.append("          then  pha edit   — you corrected a TRANSCRIPTION, so the")
        lines.append("                editor re-runs on your corrected text")
        lines.append(f"          then  pha reindex{scope}")
    else:
        lines.append("     Run:  pha review   (imports your corrections)")
        lines.append(f"          then  pha reindex{scope}")
    return lines


_STATUS_ORDER = ("done", "processing", "error", "pending")


def _status_summary(statuses: dict) -> str:
    """Compact `n status` list, e.g. '5 done · 2 processing'."""
    return " · ".join(f"{statuses[st]} {st}" for st in _STATUS_ORDER if statuses.get(st))


def _collection_status_line(statuses: dict, total: int) -> str:
    """Human status summary for one collection's archived documents."""
    if total <= 0:
        return "no documents in archive"
    noun = "document" if total == 1 else "documents"
    present = [st for st in _STATUS_ORDER if statuses.get(st)]
    if len(present) == 1:
        st = present[0]
        if statuses[st] == total:
            return f"{total} {noun} ({st})"
        return f"{total} {noun} ({statuses[st]} {st})"
    return f"{total} {noun} ({_status_summary(statuses)})"


def _term_width(default: int = 100) -> int:
    """Terminal width in columns for output that must never wrap.

    Uses the real terminal width when stdout is a tty (so long lines are
    actually trimmed to fit), otherwise a generous default (piped/redirected
    output needn't wrap)."""
    import shutil
    try:
        w = shutil.get_terminal_size(fallback=(default, 24)).columns
    except Exception:
        w = default
    return max(w, 40)


def _fit(line: str, width: int) -> str:
    """Truncate `line` to `width` columns so it never wraps."""
    if len(line) <= width:
        return line
    return line[: width - 1] + "…"


def _snip(names: list[str], width: int, max_names: int = 3, name_len: int = 32) -> str:
    """Short, width-bounded listing of file names for the 'new' leaves.

    Shows as many names as fit within `width` columns and always keeps the
    trailing '+N more' count so the total is never lost to truncation."""
    names = sorted(names)
    if not names:
        return ""
    shown: list[str] = []
    for name in names:
        if len(shown) >= max_names:
            break
        disp = name if len(name) <= name_len else name[: name_len - 1] + "…"
        cand = ", ".join(shown + [disp])
        more = len(names) - len(shown) - 1
        if len(cand) + (len(f", … +{more}") if more else 0) > width:
            break
        shown.append(disp)
    more = len(names) - len(shown)
    text = ", ".join(shown)
    if more > 0:
        text += f", … +{more}"
    return text


def cmd_status(cfg: Config, args) -> None:
    conn = db.connect(cfg.db_path, readonly=True)
    try:
        width = _term_width()

        # ---- gather everything up front so rendering stays simple --------
        # One grouped scan of `chunks` feeds both the per-document lines and the
        # overview totals (the chunks table carries the embeddings, so every
        # extra pass over it is expensive).
        stats = db.chunk_stats(conn)
        record_counts = db.record_counts_by_document(conn)
        pinned = db.pinned_counts(conn)
        pinned_edits = db.pinned_edit_counts(conn)
        pinned_records = db.pinned_record_counts(conn)
        # Documents received here for a hand-over (the worker side). Their
        # embedding belongs to the owner, so a document with 0 chunks is not a
        # lost index — see the `index deferred` marker below (gap G1).
        incoming: dict[int, object] = {}
        try:
            from .handoff import incoming_leases
            incoming = {int(d["doc_id"]): lease
                        for lease in incoming_leases(cfg)
                        for d in lease.documents if d.get("doc_id") is not None}
        except Exception:  # noqa: BLE001 - status must never fail on this
            incoming = {}
        s = db.summary(conn, chunk_stats=stats)
        rec_stats = s.get("records") or {}
        docs_status = s["documents"] or {}
        total_docs = sum(docs_status.values())

        archived: dict[str, dict[str, int]] = {}
        for r in conn.execute(
            "SELECT COALESCE(NULLIF(dir_path, ''), '(root)') AS col, status, COUNT(*) n "
            "FROM documents GROUP BY col, status"
        ):
            archived.setdefault(r["col"], {})[r["status"]] = r["n"]

        from .ingest import discover, pending_review_files

        known = {r["path"] for r in conn.execute("SELECT path FROM documents").fetchall()}
        try:
            units = discover(cfg.dropbox, cfg.dir_documents, exclude=[cfg.inbox])
        except Exception:
            units = []
        unscanned: dict[str, list[str]] = {}
        for u in (u for u in units if str(u) not in known):
            rel = u.relative_to(cfg.dropbox)
            key = str(rel.parent) if str(rel.parent) != "." else "(root)"
            unscanned.setdefault(key, []).append(rel.name)
        total_new = sum(len(v) for v in unscanned.values())

        # documents parked in the inbox (on hold): never scanned, shown as held.
        holds: dict[str, list[str]] = {}
        try:
            hold_units = discover(cfg.dropbox, cfg.dir_documents, root=cfg.inbox)
        except Exception:
            hold_units = []
        for u in hold_units:
            rel = u.relative_to(cfg.inbox)
            key = str(rel.parent) if str(rel.parent) != "." else "(inbox root)"
            holds.setdefault(key, []).append(rel.name)
        total_hold = sum(len(v) for v in holds.values())

        docs = db.list_documents(conn, limit=10000)
        stat_w = max((len(str(d["status"])) for d in docs), default=0)
        stat_w = max(stat_w, len("processing"))
        docs_by_key: dict[str, list] = {}
        for d in docs:
            docs_by_key.setdefault(d["dir_path"] or "(root)", []).append(d)

        try:
            pending = pending_review_files(cfg, conn)
        except Exception:
            pending = []

        # The notes are the archive's memory; report them so a researcher can
        # see what search will be able to use, and whether any of it is stale.
        try:
            from . import notes as notes_memory
            note_stats = notes_memory.stats(cfg, conn)
        except Exception:  # noqa: BLE001 - status must never fail over this
            note_stats = {"files": 0, "indexed": 0, "embedded": 0, "stale": 0}
        # Bundled skills: outdated ones are refreshed by `pha skills update`
        # (or `pha update`); ones edited here wait for an explicit choice.
        try:
            from . import archive_skills
            skill_stats = archive_skills.skill_update_summary(cfg.archive_dir)
        except Exception:  # noqa: BLE001 - status must never fail over this
            skill_stats = {"updates": 0, "missing": 0, "modified": 0,
                           "unverified": 0, "paths": []}

        # A `done` document with NO library folder on disk: complete in the
        # database, missing the human-readable output the archive exists for.
        # Nothing re-derives that path for a finished document, so `pha status`
        # is the only place the loss can surface (pha-library-slug-timezone, F4).
        try:
            from .ingest import library_missing_documents
            lib_missing = {m["id"]: m for m in library_missing_documents(cfg, conn)}
        except Exception:  # noqa: BLE001 - status must never fail over this
            lib_missing = {}

        # A `done` document whose render cache holds NO page image: the archive
        # has the text but the viewer has no picture for any page, and nothing
        # re-derives the cache once the document is finished (a hand-over ships
        # text only; a cache pruned for disk stays pruned). Same shape as the
        # library check above, and reported the same way.
        try:
            from .render_maintenance import render_missing_documents
            render_missing = {m["id"]: m
                              for m in render_missing_documents(cfg, conn)}
        except Exception:  # noqa: BLE001 - status must never fail over this
            render_missing = {}

        if getattr(args, "json", False):
            # The same numbers the text report below shows, from the same computation —
            # so an agent or a view never has to re-derive "what is not scanned yet"
            # (document units, image-directories, sidecars and the inbox exclusion are
            # the CLI's rules, not a caller's).
            keys = sorted(set(archived) | set(unscanned), key=lambda k: (k == "(root)", k))
            # Documents lent to another machine, STRUCTURED: the text report below
            # prints the same thing as lines, and a view needs the document ids so
            # it can mark them (a leased document is otherwise indistinguishable
            # from one that is merely mid-scan).
            from . import handoff as _ho_json
            try:
                _leases = _ho_json.active_leases(cfg)
            except Exception:  # noqa: BLE001 - status must never fail over this
                _leases = []
            out_on_handover = [
                {"handoff_id": l.handoff_id, "worker": l.worker, "state": l.state,
                 "created_at": l.created_at,
                 "documents": [
                     {"doc_id": d.get("doc_id"), "relpath": d.get("relpath"),
                      "sha256": d.get("sha256")}
                     for d in (l.documents or [])
                 ]}
                for l in _leases
            ]
            print(json.dumps({
                "ok": True,
                "archive": str(cfg.db_path),
                "documents": total_docs,
                "statuses": docs_status,
                "pages": s["pages_done"],
                "chunks": s["chunks"],
                "chunks_embedded": s["chunks_embedded"],
                "chunks_by_model": s.get("chunk_models", []),
                "records": rec_stats,
                "pinned_records": pinned_records,
                "notes": note_stats,
                "skills": skill_stats,
                "new": total_new,
                "on_hold": total_hold,
                "pending_review": len(pending),
                "collections": [
                    {"dir_path": k,
                     "documents": sum(archived.get(k, {}).values()),
                     "new": len(unscanned.get(k, []))}
                    for k in keys
                ],
                "unscanned": [
                    {"dir_path": k, "count": len(v), "documents": sorted(v)}
                    for k, v in sorted(unscanned.items(), key=lambda kv: (kv[0] == "(root)", kv[0]))
                ],
                "in_inbox": [
                    {"dir_path": k, "count": len(v), "documents": sorted(v)}
                    for k, v in sorted(holds.items(), key=lambda kv: (kv[0] == "(inbox root)", kv[0]))
                ],
                "out_on_handover": out_on_handover,
                "library_missing": [
                    {"doc_id": i, "filename": m["filename"], "dir_path": m["dir_path"],
                     "reason": m.get("reason", "folder")}
                    for i, m in sorted(lib_missing.items())
                ],
                "renders_missing": [
                    {"doc_id": i, "filename": m["filename"], "dir_path": m["dir_path"],
                     "pages": m["pages"]}
                    for i, m in sorted(render_missing.items())
                ],
            }, ensure_ascii=False, indent=2))
            return

        # ---- render ------------------------------------------------------
        print(f"archive: {cfg.db_path}")
        print()
        print("overview")
        if total_docs:
            print(f"  documents: {total_docs}   ({_status_summary(docs_status)})")
        else:
            print("  documents: none")
        print(f"  pages:     {s['pages_done']} extracted")
        print(f"  chunks:    {s['chunks']} indexed   ({s['chunks_embedded']} embedded)")
        # Whether the next semantic question is fast (memory-mapped cache) or
        # pays a rebuild. Read from the manifest + the dirty marker, so it costs
        # a stat and one primary-key lookup, not a count over the chunks table.
        try:
            from . import vectorcache

            cache = vectorcache.state(conn, cfg.embed_model)
            parts = []
            for kind in ("pages", "records", "notes"):
                info = cache.get(kind) or {}
                rows = info.get("rows") or 0
                if not rows:
                    parts.append(f"{kind}: none")
                else:
                    parts.append(f"{kind}: {rows:,} ({info.get('state')})")
            print(f"  vectors:   " + "  ·  ".join(parts))
        except Exception:  # noqa: BLE001 - status must not fail on the cache
            pass
        other_models = [
            m for m in (s.get("chunk_models") or [])
            if (m["model"] or "") != (cfg.embed_model or "")
        ]
        if other_models:
            n_other = sum(m["chunks"] for m in other_models)
            names = ", ".join(str(m["model"] or "(unknown)") for m in other_models)
            print(f"             {n_other} embedded with another model ({names}) "
                  f"— semantic search skips them; `pha reindex` re-embeds them")
        rec_total = rec_stats.get("total", 0)
        if rec_total:
            rec_docs = rec_stats.get("documents", 0)
            print(f"  records:   {rec_total} in {rec_docs}/{total_docs} "
                  f"document(s)   ({rec_stats.get('embedded', 0)} embedded)")
        else:
            print("  records:   none yet — add an encoder and run `pha encode`")
        if note_stats.get("files"):
            extra = ""
            if note_stats.get("stale"):
                extra = (f"   ({note_stats['stale']} changed since indexing — "
                         f"`pha notes index`, or just search)")
            chunks = note_stats.get("chunks") or 0
            chunked = f" in {chunks} chunk(s)" if chunks else ""
            print(f"  notes:     {note_stats['indexed']} indexed of "
                  f"{note_stats['files']} in notes/   "
                  f"({note_stats['embedded']} embedded{chunked}){extra}")
            if note_stats["indexed"] and not note_stats["embedded"]:
                print("             vectors are missing or were stored whole by "
                      "an older pha — `pha reindex --source notes`")
        local_skills = skill_stats.get("modified", 0) + skill_stats.get("unverified", 0)
        if local_skills:
            print(f"  skills:    {local_skills} file(s) differ from pha's bundle "
                  f"— `pha skills status`")
        elif skill_stats.get("updates") or skill_stats.get("missing"):
            print(f"  skills:    {skill_stats.get('updates', 0)} update(s) available "
                  f"— `pha skills update`")
        if total_new:
            print(f"  new:       {total_new} file(s) not yet scanned")
        if total_hold:
            print(f"  inbox:     {total_hold} file(s) on hold (not scanned)")
        if render_missing:
            missing_pages = sum(m["pages"] for m in render_missing.values())
            print(f"  renders:   {len(render_missing)} finished document(s) with no "
                  f"page image ({missing_pages:,} p) — `pha render --status --missing`")

        keys = sorted(set(archived) | set(unscanned), key=lambda k: (k == "(root)", k))
        if keys:
            print()
            print("collections")
            for key in keys:
                display = key[len("collections/"):] if key.startswith("collections/") else key
                print(_fit(f"  {display}", width))
                sts = archived.get(key, {})
                n_docs = sum(sts.values())
                if n_docs:
                    print(_fit(f"    {_collection_status_line(sts, n_docs)}", width))
                for d in sorted(docs_by_key.get(key, []), key=lambda d: d["id"]):
                    print(_fit(f"    #{d['id']:>3d}  {d['status']:<{stat_w}}  {d['filename']}", width))
                    meta = [d["kind"], f"{d['page_count'] or 0} pages"]
                    if d["palaeographer"]:
                        meta.append(d["palaeographer"])
                    cs = stats.get(d["id"])
                    kw = False
                    if cs and cs["chunks"]:
                        if cs["embedded"] == cs["chunks"]:
                            meta.append(f"{cs['chunks']} chunks")
                        else:
                            meta.append(f"{cs['chunks']} chunks ({cs['embedded']} embedded)")
                            kw = True
                    elif d["status"] == "done":
                        if incoming.get(d["id"]):
                            # Received for a hand-over: the owner embeds it when
                            # it applies the result, so 0 chunks HERE is the
                            # hand-over rule working, not a lost index (G1).
                            meta.append("index deferred — received for hand-over")
                        else:
                            # `done` with no chunks at all: the document was reported
                            # complete while its index was never written (or was lost).
                            meta.append("0 chunks — NOT INDEXED")
                    rec_n = record_counts.get(d["id"], 0)
                    if rec_n:
                        meta.append(f"{rec_n} record"
                                    + ("s" if rec_n != 1 else ""))
                    if d["status"] == "error" and d["error"]:
                        meta.append(f"error: {d['error'][:40]}")
                    if pinned.get(d["id"]):
                        # Mixed provenance: N pages were re-read with a chosen
                        # model and pinned, so a bulk pass keeps them.
                        meta.append(f"{pinned[d['id']]} pinned")
                    if d["id"] in lib_missing:
                        # `done`, but its library output is not on disk: the text
                        # is in the database and the served output is gone. Two
                        # shapes — no folder at all, or a folder that lost the
                        # `transcription-*` variant every later stage derives from.
                        if lib_missing[d["id"]].get("reason") == "transcription":
                            meta.append("⚠ transcription missing")
                        else:
                            meta.append("⚠ library folder missing")
                    if d["id"] in render_missing:
                        # `done` with text, but no page image for any page: the
                        # viewer would show the transcription and no picture.
                        meta.append("⚠ no page images")
                    meta.append(f"updated {_fmt_ts(d['updated_at'])}")
                    age = time.time() - (d["updated_at"] or 0)
                    if d["status"] == "processing" and age >= _STALL_STATUS_S:
                        meta.append(f"no progress for {_age_str(age)} — stalled?")
                    line = f"      {' · '.join(meta)}"
                    if kw:
                        line += "   [keyword-only — run pha reindex]"
                    print(_fit(line, width))
                    if d["id"] in lib_missing:
                        # Its own line: the command must never be the part a
                        # narrow terminal truncates away.
                        what = ("no transcription files on disk"
                                if lib_missing[d["id"]].get("reason") == "transcription"
                                else "no library folder on disk")
                        print(_fit(f"        ⚠ {what} for "
                                   f"#{d['id']} — run `pha export --doc {d['id']}`",
                                   width))
                    if d["id"] in render_missing:
                        # Same rule: the repair command on its own line.
                        print(_fit(f"        ⚠ no page images for #{d['id']} — "
                                   f"run `pha render --doc {d['id']}`", width))
                if unscanned.get(key):
                    names = unscanned[key]
                    prefix = f"    ~ {len(names)} new  ("
                    listing = _snip(names, width - len(prefix) - 1)
                    print(_fit(prefix + listing + ")", width))

        if holds:
            print()
            print("on hold (inbox)")
            for hkey in sorted(holds, key=lambda k: (k == "(inbox root)", k)):
                display_h = hkey[len("collections/"):] if hkey.startswith("collections/") else hkey
                print(_fit(f"  {display_h}", width))
                names = holds[hkey]
                prefix = f"    {len(names)} file(s)  ("
                listing = _snip(names, width - len(prefix) - 1)
                print(_fit(prefix + listing + ")", width))
            print("  →  run `pha inbox --move` to put them in the dropbox, then `pha scan`")

        # Documents lent to another machine (: the model-server lock cannot span
        # two boxes, so a lease is how this archive knows to keep its hands off.
        try:
            from . import handoff as _ho
            out_lines = _ho.status_lines(cfg)
        except Exception:  # noqa: BLE001 - never let status fail over this
            out_lines = []
        if out_lines:
            print()
            print("out on hand-over")
            for line in out_lines:
                print(f"  {line}")

        if pending:
            print()
            for line in _pending_summary_lines(pending, lambda d_id: db.get_document(conn, d_id)):
                print(line)

        # `done` is written after the editor and indexer (ingest.ingest_file), so
        # a NEW document cannot end up done-without-chunks -- but archives that
        # predate that fix still hold such rows (doc 57, documenta-indica,
        # 2026-09-15: done, 961 pages, 0 chunks, invisible to a status-only check).
        unindexed = [d for d in docs
                     if d["status"] == "done" and (d["page_count"] or 0) > 0
                     and not (stats.get(d["id"]) or {}).get("chunks")]
        if unindexed:
            print()
            print(f"  ⚠  {len(unindexed)} document(s) marked done with no index "
                  "(search cannot see them):")
            for d in sorted(unindexed, key=lambda d: d["id"]):
                print(_fit(f"       #{d['id']:>3d}  [{d['dir_path'] or '(root)'}] "
                           f"{d['filename']}  — {d['page_count']} page(s)", width))
            print("     Run:  pha reindex   (or `pha edit --path <doc>` to repair)")

        # Mixed provenance: pages re-read with a chosen model (`pha scan --page N`).
        # They are pinned, so a bulk pass keeps them — say so, so the reading mix
        # is visible without opening the library files.
        if pinned:
            per_doc = ", ".join(f"#{did} ({n})" for did, n in sorted(pinned.items()))
            print()
            print(f"  📌 {sum(pinned.values())} pinned page(s) across {len(pinned)} "
                  f"document(s) — re-read with a chosen model: {per_doc}")
            print("     Run:  pha scan --unpin --path <doc>   (keep the text; let a "
                  "later scan re-read them)")
        # Mixed provenance of the EDITED reading: pages re-edited with a chosen
        # editor/model (`pha edit --page N --editor X --model Y`), pinned so a
        # bulk pass keeps them.
        if pinned_edits:
            per_doc = ", ".join(f"#{did} ({n})" for did, n in sorted(pinned_edits.items()))
            print()
            print(f"  📌 {sum(pinned_edits.values())} pinned page edit(s) across "
                  f"{len(pinned_edits)} document(s) — edited with a chosen editor/model: "
                  f"{per_doc}")
            print("     Run:  pha edit --unpin --path <doc>   (keep the text; let a "
                  "later edit re-edit them)")
        # Records frozen from one page (`pha encode --page N`): a bulk encode
        # keeps them, which is why the count belongs next to the other pins.
        if pinned_records:
            per_doc = ", ".join(f"#{did} ({n})" for did, n in sorted(pinned_records.items()))
            print()
            print(f"  📌 {sum(pinned_records.values())} pinned record(s) across "
                  f"{len(pinned_records)} document(s) — extracted one page at a time: "
                  f"{per_doc}")
            print("     Run:  pha encode --unpin --doc <N> [--page P]   (keep the "
                  "records; let a later bulk encode rewrite them)")
    finally:
        conn.close()
    _print_space_hint(cfg)


def _inbox_held(cfg: Config) -> list:
    """Document units parked in the inbox (absolute paths), or [] if absent."""
    from .ingest import discover
    try:
        return discover(cfg.dropbox, cfg.dir_documents, root=cfg.inbox)
    except Exception:
        return []


def _move_into(src: Path, dst: Path) -> None:
    """Move `src` to `dst`, MERGING when `dst` already exists as a directory
    (so `inbox/collections/COLX` merges into `dropbox/collections/COLX` rather
    than nesting). An existing file of the same name is replaced by `src`."""
    if src.is_dir():
        if dst.exists() and dst.is_dir():
            for child in src.iterdir():
                _move_into(child, dst / child.name)
            try:
                src.rmdir()  # prune the now-empty source dir
            except OSError:
                pass
            return
        if dst.exists():
            if dst.is_dir():
                shutil.rmtree(dst)
            else:
                dst.unlink()
        shutil.move(str(src), str(dst))
        return
    # src is a file
    if dst.exists():
        if dst.is_dir():
            shutil.rmtree(dst)
        else:
            dst.unlink()
    shutil.move(str(src), str(dst))


def _inbox_units(cfg: Config) -> list[Path]:
    """Document units parked in the inbox (absolute paths): files and
    image-directories, the same units `discover()` would hand a scan."""
    return _inbox_held(cfg)


def _inbox_resolve(cfg: Config, rel: str) -> Path:
    """Resolve an inbox-relative path, refusing anything that escapes the inbox."""
    root = cfg.inbox.resolve()
    cand = (cfg.inbox / rel).resolve()
    if cand != root and root not in cand.parents:
        raise ValueError(f"{rel!r} is outside the inbox")
    if cand.name.startswith("."):
        raise ValueError(f"{rel!r} is a dot-path; refusing to touch it")
    return cand


def _inbox_file_count(path: Path) -> int:
    """Files a move of `path` would relocate (dot-files stay behind)."""
    if path.is_file():
        return 1
    return sum(1 for p in path.rglob("*") if p.is_file() and not p.name.startswith("."))


def _inbox_tree_bytes(path: Path) -> int:
    if path.is_file():
        return path.stat().st_size
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def _inbox_plan(cfg: Config, rel: str | None) -> list[tuple[Path, Path]]:
    """`(src, dst)` pairs for moving one inbox entry — or the whole inbox — into
    the dropbox, preserving the relative layout. Raises ValueError on a bad path."""
    if rel:
        src = _inbox_resolve(cfg, rel)
        if not src.exists():
            raise ValueError(f"nothing in the inbox at {rel!r}")
        return [(src, cfg.dropbox / src.relative_to(cfg.inbox))]
    if not cfg.inbox.is_dir():
        return []
    return [(entry, cfg.dropbox / entry.name)
            for entry in sorted(cfg.inbox.iterdir())
            if not entry.name.startswith(".")]


def _inbox_execute(cfg: Config, plan: list[tuple[Path, Path]]) -> None:
    for src, dst in plan:
        dst.parent.mkdir(parents=True, exist_ok=True)
        _move_into(src, dst)


def _handoff_inbox_targets(cfg: Config, targets: list, force: bool = False) -> list:
    """Resolve `handoff out` targets, relocating any `inbox/<rel>` entry into the
    dropbox first (mirroring its relative layout) so the hand-out then runs
    normally.

    Only entries NAMED on the command line move — `handoff out` never relocates
    the whole inbox. A dropbox collision is REFUSED rather than silently
    overwriting the file already there (`--force-inbox` overrides)."""
    from .handoff import HandoffError

    resolved: list[str] = []
    for t in targets:
        if t == "inbox" or t == "inbox/":
            raise HandoffError(
                "name what to hand over (e.g. `inbox/collections/COLX`) — "
                "`handoff out` never moves the whole inbox")
        if not t.startswith("inbox/"):
            resolved.append(t)
            continue
        rel = t[len("inbox/"):].strip("/")
        if not rel:
            raise HandoffError(f"nothing named in the inbox target {t!r}")
        try:
            plan = _inbox_plan(cfg, rel)
        except ValueError as e:
            raise HandoffError(str(e)) from e
        if not plan:
            raise HandoffError(f"nothing in the inbox at {rel!r}")
        for src, dst in plan:
            if dst.exists() and not force:
                raise HandoffError(
                    f"refusing to move inbox/{src.relative_to(cfg.inbox)}: "
                    f"dropbox/{dst.relative_to(cfg.dropbox)} already exists "
                    f"(pass --force-inbox to replace it)")
        _inbox_execute(cfg, plan)
        for src, dst in plan:
            print(f"  → moved inbox/{src.relative_to(cfg.inbox)}  →  "
                  f"dropbox/{dst.relative_to(cfg.dropbox)}", flush=True)
            resolved.append(dst.relative_to(cfg.dropbox).as_posix())
    return resolved


def _inbox_json(cfg: Config) -> dict:
    """Structured inbox listing: one group per directory holding parked units, the
    documents in it, and the totals a move would carry."""
    held = _inbox_units(cfg)
    groups: dict[str, dict] = {}
    for p in held:
        rel = p.relative_to(cfg.inbox)
        key = "" if str(rel.parent) == "." else rel.parent.as_posix()
        label = "(inbox root)" if key == "" else key[len("collections/"):] if key.startswith("collections/") else key
        g = groups.setdefault(key, {"rel_path": key, "label": label, "documents": 0, "files": 0,
                                    "bytes": 0, "units": []})
        g["documents"] += 1
        g["units"].append({
            "rel_path": rel.as_posix(),
            "name": p.name,
            "kind": p.suffix.lstrip(".").lower() if p.is_file() else "folder",
            "bytes": _inbox_tree_bytes(p),
        })
    for key, g in groups.items():
        d = cfg.inbox if key == "" else cfg.inbox / key
        g["files"] = _inbox_file_count(d) if d.exists() else 0
        g["bytes"] = sum(u["bytes"] for u in g["units"])
        g["units"].sort(key=lambda u: u["name"])
        g["move_target"] = "dropbox/" + key if key else "dropbox/"
    total_files = _inbox_file_count(cfg.inbox) if cfg.inbox.is_dir() else 0
    return {
        "ok": True,
        "inbox": str(cfg.inbox),
        "dropbox": str(cfg.dropbox),
        "exists": cfg.inbox.is_dir(),
        "documents": len(held),
        "files": total_files,
        "bytes": _inbox_tree_bytes(cfg.inbox) if cfg.inbox.is_dir() else 0,
        "collections": [groups[k] for k in sorted(groups, key=lambda k: (k == "", k))],
    }


def cmd_inbox(cfg: Config, args) -> None:
    """Manage documents parked ON HOLD in the inbox.

    Documents sitting in <archive_dir>/inbox are never scanned; `pha status`
    reports them as 'on hold'. `pha inbox` lists them; `pha inbox --dry-run`
    shows the move plan; `pha inbox --move` relocates them into the dropbox
    (preserving the relative layout) so a following `pha scan` ingests them.
    An optional PATH (relative to the inbox) scopes both the plan and the move
    to one document or one folder — what the Harness view uses to move a single
    selected item."""
    rel = getattr(args, "path", None)
    move = bool(getattr(args, "move", False))
    dry = bool(getattr(args, "dry_run", False))
    as_json = bool(getattr(args, "json", False))

    if (move or dry) and rel:
        try:
            plan = _inbox_plan(cfg, rel)
        except ValueError as e:
            print(str(e), file=sys.stderr)
            sys.exit(1)
    else:
        plan = _inbox_plan(cfg, None)

    # --dry-run takes precedence: show the move plan without touching anything.
    if dry:
        if not plan:
            if as_json:
                print(json.dumps({"ok": True, "would_move": [], "files": 0}, indent=2))
            else:
                print("inbox is empty (nothing to move)")
            return
        pairs = [{"from": f"inbox/{src.relative_to(cfg.inbox).as_posix()}",
                  "to": f"dropbox/{dst.relative_to(cfg.dropbox).as_posix()}",
                  "files": _inbox_file_count(src)} for src, dst in plan]
        if as_json:
            print(json.dumps({"ok": True, "path": rel, "files": sum(p["files"] for p in pairs),
                              "would_move": pairs}, indent=2, ensure_ascii=False))
            return
        if rel:
            print(f"would move {sum(p['files'] for p in pairs)} file(s) from the inbox:")
        else:
            print(f"would move {len(_inbox_units(cfg))} file(s) from the inbox into the dropbox:")
        for p in pairs:
            print(f"  {p['from'][len('inbox/'):]}  →  {p['to']}")
        print("  (run `pha inbox --move` to move them, then `pha scan`)")
        return

    if move:
        if not plan:
            if as_json:
                print(json.dumps({"ok": True, "moved": [], "files": 0}, indent=2))
            else:
                print("inbox is empty (nothing to move)")
            return
        units_before = len(_inbox_units(cfg))  # the tally `pha status` reports
        moved = [{"from": f"inbox/{src.relative_to(cfg.inbox).as_posix()}",
                  "to": f"dropbox/{dst.relative_to(cfg.dropbox).as_posix()}",
                  "files": _inbox_file_count(src)} for src, dst in plan]
        _inbox_execute(cfg, plan)
        if as_json:
            print(json.dumps({"ok": True, "path": rel, "files": sum(m["files"] for m in moved),
                              "moved": moved}, indent=2, ensure_ascii=False))
            return
        if rel:
            print(f"moved {sum(m['files'] for m in moved)} file(s): {moved[0]['from']}  →  {moved[0]['to']}")
        else:
            print(f"moved {units_before} file(s) from the inbox into the dropbox")
        print("  →  run `pha scan` to ingest them")
        return

    held = _inbox_units(cfg)
    if as_json:
        print(json.dumps(_inbox_json(cfg), indent=2, ensure_ascii=False))
        return
    if not held:
        print("inbox is empty — park documents for later in " + str(cfg.inbox))
        return

    width = _term_width()
    holds: dict[str, list[str]] = {}
    for p in held:
        r = p.relative_to(cfg.inbox)
        key = str(r.parent) if str(r.parent) != "." else "(inbox root)"
        holds.setdefault(key, []).append(r.name)
    print("inbox (on hold, never scanned): " + str(cfg.inbox))
    for key in sorted(holds, key=lambda k: (k == "(inbox root)", k)):
        d = key[len("collections/"):] if key.startswith("collections/") else key
        print(_fit(f"  {d}", width))
        names = holds[key]
        prefix = f"    {len(names)} file(s)  ("
        listing = _snip(names, width - len(prefix) - 1)
        print(_fit(prefix + listing + ")", width))
    print("  →  `pha inbox --move` to put them in the dropbox, then `pha scan`")

def cmd_filters(cfg: Config, args) -> None:
    """List the archive's stage filters (`filters/<id>/`)."""
    from .filters import HOOK_KINDS, FilterError, discover_filters

    try:
        found = discover_filters(cfg.filters_dir)
    except FilterError as e:
        print(f"! {e}", file=sys.stderr)
        sys.exit(2)
    if not found:
        print(f"no filters in {cfg.filters_dir}")
        print("  add one by copying filters/_sample/ to filters/<my-filter>/")
        return
    if args.json:
        print(json.dumps({
            "filters_dir": str(cfg.filters_dir),
            "filters": [
                {"name": f.name, "accepts": f.accepts, "returns": f.returns,
                 "timeout_s": f.timeout_s, "params": f.params, "inputs": f.inputs,
                 "description": f.description, "path": str(f.path)}
                for f in sorted(found.values(), key=lambda x: x.name)
            ],
        }, indent=2, ensure_ascii=False))
        return
    print(f"filters ({cfg.filters_dir})")
    for f in sorted(found.values(), key=lambda x: x.name):
        hooks = [h for h, k in HOOK_KINDS.items()
                 if f.accepts in ("any", k) and f.returns in ("none", k)]
        print(f"  {f.name}")
        if f.description:
            print(f"    {f.description}")
        print(f"    accepts {f.accepts} · returns {f.returns} · hooks: {', '.join(hooks)}")
        if f.params:
            print(f"    params: {', '.join(sorted(f.params))}")
        if f.inputs:
            print(f"    inputs: {', '.join(f.inputs)}")
    print()
    print("adopt one in a document/collection pha.yaml:")
    print("  editor: {rules: modernise, model: deepseek-v4-flash, pre: [<filter>]}")


def cmd_filter(cfg: Config, args) -> None:
    """Run ONE filter over text (or a file), for authoring and testing.

    Writes the result to stdout; `--json` prints the result envelope (so a
    filter that returns records, or nothing at all, is visible too).
    """
    from .filters import (HOOK_KINDS, FilterError, FilterSpec, apply_filters,
                          build_context, load_filter)

    if args.input:
        try:
            text = Path(args.input).read_text(encoding="utf-8")
        except OSError as e:
            print(f"! cannot read {args.input}: {e}", file=sys.stderr)
            sys.exit(2)
    else:
        text = sys.stdin.read()
    hook = args.hook
    if hook not in HOOK_KINDS:
        print(f"! unknown --hook {hook!r} (expected one of {', '.join(HOOK_KINDS)})",
              file=sys.stderr)
        sys.exit(2)
    params: dict = {}
    for kv in (args.params or []):
        if "=" not in kv:
            print(f"! --params expects key=value, got {kv!r}", file=sys.stderr)
            sys.exit(2)
        k, v = kv.split("=", 1)
        params[k.strip()] = v.strip()
    ctx_extra: dict = {}
    for kv in (args.ctx or []):
        if "=" in kv:
            k, v = kv.split("=", 1)
            ctx_extra[k.strip()] = v.strip()
    try:
        f = load_filter(cfg.filters_dir, args.name)
    except FilterError as e:
        print(f"! {e}", file=sys.stderr)
        sys.exit(2)
    doc = None
    if args.doc is not None:
        conn = db.connect(cfg.db_path)
        try:
            row = db.get_document(conn, int(args.doc))
            doc = dict(row) if row else None
        finally:
            conn.close()
    kind = HOOK_KINDS[hook]
    value = text
    if kind == "records" and text.strip().startswith(("[", "{")):
        try:
            value = json.loads(text)
        except json.JSONDecodeError as e:
            print(f"! --input is not valid JSON for a records hook: {e}", file=sys.stderr)
            sys.exit(2)
    ctx = build_context(cfg=cfg, document=doc, stage=hook.split(".")[0], hook=hook,
                        kind=kind, params=params, inputs={})
    ctx.update(ctx_extra)
    try:
        out, ran = apply_filters(value, [FilterSpec(name=f.name, params=params)],
                                 hook=hook, ctx=ctx, filters_dir=cfg.filters_dir,
                                 verbose=False)
    except FilterError as e:
        print(f"! {e}", file=sys.stderr)
        sys.exit(1)
    if args.json:
        print(json.dumps({"kind": kind, "value": out, "ran": ran},
                         indent=2, ensure_ascii=False))
    elif isinstance(out, str):
        sys.stdout.write(out if out.endswith("\n") else out + "\n")
    else:
        print(json.dumps(out, indent=2, ensure_ascii=False))


def cmd_reindex(cfg: Config, args) -> None:
    docs = None
    if args.doc is not None:
        docs = list(args.doc) if isinstance(args.doc, list) else [args.doc]
    pages = None
    if args.page is not None:
        pages = list(args.page) if isinstance(args.page, list) else [args.page]
    if pages and not docs:
        print("--page requires --doc (refusing to reindex page N of every document)",
              file=sys.stderr)
        sys.exit(2)
    if pages and len(docs) != 1:
        print("--page requires exactly one --doc (got "
              f"{len(docs)} document ids)", file=sys.stderr)
        sys.exit(2)
    if docs and args.path:
        print("--doc and --path are mutually exclusive", file=sys.stderr)
        sys.exit(2)
    client = _client(cfg, cfg.embed_base_url, cfg.embed_timeout_s)
    try:
        res = reindex_all(cfg, client, path=args.path, doc=docs,
                          page=pages, force=args.force,
                          wait_s=_lock_wait_s(args),
                          source=getattr(args, "source", "all"))
    finally:
        client.close()
    failed = res.get("failed") or []
    if res.get("reason"):
        print(f"! {res['reason']}", file=sys.stderr)
        sys.exit(2)
    scope = ""
    if docs:
        labels = ", ".join(f"#{d}" for d in docs)
        scope = f" (doc {labels}" + (f", page {pages[0]})" if pages else ")")
    elif args.path:
        scope = f" ({args.path})"
    if args.force:
        mode = "forced: every chunk re-embedded"
    elif pages:
        mode = "page-scoped: only that page's chunks"
    else:
        mode = "incremental: unchanged chunks reused"
    rec_n = res.get("records") or 0
    rec_note = f", {rec_n} record(s)" if rec_n else ""
    note_n = res.get("notes") or 0
    note_note = f", {note_n} note(s)" if note_n else ""
    print(f"reindexed {res['reindexed']} document(s){scope} "
          f"[{mode}{rec_note}{note_note}]")
    if res.get("notes_error"):
        print(f"! note embeddings unavailable ({res['notes_error']}); "
              f"the notes are indexed text-only", file=sys.stderr)
    not_done = res.get("skipped_not_done") or []
    if not_done:
        # A skip is a REASON, not a silent success: `reindexed 0 document(s)`
        # on its own is what made a fetched-but-unsearchable hand-over look fine.
        print(f"! {len(not_done)} document(s) NOT reindexed — still `processing`, "
              f"so their transcription is not final:", file=sys.stderr)
        for s in not_done:
            pages_done = (f"{s['pages_done']}/{s['page_count']} pages done"
                          if s["page_count"] else s["status"])
            print(f"  - #{s['id']} {s['filename']}: {pages_done} — "
                  f"`pha reindex --doc {s['id']}` indexes it now anyway; "
                  f"`pha scan --path …` finishes it", file=sys.stderr)
    if failed:
        # The documents are untouched (chunks and vectors intact) — this is the
        # safe failure, not a degraded index.
        print(f"! {len(failed)} document(s) NOT reindexed — left unchanged; "
              f"re-run when the embed model is available:", file=sys.stderr)
        for f in failed:
            print(f"  # {f['id']} {f['filename']}: {f['error']}", file=sys.stderr)
        sys.exit(3)


def cmd_review(cfg: Config, args) -> None:
    """Import human corrections from the library markdown files into the DB.

    The historian edits library/.../transcription-<pal>/<stem>.md or
    edited-<editor>/<stem>.md; `pha review` reads those files back and updates
    pages.raw_text / page_edits.text, stamping them reviewed.

    Only files actually changed since pha last wrote them are imported — the
    same set `pha status` reports. Use `--all` for the deliberate blanket
    import, and `--unset` to lift the reviewed protection again.

    Correcting a transcription-* page fixes the palaeographer's reading: that
    page is never re-read by `pha scan`, and you should then run `pha edit` so
    the editor re-processes just that page from your corrected text. Correcting
    an edited-* page fixes the final output, which neither `pha scan` nor
    `pha edit` will overwrite. Run `pha reindex` afterwards so search uses the
    corrected text.
    """
    from .ingest import review_import, unreview_import
    if args.page is not None and args.doc is None:
        print("--page requires --doc (refusing to touch every page in the archive)",
              file=sys.stderr)
        sys.exit(2)
    conn = db.connect(cfg.db_path)
    try:
        if getattr(args, "unset", False):
            if getattr(args, "all", False):
                print("note: --all is ignored with --unset (nothing is imported)",
                      file=sys.stderr)
            res = unreview_import(cfg, conn, doc_id=args.doc, page_no=args.page,
                                  verbose=True)
            print(f"unreviewed: {res['pages']} transcription page(s), "
                  f"{res['edits']} edit(s) — they can be re-scanned/re-edited now")
            return
        res = review_import(cfg, conn, doc_id=args.doc, verbose=True,
                            include_all=getattr(args, "all", False),
                            force=bool(getattr(args, "force", False)))
    finally:
        conn.close()
    if res.get("refused"):
        print(f"review refused: {res['refused']}", file=sys.stderr)
        sys.exit(2)
    scope = " (--all: every library file)" if getattr(args, "all", False) else ""
    extra = f", {res['missing']} file(s) naming no page" if res.get("missing") else ""
    print(f"reviewed: {res['pages']} transcription page(s), {res['edits']} edit(s) "
          f"from {res['scanned']} candidate file(s){scope} "
          f"(skipped {res['skipped']} unparsed{extra})")


def _handoff_send_hint(cmd: str) -> str:
    """The 'or let pha carry it' line, naming the command for THIS trip."""
    return (f"or let pha carry it for you (no ssh, no keys, no open port): "
            f"`pha handoff {cmd} … --send <peer>` over Tailscale — "
            f"`pha handoff peers` lists the devices that can receive")


def cmd_handoff(cfg: Config, args) -> None:
    """`pha handoff ...` — lend a document to a second machine and take the
    results back. See the hand-off section in README.md."""
    from . import handoff as _ho

    sub = getattr(args, "handoff_cmd", None)

    def _fail(e):
        print(f"! {e}", file=sys.stderr)
        sys.exit(2)

    if sub == "status":
        lines = _ho.status_lines(cfg)
        if getattr(args, "json", False):
            print(json.dumps({
                "handoffs": [
                    {"handoff_id": l.handoff_id, "worker": l.worker, "state": l.state,
                     "created_at": l.created_at, "documents": l.documents}
                    for l in _ho.active_leases(cfg)
                ]
            }, indent=2, ensure_ascii=False))
            return
        if not lines:
            print("no documents are out on hand-over")
            return
        print("out on hand-over")
        for line in lines:
            print(f"  {line}")
        return

    if sub == "cancel":
        try:
            lease = _ho.release(cfg, args.handoff_id, _ho.STATE_CANCELLED)
        except _ho.HandoffError as e:
            _fail(e)
        print(f"released {lease.handoff_id} ({len(lease.documents)} document(s)); "
              f"they are usable on this machine again")

    elif sub == "out":
        out = Path(args.out) if args.out else Path.cwd() / f"{Path(args.targets[0]).name}.pha-handoff"
        try:
            # `inbox/<rel>` targets are relocated into the dropbox first, then
            # the hand-out proceeds exactly as for a dropbox document.
            targets = _handoff_inbox_targets(cfg, args.targets,
                                             force=getattr(args, "force_inbox", False))
            res = _ho.export_handoff(cfg, targets, out, worker=args.worker,
                                     force=args.force, verbose=True)
        except (_ho.HandoffError, FileExistsError) as e:
            _fail(e)
        print(f"handed out {len(res['documents'])} document(s) as {res['handoff_id']}")
        if res["stubs_dropped"]:
            print(f"  {res['stubs_dropped']} not-yet-extracted page(s) left behind "
                  f"(the worker resumes them)")
        print(f"  payload: {res['out']}")
        if getattr(args, "send", None):
            from . import handoff_transport as _ho_t
            try:
                sent = _ho_t.send_dir(Path(res["out"]), args.send, verbose=True)
            except _ho.HandoffError as e:
                _fail(e)
            print(f"  sent to {sent['to']} ({sent['to_ip']}) — on that machine run: "
                  f"`pha handoff recv`")
        else:
            print(f"  carry that directory to the other machine however is easiest — "
                  f"a shared folder, a USB stick, a zip (no ssh, no remote login) — "
                  f"and run there: `pha handoff in {res['out']}`")
            print(f"  {_handoff_send_hint('out')}")
        print(f"  these are now leased: the pipeline skips them until `pha handoff fetch`")

    elif sub in ("in", "back", "fetch"):
        target = Path(args.directory)
        dry = getattr(args, "dry_run", False)
        try:
            if sub == "in":
                res = _ho.import_handoff(cfg, target, verbose=True, dry_run=dry,
                                         keep_defs=getattr(args, "keep_defs", False))
                if dry:
                    print(json.dumps(res, indent=2, ensure_ascii=False))
                    return
                print(f"imported hand-off {res['handoff_id']}")
                for d in res["documents"]:
                    print(f"  #{d['id']} {d['relpath']}: {d['pages_done']}/"
                          f"{d['page_count']} pages done ({d['status']})")
                defs = res.get("installed_defs") or {}
                for kind, names in (defs.get("replaced") or {}).items():
                    if names:
                        print(f"  ~ adopted the hand-out's {kind}: {' '.join(names)}")
                conflicts = {k: v for k, v in (defs.get("conflicts") or {}).items() if v}
                if conflicts:
                    flat = ", ".join(f"{k}/{'/'.join(v)}" for k, v in conflicts.items())
                    print(f"  ! kept this archive's definitions where they differ "
                          f"from the hand-out: {flat}", file=sys.stderr)
                    print("    the worker will process with ITS versions, so the "
                          "returned pages may be reported stale at `pha handoff fetch`",
                          file=sys.stderr)
                print(f"  next: pha handoff work {target}   # scan → edit → encode "
                      f"what is pending (or `pha scan --path <the document>` once)")
            elif sub == "back":
                out = Path(args.out) if args.out else target.parent / f"{target.name}-back"
                res = _ho.build_result(cfg, target, out, verbose=True, dry_run=dry)
                if dry:
                    print(json.dumps(res, indent=2, ensure_ascii=False))
                    return
                print(f"  result directory: {res['out']}")
                if getattr(args, "send", None):
                    from . import handoff_transport as _ho_t
                    try:
                        sent = _ho_t.send_dir(Path(res["out"]), args.send,
                                              verbose=True)
                    except _ho.HandoffError as e:
                        _fail(e)
                    print(f"  sent to {sent['to']} ({sent['to_ip']}) — on the owner's "
                          f"machine run: `pha handoff recv`")
                else:
                    print(f"  carry that directory back to the owner's machine however "
                          f"is easiest — a shared folder, a USB stick, a zip (no ssh, "
                          f"no remote login) — and run there: "
                          f"`pha handoff fetch {res['out']}`")
                    print(f"  {_handoff_send_hint('back')}")
            else:
                res = _ho.apply_result(cfg, target, verbose=True, dry_run=dry,
                                       index=getattr(args, "index", False),
                                       wait_s=_lock_wait_s(args))
                if dry:
                    print(json.dumps(res, indent=2, ensure_ascii=False))
                    return
                c = res["counts"]
                print(
                    f"applied {len(res['documents'])} document(s): "
                    f"{c['took-worker']} page(s)/edit(s) from the worker, "
                    f"{c['blank']} blank page(s), "
                    f"{c['kept-local']} kept (your reading), "
                    f"{c['conflict']} conflict(s), {c['unread']} never read"
                )
                # Say WHICH reading was applied and where the replaced one went
                # (issue #5): a silent swap under the old reader's name is what
                # made a correct hand-over look like a re-scan waiting to happen.
                for a in res["documents"]:
                    if not a.get("provenance_changed"):
                        continue
                    pair = a.get("palaeographer") or "?"
                    model = a.get("palaeographer_model")
                    kept = (f"; previous reading kept at {a['previous_reading']}"
                            if a.get("previous_reading") else "")
                    print(f"  {a['relpath']}: reading recorded as {pair}"
                          + (f" @ {model}" if model else "") + kept)
                if c["blank"]:
                    print(f"  {c['blank']} page(s) came back with no text because the "
                          f"worker READ them and found nothing — recorded as done, the "
                          f"same as a local blank page, so the page count still closes",
                          file=sys.stderr)
                unfinished = [d for d in res["documents"] if d.get("open_pages")]
                if unfinished:
                    # NOT the same thing as the blank pages above: the worker never
                    # read these, so the document is not finished — and it is not
                    # finished HERE either (the pages stay pending). The reindex
                    # command does cover them, so say what is actually wrong.
                    print(f"  ! {len(unfinished)} document(s) are still NOT finished — "
                          f"the worker left pages it never read:", file=sys.stderr)
                    for d in unfinished:
                        print(f"      #{d['id']} {d['relpath']}: {d['pages_done']}/"
                              f"{d['page_count']} pages done, {d['open_pages']} never read "
                              f"— finish with: pha scan --path {d['relpath']}",
                              file=sys.stderr)
                if res["conflicts"]:
                    print("  conflicts (both sides corrected differently; local kept):",
                          file=sys.stderr)
                    for c2 in res["conflicts"]:
                        where = c2.get("relpath") or "?"
                        page = c2.get("page")
                        print(f"    {where}" + (f" p.{page}" if page else ""),
                              file=sys.stderr)
                if res["stale"]:
                    print(f"  ! {len(res['stale'])} document(s) were processed under a "
                          f"different config; their pages are stale under the current "
                          f"one: {', '.join(res['stale'])}", file=sys.stderr)
                if res["refused"]:
                    print(f"  ! refused: {', '.join(res['refused'])}", file=sys.stderr)
        except _ho.HandoffError as e:
            _fail(e)

    elif sub == "peers":
        from . import handoff_transport as _ho_t
        try:
            known = _ho_t.peers()
        except _ho.HandoffError as e:
            _fail(e)
        if getattr(args, "json", False):
            print(json.dumps(
                [{"hostname": p.hostname, "ip": p.ip, "online": p.online,
                  "status": p.status} for p in known],
                indent=2, ensure_ascii=False))
            return
        if not known:
            print("no tailnet devices can receive a hand-over — is Tailscale "
                  "running and logged in on both machines?")
            return
        print("tailnet devices that can receive a hand-over")
        for p in known:
            state = "online" if p.online else p.status
            print(f"  {p.hostname:<30} {p.ip:<16} {state}")

    elif sub == "recv":
        from . import handoff_transport as _ho_t

        def _stage(archive: Path) -> None:
            info = _ho_t.describe(cfg, archive, verbose=True)
            where = " (came from ~/Downloads)" if info["from_downloads"] else ""
            print(f"  hand-out {info['handoff_id'] or '?'} — {info['kind']}, "
                  f"{info['documents']} document(s){where}")
            print(f"    next: {info['command']}")

        def _sweep() -> int:
            found = _ho_t.candidates(
                cfg, include_downloads=not getattr(args, "no_downloads", False))
            for a in found:
                _stage(a)
            return len(found)

        try:
            src = getattr(args, "from_", None)
            if src:
                p = Path(src)
                if p.is_dir():
                    kind = _ho_t.read_kind(p)
                    cmd = (f"pha handoff in {p}" if kind == _ho_t.KIND_PAYLOAD
                           else f"pha handoff fetch {p}")
                    print(f"  hand-out {_ho_t.read_id(p) or '?'} ({kind}) "
                          f"— already unpacked")
                    print(f"    next: {cmd}")
                    return
                _stage(p)
                return
            if getattr(args, "loop", False):
                print("drop box: receiving every hand-over as it arrives "
                      "(Ctrl-C to stop)")
                while True:
                    _ho_t.receive(cfg, wait=True, verbose=True)
                    _sweep()
                return
            _ho_t.receive(cfg, wait=getattr(args, "wait", False), verbose=True)
            if not _sweep():
                print("nothing new to receive")
        except KeyboardInterrupt:
            print("\nstopped")
        except _ho.HandoffError as e:
            _fail(e)

    elif sub == "worker":
        from . import handoff_worker as _hw

        send_to = (getattr(args, "send_to", None) or "").strip()

        if getattr(args, "status", False):
            st = _hw.worker_status(cfg)
            if getattr(args, "json", False):
                print(json.dumps(st, indent=2, ensure_ascii=False))
                return
            state = ("running" if st["running"]
                     else "installed but not running" if st["installed"]
                     else "not installed")
            print(f"hand-over worker: {state}")
            print(f"  plist: {st['plist']}")
            print(f"  log:   {st['log']}")
            if st["detail"]:
                print(f"  note:  {st['detail']}")
            return

        if getattr(args, "uninstall", False):
            try:
                res = _hw.uninstall_worker()
            except _ho.HandoffError as e:
                _fail(e)
            print("worker uninstalled" if res["uninstalled"]
                  else "no worker was installed")
            print(f"  {res['plist']}")
            return

        if getattr(args, "install", False):
            try:
                res = _hw.install_worker(cfg, send_to,
                                         dry_run=getattr(args, "dry_run", False))
            except _ho.HandoffError as e:
                _fail(e)
            if res.get("dry_run"):
                print("would install a user LaunchAgent (no admin password needed):")
                print(f"  {res['plist']}")
                print(f"  running: {' '.join(res['would_run'])}")
                print(f"  log: {res['log']}")
                print("  re-run without --dry-run to install it")
                return
            print("hand-over worker installed and started")
            print(f"  {res['plist']}")
            print(f"  log: {res['log']}")
            print(f"  it will now receive, work and return hand-overs by itself")
            print(f"  check: pha handoff worker --status")
            return

        if not send_to:
            _fail(_ho.HandoffError(
                "the worker needs --send-to <peer> — the machine that owns the "
                "documents (see `pha handoff peers`)"))

        try:
            reports = _hw.worker_loop(cfg, send_to,
                                      once=getattr(args, "once", False),
                                      poll_s=getattr(args, "poll_s", 60.0),
                                      max_retries=getattr(args, "max_retries", 0))
        except KeyboardInterrupt:
            print("\nworker stopped")
            return
        except _ho.HandoffError as e:
            _fail(e)
        done = [r for r in reports if r.get("ok")]
        print(f"processed {len(reports)} hand-over(s); {len(done)} returned")
        for r in reports:
            if not r.get("ok"):
                print(f"  ! {r.get('handoff_id') or r.get('archive')}: "
                      f"{r.get('reason') or r.get('step', '')}", file=sys.stderr)

    elif sub == "work":
        target = Path(args.directory)
        pages = _parse_pages(getattr(args, "pages", None))
        resume = bool(getattr(args, "resume", False))
        try:
            plan = _ho.plan_work(cfg, target, pages=pages, resume=resume)
        except _ho.HandoffError as e:
            _fail(e)
        if not plan:
            print("nothing to work", file=sys.stderr)
            sys.exit(2)

        def _cmd(relpath: str, stage: str, page_list) -> list[str]:
            argv = [sys.executable, "-m", "personal_historical_archive", stage,
                    "--path", relpath]
            for n in page_list or []:
                argv += ["--page", str(n)]
            return argv

        # `--resume` plans from the DB (no progress file), so a re-run after an
        # interruption names only the pages that still need each pass and skips
        # a document that is already complete. A named page WITHOUT --resume is
        # a deliberate re-do: both passes get the whole list.
        runs: list[list[str]] = []
        for entry in plan:
            rel = entry["relpath"]
            if entry.get("reason"):
                print(f"  ! {rel}: {entry['reason']}", file=sys.stderr)
                continue
            kept = entry.get("kept_reviewed") or []
            kept_edits = entry.get("kept_edits") or []
            if resume and not entry["scan_pages"] and not entry["edit_pages"]:
                print(f"  = {rel}: nothing to do (resume; "
                      f"{len(kept) + len(kept_edits)} human-corrected page(s) kept)")
                continue
            if pages:
                missing = sorted(set(entry["scan_pages"]) | set(entry["edit_pages"]))
                human = len(kept) + len(kept_edits)
                print(f"  {rel}: {'resuming' if resume else 'working'} "
                      f"{len(missing)} of {len(pages)} named page(s)"
                      + (f", keeping {human} human-corrected" if human else ""))
            if entry["scan_pages"] or not pages:
                runs.append(_cmd(rel, "scan", entry["scan_pages"] if pages else None))
            if entry["edit_pages"] or (not pages and entry["edit_pages"] is not None):
                runs.append(_cmd(rel, "edit", entry["edit_pages"] if pages else None))
            runs.append(_cmd(rel, "encode", None))

        if getattr(args, "dry_run", False):
            print("would run, in order:")
            for argv in runs:
                print(f"  pha {' '.join(argv[3:])}")
            return
        if not runs:
            print("nothing to run")
            return
        print("running the explicit stage commands (each reports its own outcome):")
        for argv in runs:
            print(f"=== pha {' '.join(argv[3:])}")
            rc = subprocess.call(argv)
            if rc != 0:
                print(f"! pha {argv[3]} failed (exit {rc})", file=sys.stderr)


def cmd_bundle(cfg: Config, args) -> None:
    """Export collections/documents into a portable bundle (for another
    archive). Carries the finished scan+edit output — no re-extraction on
    the receiving side. With --move, deletes the bundled documents from THIS
    archive after the bundle is written (a true move)."""
    from .bundle import export_bundle
    if args.out:
        out = Path(args.out)
    else:
        import datetime
        date = datetime.date.today().isoformat()
        out = Path.cwd() / f"{Path(args.targets[0]).name}_{date}.pha-bundle"
    try:
        res = export_bundle(cfg, args.targets, out, force=args.force, move=args.move, verbose=True)
    except FileExistsError as e:
        print(f"error: {e}", file=sys.stderr)
        return
    print(f"bundled {res['documents']} document(s) into {res['out']}")
    if res["skipped"]:
        print(f"  skipped (no archive record yet): {', '.join(res['skipped'])}")
    for kind, names in res["defs"].items():
        if names:
            print(f"  defs: {kind}: {' '.join(names)}")
    if res.get("moved"):
        m = res["moved"]
        print(f"moved {m['documents']} document(s) OUT of {cfg.archive_dir} "
              f"({m['dropbox_paths']} dropbox path(s) removed)")
        print(f"  the bundle at {res['out']} is your backup — verify the target "
              f"archive before deleting it")


def cmd_unbundle(cfg: Config, args) -> None:
    """Import a pha bundle into this archive: new DB rows (new ids), pages/
    edits/records and reviewed stamps carried over, then indexed for search.
    Does not re-run the palaeographer or editor."""
    from .bundle import import_bundle
    res = import_bundle(cfg, args.bundle, force=args.force, verbose=True)
    if res["action"] == "skipped":
        print(f"unbundle: {res['reason']}")
        return
    print(f"imported {len(res['imported'])} document(s) into {cfg.archive_dir}")
    if res["imported"]:
        for d in res["imported"]:
            extra = ""
            if d["editors"]:
                extra += f", editors: {' '.join(d['editors'])}"
            if d["encoders"]:
                extra += f", encoders: {' '.join(d['encoders'])}"
            print(f"  + #{d['id']:3d} {d['relpath']}  ({d['status']}, {d['pages']} pages, {d['chunks']} chunks){extra}")
    if res["skipped_documents"]:
        print(f"  skipped (already in this archive): {', '.join(res['skipped_documents'])}")
    if res["files_skipped"]:
        print(f"  {len(res['files_skipped'])} dropbox file(s) already present, not overwritten "
              f"(--force to overwrite)")
    defs = res["defs_installed"]
    for kind, names in defs.get("installed", {}).items():
        if names:
            print(f"  installed defs: {kind}: {' '.join(names)}")
    for kind, names in defs.get("conflicts", {}).items():
        if names:
            print(f"  ! def {kind} differ from the bundle; kept this archive's: "
                  f"{' '.join(names)}")
    print("  search index updated; run `pha reindex` only if embeddings failed above")


def cmd_export(cfg: Config, args) -> None:
    """Regenerate the library files from the DB (no re-extraction / re-editing).

    Writes per-page transcription/editor files AND `records-<encoder>.json` for
    every encoder that has rows for the document (the DB is authoritative).

    Scope it with `--doc N` (one document id) or `--path <dropbox-relative
    path>` (a collection, a single document, or a directory-of-images); with
    neither, every document is exported, as before.

    This is the repair command for a library folder that went missing, or that
    was written under a folder name this machine no longer computes: the text
    comes from the database, the folder name from `ingest._doc_slug()`, so the
    result is what a scan/edit/encode pass would have written — no model is
    called and nothing in the DB changes apart from the `exported_at` write
    stamps. It reads and writes only `library/`, so it takes no model-server
    lock; do not run it over a document a scan/edit/encode is writing at the
    same moment. Existing `records-*.json` files are overwritten in place but
    never deleted: an encoder removed from a collection can still leave a file
    that a later `pha encode` would rewrite.

    A page file holding a human correction that `pha review` has not imported
    yet is left exactly as it is (and counted in the report): the database has
    the older text, so rewriting it would silently discard the correction. Run
    `pha review --doc N` first to import it, then export again.
    """
    from .ingest import _documents_under, pending_review_files, write_edited_pages

    if args.doc is not None and args.path:
        print("--doc and --path are mutually exclusive", file=sys.stderr)
        sys.exit(2)
    conn = db.connect(cfg.db_path)
    try:
        scoped = args.doc is not None or bool(args.path)
        if args.doc is not None:
            one = db.get_document(conn, args.doc)
            if one is None:
                print(f"no document #{args.doc}", file=sys.stderr)
                sys.exit(2)
            docs = [one]
        elif args.path:
            docs = _documents_under(cfg, conn, args.path)
            if docs is None:
                sys.exit(2)
            if not docs:
                print(f"no ingested document under {args.path}", file=sys.stderr)
                sys.exit(2)
        else:
            docs = db.list_documents(conn, limit=10000)
        n = 0
        n_records = 0
        n_kept = 0
        for d in docs:
            # A page a human edited but that is not imported yet holds the ONLY
            # copy of that correction: the database still has the older text,
            # so rewriting the file would discard it. Export is the repair
            # command, and following it must never cost the correction — keep
            # those files (and their mtime, which is what keeps them pending).
            keep = {Path(p["path"]) for p in pending_review_files(cfg, conn, d["id"])}
            n_kept += len(keep)
            out = write_document_pages(cfg, conn, d["id"], keep=keep)
            if out and d["editor"]:
                write_edited_pages(cfg, conn, d["id"], d["editor"],
                                   model=d["editor_model"] or None, keep=keep)
            # Encoder output is derived from the `records` rows, so restoring a
            # lost document folder restores its records files too. One file per
            # (document, encoder); no page export is required for this.
            rec_files = []
            for encoder_id in db.record_encoders_for_document(conn, d["id"]):
                rf = write_records_file(cfg, conn, d["id"], encoder_id)
                if rf is not None:
                    rec_files.append(rf)
            n_records += len(rec_files)
            if not out and not rec_files:
                continue
            n += 1
            # A scoped run names each document (and where it landed) — that is
            # how an operator confirms the folder whose loss they are repairing.
            if scoped:
                label = out if out else rec_files[0].parent
                extra = (f"  (+{len(rec_files)} records file(s))"
                         if rec_files else "")
                if keep:
                    extra += f"  (kept {len(keep)} un-imported correction(s))"
                print(f"  #{d['id']:3d} {d['filename']}  ->  {label}{extra}")
        suffix = f", {n_records} records file(s)" if n_records else ""
        if n_kept:
            print(f"kept {n_kept} un-imported library correction(s) — "
                  "run `pha review` to import them, then export again")
        if scoped:
            prefix = f"doc #{args.doc}" if args.doc is not None else args.path
            print(f"exported {n} document(s) ({prefix}) to {cfg.library}{suffix}")
        else:
            print(f"exported {n} document(s) to {cfg.library}{suffix}")
    finally:
        conn.close()


def cmd_prompts(cfg: Config, args) -> None:
    if args.file:
        p = cfg.dropbox / args.file if not (cfg.root / args.file).exists() else cfg.root / args.file
        if not p.exists():
            print(f"not found: {args.file}")
            return
        text, source = resolve_prompt(p.stem, p.parent, cfg.dropbox, cfg.prompts)
        print(f"prompt source: {source}")
        print("---")
        print(text)
        return
    print(f"default: {cfg.prompts / 'default_prompt.md'}")
    for f in sorted(cfg.prompts.glob("*.prompt.md")):
        print(f"  {f}")
    for f in sorted(cfg.dropbox.rglob("*.prompt.md")):
        print(f"dropbox: {f}")


def _rm_mode(args) -> str:
    if getattr(args, "purge", False):
        return "purge"
    if getattr(args, "keep_files", False):
        return "keep-files"
    return "bin"


def cmd_rm(cfg: Config, args) -> None:
    """Remove document(s) named by id or filename substring.

    Default: move the dropbox payload AND the library folder to `bin/<stamp>/`
    and clear the index (reversible with `pha bin restore`). `--purge` deletes
    them for good; `--keep-files` clears only the index.

    A non-numeric target that matches MORE than one document is refused unless
    `--all` is given: `pha rm DOCUMENTA-INDICA` would otherwise bin 17 volumes
    in one keystroke.
    """
    mode = _rm_mode(args)
    dry = bool(getattr(args, "dry_run", False))
    as_json = bool(getattr(args, "json", False))
    force = bool(getattr(args, "force", False))

    conn = db.connect(cfg.db_path)
    try:
        docs = manage.documents_matching(conn, args.target)
        if not docs:
            msg = f"no document matches {repr(args.target)}"
            if as_json:
                print(json.dumps({"ok": False, "error": msg}))
            else:
                print(msg, file=sys.stderr)
            sys.exit(2)
        if len(docs) > 1 and not getattr(args, "all", False):
            listing = "\n".join(f"  #{d['id']:<4d} {d['filename']}" for d in docs)
            print(
                f"{len(docs)} documents match {repr(args.target)}; refusing to {mode} "
                f"them all without --all:\n{listing}",
                file=sys.stderr,
            )
            sys.exit(2)

        try:
            if mode == "purge":
                res = manage.purge_documents(cfg, conn, docs, dry_run=dry, force=force)
            elif mode == "keep-files":
                res = manage.unregister_documents(cfg, conn, docs, dry_run=dry, force=force)
            else:
                res = manage.bin_documents(cfg, conn, docs, dry_run=dry, force=force)
        except manage.ManageError as e:
            if as_json:
                print(json.dumps({"ok": False, "error": str(e)}))
            else:
                print(str(e), file=sys.stderr)
            sys.exit(2)

        res["target"] = args.target
        pending = sum(d.get("pending_reviews", 0) for d in res.get("documents", []))
        if as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            verb = {"bin": "would bin" if dry else "binned",
                    "purge": "would delete" if dry else "deleted",
                    "keep-files": "would unregister" if dry else "unregistered"}[mode]
            for d in res["documents"]:
                print(f"  {verb} #{d['id']} {d['filename']}")
            if mode == "bin" and not dry:
                print(f"  -> {res['bin_dir']}  (restore with `pha bin restore {res['batch']}`)")
            elif mode == "bin" and dry:
                print("  -> bin/<new batch>/{dropbox,library}")
            if pending:
                where = "preserved in the bin" if mode == "bin" else "left on disk"
                print(f"  note: {pending} unimported library correction(s) {where}")
            print(f"  index cleared: {len(res['documents'])} document(s)")
    finally:
        conn.close()


def cmd_mv(cfg: Config, args) -> None:
    """Move ONE processed document to another dropbox directory, in place.

    The DB row (and its pages/chunks/edits/records/renders) is rewritten, not
    re-created: a plain `mv` in the shell would make the next scan treat the
    document as new and re-extract every page.
    """
    as_json = bool(getattr(args, "json", False))
    conn = db.connect(cfg.db_path)
    try:
        docs = manage.documents_matching(conn, args.target)
        if not docs:
            msg = f"no document matches {repr(args.target)}"
            if as_json:
                print(json.dumps({"ok": False, "error": msg}))
            else:
                print(msg, file=sys.stderr)
            sys.exit(2)
        if len(docs) > 1:
            listing = "\n".join(f"  #{d['id']:<4d} {d['filename']}" for d in docs)
            msg = (f"{len(docs)} documents match {repr(args.target)}; name exactly "
                   f"one by id:\n{listing}")
            if as_json:
                print(json.dumps({"ok": False, "error": msg}))
            else:
                print(msg, file=sys.stderr)
            sys.exit(2)
        try:
            res = manage.move_document(cfg, conn, docs[0], args.dest,
                                       dry_run=bool(getattr(args, "dry_run", False)),
                                       force=bool(getattr(args, "force", False)),
                                       carry_config=bool(getattr(args, "carry_config", False)))
        except manage.ManageError as e:
            if as_json:
                print(json.dumps({"ok": False, "error": str(e)}))
            else:
                print(str(e), file=sys.stderr)
            sys.exit(2)
        if as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return
        if not res.get("moved"):
            print(f"  #{res['document_id']} is already in {res.get('rel_path')}")
            return
        prefix = "would move" if res.get("dry_run") else "moved"
        print(f"  {prefix} #{res['document_id']}: {res['from_rel']}")
        print(f"      -> {res['to_rel']}")
        print(f"  library: {res['library_from']} -> {res['library_to']}")
        print(f"  citation slug: {res['slug_from']} -> {res['slug_to']}")
        route = res.get("route") or {}
        if route.get("changed"):
            if res.get("carried_config"):
                print("  processing route: would have changed — carried instead")
            else:
                print(f"  processing route: {'would change' if res.get('dry_run') else 'changed'}")
            for line in route.get("changes") or []:
                print(f"      {line}")
            if res.get("carried_config"):
                print(f"  carried: current route pinned in {route.get('pin_path')}")
                if route.get("encoders_copied"):
                    print("      encoder definitions copied: "
                          + ", ".join(route["encoders_copied"]))
        else:
            print("  processing route: unchanged")
        if res.get("warning"):
            print(f"  warning: {res['warning']}")
    finally:
        conn.close()


def cmd_bin(cfg: Config, args) -> None:
    """List, restore or purge removals parked in `bin/`."""
    sub = getattr(args, "bin_cmd", None) or "list"
    as_json = bool(getattr(args, "json", False))
    dry = bool(getattr(args, "dry_run", False))

    if sub == "list":
        batches = manage.list_batches(cfg)
        if as_json:
            print(json.dumps({"ok": True, "bin": str(cfg.bin), "batches": batches},
                             ensure_ascii=False, indent=2))
            return
        if not batches:
            print("bin is empty")
            return
        total_bytes = sum(b.get("bytes", 0) for b in batches)
        print(f"bin: {cfg.bin}  ({len(batches)} batch(es), {total_bytes / 1e6:.1f} MB)")
        for b in batches:
            print(f"  {b.get('batch')}  {b.get('removed_at', '?')}  "
                  f"{len(b.get('documents', []))} document(s)")
            for d in b.get("documents", []):
                print(f"      #{d.get('id'):<4} {d.get('rel_path')}")
        print("  restore: pha bin restore <batch>   purge: pha bin purge <batch>")
        return

    try:
        batch = manage.resolve_batch(cfg, args.target)
    except manage.ManageError as e:
        if as_json:
            print(json.dumps({"ok": False, "error": str(e)}))
        else:
            print(str(e), file=sys.stderr)
        sys.exit(2)

    if sub == "restore":
        conn = db.connect(cfg.db_path)
        try:
            res = manage.restore_batch(cfg, conn, batch,
                                       doc_ids=getattr(args, "doc", None),
                                       dry_run=dry,
                                       force=bool(getattr(args, "force", False)))
        except manage.ManageError as e:
            if as_json:
                print(json.dumps({"ok": False, "error": str(e)}))
            else:
                print(str(e), file=sys.stderr)
            sys.exit(2)
        finally:
            conn.close()
        if as_json:
            print(json.dumps(res, ensure_ascii=False, indent=2))
            return
        verb = "would restore" if dry else "restored"
        for d in res["restored"]:
            print(f"  {verb} #{d.get('id')} {d.get('rel_path')}")
        if res.get("remaining"):
            print(f"  {len(res['remaining'])} document(s) stay in the bin")
        if res.get("rescan"):
            print("  rebuild the index with:")
            for cmd in res["rescan"]:
                print(f"      {cmd}")
        return

    res = manage.purge_batch(cfg, batch, doc_ids=getattr(args, "doc", None), dry_run=dry)
    if as_json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return
    verb = "would purge" if dry else "purged"
    for d in res["purged"]:
        print(f"  {verb} #{d.get('id')} {d.get('rel_path')}")
    if not res["purged"]:
        print("  nothing matched")


def cmd_prune(cfg: Config, args) -> None:
    """Remove orphaned generated artifacts (render image caches whose document
    is gone or was superseded), or with `--library-variants` the bare
    `edited-<rules>` folders that only duplicate their `@<model>` sibling."""
    conn = db.connect(cfg.db_path)
    try:
        if getattr(args, "library_variants", False):
            res = prune_redundant_edited_dirs(cfg, conn, dry_run=args.dry_run, verbose=True,
                                              doc_id=getattr(args, "doc", None))
            verb = "would remove" if args.dry_run else "removed"
            print(f"{verb} {len(res['removed'])} redundant edited folder(s) "
                  f"({res['bytes'] / 1e6:.1f} MB)")
            if res["refused"]:
                print(f"kept {len(res['refused'])} folder(s) that are not provably redundant")
            if res["kept_bare_only"]:
                print(f"kept {res['kept_bare_only']} bare folder(s) with no model-qualified "
                      f"sibling (the document's only edited output)")
            if res["failed"]:
                print(f"FAILED to delete {len(res['failed'])} folder(s) — they are still on "
                      f"disk (the reason is printed above each path)")
                sys.exit(3)
            return
        n = prune_orphan_renders(cfg, conn, dry_run=args.dry_run, verbose=True)
        verb = "would remove" if args.dry_run else "removed"
        print(f"{verb} {n} orphaned render folder(s)")
    finally:
        conn.close()


def _render_documents(cfg: Config, conn, args) -> list:
    """The documents a `pha render` invocation covers (--all/--doc/--path)."""
    from .ingest import discover

    if getattr(args, "all", False):
        return conn.execute("SELECT * FROM documents ORDER BY id").fetchall()
    if getattr(args, "doc", None) is not None:
        doc = db.get_document(conn, int(args.doc))
        if doc is None:
            print(f"no document #{args.doc}", file=sys.stderr)
            sys.exit(2)
        return [doc]
    root = cfg.dropbox
    if getattr(args, "path", None):
        root = Path(args.path)
        if not root.is_absolute():
            root = cfg.dropbox / root
    files = discover(cfg.dropbox, cfg.dir_documents, root=root)
    return [d for d in (db.get_document_by_path(conn, str(f)) for f in files) if d]


def _cmd_render_downscale(cfg: Config, conn, docs, args) -> None:
    """`pha render --downscale`: reduce the cache to the reading resolution."""
    from .render_maintenance import downscale_document

    if not docs:
        print("no scanned documents matched (nothing to downscale)")
        return
    dry_run = bool(getattr(args, "dry_run", False))
    to_dpi = getattr(args, "to", None)
    focused = len(docs) == 1
    changed = skipped = 0
    before = saved = 0
    for d in docs:
        res = downscale_document(cfg, conn, d, to_dpi=to_dpi, dry_run=dry_run)
        if res["action"] == "skipped":
            skipped += 1
            if focused:
                print(f"  {d['filename']}: {res['reason']}")
            continue
        changed += 1
        before += int(res["before"])
        saved += int(res["saved"])
        verb = "would reduce" if dry_run else "reduced"
        mark = "≈" if res["estimated"] else ""
        print(f"  {verb} {res['pages']} page(s) of #{res['doc_id']} {d['filename']} "
              f"to {res['target_dpi']} dpi: {res['before']/2**20:.1f} MiB -> "
              f"{(res['before'] - res['saved'])/2**20:.1f} MiB "
              f"({mark}{res['saved']/2**20:.1f} MiB saved)")
        if res["failed"]:
            print(f"    ! {res['failed']} page(s) left alone (page size unknown — no "
                  f"state entry and the source is unreadable)", file=sys.stderr)
    verb = "would free" if dry_run else "freed"
    mark = "≈ " if dry_run else ""
    print(f"{changed} document(s) {'to downscale' if dry_run else 'downscaled'}; "
          f"{skipped} skipped; {verb} {mark}{saved/2**30:.2f} GiB"
          + (f" (from {before/2**30:.2f} GiB)" if changed else ""))


def cmd_render(cfg: Config, args) -> None:
    """Render the page images missing from the cache, from each document's source,
    or reduce the cache to the reading resolution (`--downscale`).

    Renders are a derived cache keyed by content hash, and a hand-over ships
    none — so a document this archive never scanned has no images when its text
    comes back from the worker. Missing images are rebuilt locally (no transfer,
    no model call) at the READING resolution: they are for looking at, not for a
    model to read (see render_cache.py). `--downscale` reduces a cache that is
    still at the model resolution; `--status` reports where the cache stands, and
    `--missing` names the finished documents whose cache holds no image at all."""
    from .ingest import _render_image_count, render_document_pages
    from .render_maintenance import status_report

    if getattr(args, "status", False) or getattr(args, "missing", False):
        from .render_maintenance import missing_renders_report
        conn = db.connect(cfg.db_path, readonly=True)
        try:
            if getattr(args, "status", False):
                print(status_report(cfg, conn))
            if getattr(args, "missing", False):
                if getattr(args, "status", False):
                    print()
                print(missing_renders_report(cfg, conn))
        finally:
            conn.close()
        return
    conn = db.connect(cfg.db_path)
    try:
        docs = _render_documents(cfg, conn, args)
        if getattr(args, "downscale", False):
            if not getattr(args, "all", False) and getattr(args, "doc", None) is None \
                    and not getattr(args, "path", None):
                print("error: --downscale needs a scope: --doc N, --path P or --all",
                      file=sys.stderr)
                sys.exit(2)
            _cmd_render_downscale(cfg, conn, docs, args)
            return
        if not docs:
            print("no scanned documents matched (nothing to render)")
            return

        rendered = skipped = errors = 0
        for d in docs:
            expected = int(d["page_count"] or 0)
            have = _render_image_count(cfg.renders / (d["sha256"] or ""))
            if args.dry_run:
                if expected and have >= expected:
                    skipped += 1
                else:
                    rendered += 1
                    print(f"  would render #{d['id']} {d['filename']}: "
                          f"{have}/{expected or '?'} image(s) present")
                continue
            res = render_document_pages(cfg, conn, int(d["id"]), verbose=True)
            if res["action"] == "rendered":
                rendered += 1
            elif res["action"] == "error":
                errors += 1
                print(f"  ! #{d['id']} {d['filename']}: {res['error']}", file=sys.stderr)
            else:
                skipped += 1
        verb = "would render" if args.dry_run else "rendered"
        print(f"{verb}: {rendered} document(s); {skipped} already complete; {errors} error(s)")
    finally:
        conn.close()


def _sidecar_summary(path: Path) -> str:
    """One-line summary of a pha.yaml's own palaeographer/editor keys."""
    import yaml

    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:
        return "(unreadable)"
    parts = []
    for key in ("palaeographer", "editor"):
        if key not in data:
            continue
        v = data[key]
        if v is None:
            parts.append(f"{key}: none")
        elif isinstance(v, str):
            parts.append(f"{key}: {v}")
        elif isinstance(v, dict):
            r = v.get("rules", "")
            m = v.get("model")
            parts.append(f"{key}: {r}" + (f" (model {m})" if m else ""))
    return ", ".join(parts) or "(empty)"


def cmd_palaeographer(cfg: Config, args) -> None:
    if args.file:
        p = cfg.dropbox / args.file if not (cfg.root / args.file).exists() else cfg.root / args.file
        if not p.exists():
            print(f"not found: {args.file}")
            return
        file_dir = p if p.is_dir() else p.parent
        sc = resolve_sidecar(cfg.dropbox, file_dir, stem=(p.stem if not p.is_dir() else None))
        model_id = None
        if sc.palaeographer:
            pal_id = sc.palaeographer.rules
            source = f"{sc.source} (pha.yaml)"
            model_id = sc.palaeographer.model
        else:
            pal_id, source = resolve_palaeographer_id(p.stem, file_dir, cfg.dropbox)
        pal = cfg.get_palaeographer(pal_id) if pal_id else cfg.get_palaeographer()
        pal = cfg.resolve_model(pal, model_id)
        print(f"palaeographer: {pal.id} ({pal.description or pal.model})")
        print(f"model: {pal.model_ref} ({pal.model})")
        print(f"params: temperature={pal.temperature} max_tokens={pal.max_tokens} "
              f"thinking={'off' if not pal.thinking else 'on'}")
        print(f"source: {source or 'config default (vision.palaeographer)'}")
        return
    print(f"default (vision.palaeographer): {cfg.active_palaeographer}")
    print(f"configured palaeographers ({cfg.palaeographers_dir}):")
    for pal_id in sorted(cfg.palaeographers):
        pal = cfg.palaeographers[pal_id]
        print(f"  {pal_id}: {pal.description or pal.model} @ {pal.model}")
    print("selection files in the dropbox:")
    pal_files = []
    for pat in ("palaeographer", "palaeographer.txt", "palaeographer.md",
                "*.palaeographer", "*.palaeographer.txt", "*.palaeographer.md"):
        pal_files.extend(cfg.dropbox.rglob(pat))
    for f in sorted(set(pal_files)):
        pal_id = re.sub(r"^[#\-*\s]+", "", f.read_text(encoding="utf-8").strip().splitlines()[0]).strip() if f.read_text(encoding="utf-8").strip() else ""
        print(f"  {f}: {pal_id or '(empty)'}")
    print("pha.yaml sidecars in the dropbox:")
    for f in sorted(set(cfg.dropbox.rglob("pha.yaml"))):
        print(f"  {f}: {_sidecar_summary(f)}")


def cmd_editor(cfg: Config, args) -> None:
    if args.file:
        p = cfg.dropbox / args.file if not (cfg.root / args.file).exists() else cfg.root / args.file
        if not p.exists():
            print(f"not found: {args.file}")
            return
        file_dir = p if p.is_dir() else p.parent
        sc = resolve_sidecar(cfg.dropbox, file_dir, stem=(p.stem if not p.is_dir() else None))
        model_id = None
        if sc.editor_set:
            ed_id = sc.editor.rules if sc.editor else None
            source = str(sc.source) if sc.source else None
            model_id = sc.editor.model if sc.editor else None
        else:
            ed_id, source = resolve_editor_id(p.stem, file_dir, cfg.dropbox)
        if ed_id and ed_id in cfg.editors:
            ed = cfg.editors[ed_id]
            ed = cfg.resolve_model(ed, model_id)
            print(f"editor: {ed.id} ({ed.description or ed.model})")
            print(f"model: {ed.model_ref} ({ed.model})")
            # The EFFECTIVE parameters, so a silently-wrong setting (e.g.
            # thinking off on a prompt that must reason to translate) is visible
            # without reading the model sheet — the 2026-09-21 Latin incident.
            print(f"params: temperature={ed.temperature} max_tokens={ed.max_tokens} "
                  f"thinking={'off' if not ed.thinking else 'on'}")
        else:
            print(f"editor: {ed_id or 'none (no editing)'}")
        print(f"source: {source or '(none — no editor configured)'}")
        return
    print(f"configured editors ({cfg.editors_dir}):")
    for ed_id in sorted(cfg.editors):
        ed = cfg.editors[ed_id]
        print(f"  {ed_id}: {ed.description or ed.model} @ {ed.model}")
    print("selection files in the dropbox:")
    ed_files = []
    for pat in ("editor", "editor.txt", "editor.md",
                "*.editor", "*.editor.txt", "*.editor.md"):
        ed_files.extend(cfg.dropbox.rglob(pat))
    for f in sorted(set(ed_files)):
        ed_id = re.sub(r"^[#\-*\s]+", "", f.read_text(encoding="utf-8").strip().splitlines()[0]).strip() if f.read_text(encoding="utf-8").strip() else ""
        print(f"  {f}: {ed_id or '(empty)'}")
    print("pha.yaml sidecars in the dropbox:")
    for f in sorted(set(cfg.dropbox.rglob("pha.yaml"))):
        print(f"  {f}: {_sidecar_summary(f)}")


def cmd_edit(cfg: Config, args) -> None:
    from .ingest import edit_all, edit_documents_under

    pages = _parse_pages(getattr(args, "page", None))
    path = getattr(args, "path", None)
    editor_override = getattr(args, "editor", None)
    model_override = getattr(args, "model", None)
    dry_run = getattr(args, "dry_run", False)
    unpin = getattr(args, "unpin", False)
    pin = not getattr(args, "no_pin", False)
    override = bool(editor_override or model_override)
    if override and not pages:
        print("error: --editor/--model override ONE page — pass --page N "
              "(a whole-document pass uses the document's configured editor)",
              file=sys.stderr)
        sys.exit(2)
    if dry_run and not pages:
        print("error: --dry-run is only meaningful with --page (nothing else to plan)",
              file=sys.stderr)
        sys.exit(2)
    if (pages or override or dry_run or unpin) and not path:
        print("error: --page/--editor/--model/--dry-run/--unpin need "
              "--path <one document> (they are per-page actions)", file=sys.stderr)
        sys.exit(2)
    if path:
        res = edit_documents_under(cfg, path, reprocess=args.reprocess, verbose=True,
                                   pages=pages, editor_override=editor_override,
                                   model_override=model_override, pin=pin,
                                   dry_run=dry_run, unpin=unpin,
                                   force_index=getattr(args, "index", False),
                                   wait_s=_lock_wait_s(args))
    else:
        res = edit_all(cfg, reprocess=args.reprocess, verbose=True,
                       page_no=min(pages) if pages else None,
                       force_index=getattr(args, "index", False),
                       wait_s=_lock_wait_s(args))
    if dry_run:
        _print_edit_plan(res)
        return
    if unpin:
        for r in res["results"]:
            if r["action"] == "unpinned":
                print(f"  unpinned {r['unpinned']} page edit(s) of {r['filename']} "
                      f"— the text is kept; a later `pha edit` may re-edit them")
            else:
                print(f"  {r.get('reason', 'nothing to unpin')}")
        return
    edited = sum(1 for r in res["results"] if r["action"] == "edited")
    print(f"edited {edited} document(s)")
    for r in res["results"]:
        if r["action"] == "edited":
            print(f"  + {r['filename']} [{r['editor']}] ({r['pages']} pages)")
            if r.get("stalled"):
                pages = ", ".join(str(p) for p in r["stalled"])
                print(f"    ⏱ {len(r['stalled'])} page(s) abandoned (model stalled): "
                      f"{pages} — re-run `pha edit` to retry them", file=sys.stderr)
            for p in r.get("kept_pinned") or []:
                print(f"    · kept pinned page {p} (edited earlier with a chosen "
                      f"editor/model; `pha edit --unpin --path … --page {p}` releases it)")
            for p in r.get("refused_reviewed") or []:
                print(f"    ! page {p}: human-reviewed — not re-edited "
                      f"(`pha review --unset --doc <doc> --page {p}` releases it)",
                      file=sys.stderr)
            for p, ed in r.get("released_override") or []:
                print(f"    · page {p}: released the per-page override from editor {ed} "
                      f"(re-edited with the configured editor)")
            if r.get("override"):
                _print_page_reedit(r)
        elif r.get("action") == "error":
            print(f"  ! {r.get('reason') or r.get('error')}", file=sys.stderr)
        elif r.get("reason") != "no editor configured":
            print(f"  ! {r['filename']}: {r.get('reason', r['action'])}")
    # The edit pass indexes the documents it touched (and repairs a document
    # whose index was never written); report that, rather than silently
    # leaving search on the pre-edit text. A failure is reported, not fatal.
    indexed = res.get("indexed", 0)
    if indexed:
        print(f"re-indexed {indexed} document(s) so search covers the edited text")
    for msg in res.get("index_failed", []):
        print(f"  ! not re-indexed: {msg} — run: pha reindex", file=sys.stderr)


def _print_edit_plan(res: dict) -> None:
    """`pha edit --page N --editor X --model Y --dry-run`: no model call."""
    for r in res["results"]:
        if r["action"] != "planned":
            print(f"  ! {r.get('reason') or r.get('error') or r['action']}", file=sys.stderr)
            continue
        print(f"plan for {r['filename']} ({r['path']}):")
        for e in r["plan"]:
            if e["action"] == "error":
                print(f"  page {e['page']}: ! {e['reason']}")
            elif e["action"] == "refused":
                print(f"  page {e['page']}: refused — {e['reason']}")
            else:
                frm, to = e["from"], e["to"]
                pin = " [pinned]" if e["pinned"] else ""
                print(f"  page {e['page']}: re-edit (was "
                      f"{frm['editor'] or '?'}@{frm['model'] or '?'}, "
                      f"{e['chars']} chars){pin} → "
                      f"{to['editor'] or '?'}@{to['model'] or '?'}")


def _print_page_reedit(r: dict) -> None:
    """One line per overridden page: before → after, and what followed."""
    for d in r.get("details") or []:
        frm, to = d["from"], d["to"]
        print(f"    ↻ page {d['page']}: "
              f"{frm['editor'] or '?'}@{frm['model'] or '?'} → "
              f"{to['editor']}@{to['model'] or '?'} "
              f"({d['chars']['before']} → {d['chars']['after']} chars"
              + (", pinned" if d["pinned"] else ", not pinned") + ")")


def cmd_key(cfg: Config, args) -> None:
    """Manage secrets referenced as ${NAME} in palaeographer/editor files.

    `pha key --set NAME` reads the value from stdin and stores it in the
    platform secret store (Keychain / secret-tool / DPAPI), falling back to the gitignored .env file.
    `pha key` shows which referenced variables are resolvable.
    """
    from .config import _secret_get, _secret_set

    if args.set:
        name = args.set
        value = sys.stdin.readline().strip()
        if not value:
            print(f"no value provided for {name}")
            return
        if _secret_set(name, value):
            print(f"stored {name} in the OS secret store (service pha)")
        else:
            envp = cfg.root / ".env"
            lines = [l for l in envp.read_text(encoding="utf-8").splitlines()
                     if l.strip() and not l.startswith(f"{name}=")] if envp.exists() else []
            lines.append(f"{name}={value}")
            envp.write_text("\n".join(lines) + "\n", encoding="utf-8")
            print(f"OS secret store unavailable; stored {name} in {envp} (gitignored)")
        return
    names = set()
    # models/ matters as much as the content dirs: a model file is where the
    # api_key actually lives (palaeographer/editor files are content-only and
    # carry no key), so scanning only those two missed every wired-up key.
    for d in (cfg.models_dir, cfg.palaeographers_dir, cfg.editors_dir):
        for f in d.glob("*.md"):
            for line in f.read_text(encoding="utf-8").splitlines():
                if line.strip().startswith("api_key:"):
                    m = re.search(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", line)
                    if m:
                        names.add(m.group(1))
    if not names:
        print("no ${...} api_key references found in models/, palaeographers/, editors/")
        return
    for name in sorted(names):
        src = "environment" if os.environ.get(name) else ("OS secret store" if _secret_get(name) else "unset")
        print(f"  {name}: {src}")


def cmd_upload(cfg: Config, args) -> None:
    """`pha upload document|collection <PATH>` — copy a document/collection
    into the dropbox at the conventional location."""
    from .upload import upload as do_upload
    kind = getattr(args, "kind", None)
    src = args.path
    try:
        report = do_upload(
            cfg, src, kind,
            name=getattr(args, "name", None),
            replace=getattr(args, "replace", False),
            merge=getattr(args, "merge", False),
        )
    except FileNotFoundError as e:
        print(f"error: {e}", file=sys.stderr)
        return
    except FileExistsError as e:
        print(f"error: {e}", file=sys.stderr)
        return
    print(f"uploaded {report['kind']}: {report['source']}")
    print(f"  -> {report['destination']}  ({report['files_copied']} file(s))")


def _set_env_in_dotenv(cfg: Config, env_name: str, display: str, current: str,
                       path: str | None = None) -> None:
    """Prompt for (or accept) a path and store it as env_name in the
    gitignored project .env. Used by the DEPRECATED `pha set dropbox` only —
    the archive location goes in `config.yaml` (see
    `_set_archive_dir_in_config`)."""
    if not path:
        try:
            if not sys.stdin.isatty():
                path = sys.stdin.readline().strip()
        except Exception:
            path = None
    if not path:
        print(f"{display}:")
        print(f"  current: {current}")
        try:
            path = input("Path (Enter to keep current): ").strip()
        except (EOFError, KeyboardInterrupt):
            path = ""
    if path:
        expanded = os.path.expanduser(path).strip()
        if not os.path.isabs(expanded):
            expanded = str((cfg.root / expanded).resolve())
        envp = cfg.root / ".env"
        lines = [l for l in envp.read_text(encoding="utf-8").splitlines()
                 if l.strip() and not l.startswith(f"{env_name}=")] if envp.exists() else []
        lines.append(f"{env_name}={expanded}")
        envp.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"stored {env_name} -> {expanded}  (in {envp}, gitignored)")
    else:
        print(f"{env_name} unchanged: {current}")


def _write_paths_archive_dir(text: str, value: str) -> str:
    """Set `paths.archive_dir` in config.yaml, preserving everything else.

    A targeted line edit rather than a YAML round-trip: config.yaml carries
    explanatory comments that `yaml.safe_dump` would strip. Only a
    `archive_dir:` key inside the `paths:` block is touched.
    """
    lines = text.splitlines()
    paths_at = None
    for i, line in enumerate(lines):
        if re.match(r"^paths:\s*(#.*)?$", line):
            paths_at = i
            break
    if paths_at is None:
        block = ["paths:", f"  archive_dir: {value}"]
        if lines and lines[-1].strip():
            lines.append("")
        return "\n".join(lines + block) + "\n"
    # inside the block, up to the next top-level key
    end = len(lines)
    for j in range(paths_at + 1, len(lines)):
        if lines[j].strip() and not lines[j][:1].isspace():
            end = j
            break
    for j in range(paths_at + 1, end):
        if re.match(r"^\s+archive_dir:", lines[j]):
            indent = lines[j][: len(lines[j]) - len(lines[j].lstrip())]
            lines[j] = f"{indent}archive_dir: {value}"
            return "\n".join(lines) + "\n"
    lines.insert(paths_at + 1, f"  archive_dir: {value}")
    return "\n".join(lines) + "\n"


def _clear_dotenv_archive_dir(cfg: Config) -> bool:
    """Drop a legacy PHA_ARCHIVE_DIR line from .env. True if one was removed."""
    envp = cfg.root / ".env"
    if not envp.exists():
        return False
    try:
        lines = envp.read_text(encoding="utf-8").splitlines()
    except OSError:
        return False
    kept = [l for l in lines if not l.strip().startswith("PHA_ARCHIVE_DIR=")]
    if len(kept) == len(lines):
        return False
    try:
        envp.write_text(("\n".join(kept) + "\n") if kept else "", encoding="utf-8")
    except OSError:
        return False
    return True


def _resolve_archive_path_arg(cfg: Config, path: str | None) -> str | None:
    """The archive path to store: the argument, stdin, or an interactive prompt.

    Returns an absolute, `~`-expanded path — or None when nothing was given,
    which means "keep the current one".
    """
    current = str(getattr(cfg, "archive_dir", "") or "")
    if not path:
        try:
            if not sys.stdin.isatty():
                path = sys.stdin.readline().strip()
        except Exception:
            path = None
    if not path:
        print("Archive directory:")
        print(f"  current: {current}")
        try:
            path = input("Path (Enter to keep current): ").strip()
        except (EOFError, KeyboardInterrupt):
            path = ""
    if not path:
        print(f"archive_dir unchanged: {current}")
        return None
    expanded = os.path.expanduser(path).strip()
    if not os.path.isabs(expanded):
        expanded = str((cfg.root / expanded).resolve())
    return expanded


def _set_archive_dir_in_config(cfg: Config, path: str | None) -> None:
    """Prompt for (or accept) an archive root and store it in config.yaml.

    `config.yaml` is the tracked, reviewable home for the archive location
    (DEC: one visible pointer instead of a gitignored `.env` line that can go
    stale unnoticed). `PHA_ARCHIVE_DIR` in the real environment still wins, so
    a one-off or per-machine override needs no file edit — and the legacy
    `.env` line, which is checked BEFORE config.yaml, is removed here so that
    this write actually takes effect (see `Config.load`).
    """
    expanded = _resolve_archive_path_arg(cfg, path)
    if expanded is None:
        return
    cfgp = cfg.root / "config.yaml"
    try:
        text = cfgp.read_text(encoding="utf-8") if cfgp.exists() else ""
    except OSError as e:
        print(f"error: cannot read {cfgp}: {e}", file=sys.stderr)
        return
    try:
        cfgp.write_text(_write_paths_archive_dir(text, expanded), encoding="utf-8")
    except OSError as e:
        print(f"error: cannot write {cfgp}: {e}", file=sys.stderr)
        return
    print(f"stored paths.archive_dir -> {expanded}  (in {cfgp})")
    if _clear_dotenv_archive_dir(cfg):
        print("removed the legacy PHA_ARCHIVE_DIR line from .env "
              "(config.yaml is now the source of truth)")


def _set_archive_dir_in_user_config(cfg: Config, path: str | None) -> None:
    """`pha set archive-dir --global`: store the pointer in the PER-USER
    settings instead of a project's `config.yaml`.

    This is what a built/installed pha needs when it is launched with no
    project around it — an MCP client starts `pha mcp` from whatever cwd it
    has, often "/", so there is no `config.yaml` to find. It is also where
    settings that belong to the person rather than to a checkout live (see
    `config.user_config_dir`; several archives and auxiliary-software settings
    will join it). `PHA_ARCHIVE_DIR` in the environment, a legacy `.env` line
    and a real project `config.yaml` all still outrank it.
    """
    expanded = _resolve_archive_path_arg(cfg, path)
    if expanded is None:
        return
    f = user_settings_file()
    try:
        f.parent.mkdir(parents=True, exist_ok=True)
        text = f.read_text(encoding="utf-8") if f.exists() else ""
    except OSError as e:
        print(f"error: cannot read {f}: {e}", file=sys.stderr)
        return
    from . import archive_registry as registry
    try:
        registry.activate(expanded)
    except OSError as e:
        print(f"error: cannot write {f}: {e}", file=sys.stderr)
        return
    print(f"stored paths.archive_dir -> {expanded}  (in {f})")
    if cfg.archive_source_kind in ("env", "dotenv"):
        print("note: PHA_ARCHIVE_DIR is set for this shell (or in .env) and "
              "still wins over the per-user setting.", file=sys.stderr)


def _set_archive_dir_smart(cfg: Config, path: str | None) -> None:
    """Default scope for `pha set archive-dir`: user settings unless a real
    project config.yaml exists.

    An installed pha started from an arbitrary cwd has no project to attach a
    pointer to; writing a stray config.yaml in the cwd (as the fresh-install
    prompt used to) is invisible to the MCP/DSH process, which starts at "/".
    The per-user settings are the pointer such a process can find.
    """
    if (cfg.root / "config.yaml").is_file():
        _set_archive_dir_in_config(cfg, path)
    else:
        print("no config.yaml in this context; storing the pointer in the "
              "per-user settings.", file=sys.stderr)
        _set_archive_dir_in_user_config(cfg, path)


def _archive_dir_add(cfg: Config, path: str | None) -> None:
    """Register an archive in the per-user settings.

    No per-user default yet: make this path the active one. A default already
    exists: keep it and register the new path as an alternative, with the
    command that switches to it.
    """
    from . import archive_registry as registry

    expanded = _resolve_archive_path_arg(cfg, path)
    if expanded is None:
        return
    current = registry.active()
    if not current:
        _set_archive_dir_in_user_config(cfg, expanded)
        return
    same = str(Path(current).expanduser().resolve()) == str(Path(expanded).expanduser().resolve())
    if same:
        print(f"{expanded} is already the active per-user archive")
        return
    added = registry.register(expanded)
    verb = "registered" if added else "already registered"
    print(f"{verb} {expanded} as an alternative archive")
    print(f"run `pha set archive-dir --use {expanded}` to make it active")


def _archive_dir_list(cfg: Config, as_json: bool = False) -> None:
    from . import archive_registry as registry

    user_default = registry.active()
    rows = [
        {
            "path": path,
            "active": bool(user_default) and path == user_default,
            "exists": Path(path).is_dir(),
        }
        for path in registry.archives()
    ]
    report = {
        "archive_dir": str(cfg.archive_dir),
        "archive_source": cfg.archive_source_kind,
        "per_user_default": user_default or None,
        "archives": rows,
    }
    if as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    print(f"effective archive: {cfg.archive_dir}  (source: {cfg.archive_source_kind})")
    if user_default:
        print(f"per-user default : {user_default}")
    else:
        print("per-user default : (none)")
    if not rows:
        print("registered       : (none)")
        return
    print("registered       :")
    for row in rows:
        marks = []
        if row["active"]:
            marks.append("active")
        if not row["exists"]:
            marks.append("missing")
        suffix = " (" + ", ".join(marks) + ")" if marks else ""
        print(f"  - {row['path']}{suffix}")


def _archive_dir_use(cfg: Config, path: str) -> int:
    from . import archive_registry as registry

    try:
        f = registry.activate(path)
    except OSError as e:
        print(f"error: cannot write the per-user settings: {e}", file=sys.stderr)
        return 1
    print(f"active per-user archive -> {Path(path).expanduser().resolve()}  (in {f})")
    print("PHA_ARCHIVE_DIR in the environment, or a project config.yaml, still wins for a run.")
    return 0


def _archive_dir_remove(cfg: Config, path: str, force: bool = False) -> int:
    from . import archive_registry as registry

    ok, message = registry.remove(path, force=force)
    if not ok:
        print(f"error: {message}", file=sys.stderr)
        known = registry.archives()
        print("known archives: " + (", ".join(known) if known else "(none)"), file=sys.stderr)
        return 1
    print(message)
    return 0


def cmd_set_archive_dir(cfg: Config, args) -> None:
    """`pha set archive-dir [--user|--project|--global]` — set or register an
    archive data root.

    The default scope is inferred: an existing project `config.yaml` is
    updated; otherwise the per-user settings are used. A path argument either
    activates the pointer (when the target scope has no default yet) or is
    registered as an alternative; `--use PATH` activates a registered path,
    `--remove PATH` removes one, and `--list` shows the registry. Registry
    commands always operate on the per-user settings.
    """
    path = getattr(args, "path", None)
    if getattr(args, "list_", False):
        _archive_dir_list(cfg, as_json=bool(getattr(args, "json", False)))
        return
    if getattr(args, "remove", None):
        rc = _archive_dir_remove(cfg, str(args.remove), force=bool(getattr(args, "force", False)))
        if rc:
            sys.exit(rc)
        return
    if getattr(args, "use", None):
        rc = _archive_dir_use(cfg, str(args.use))
        if rc:
            sys.exit(rc)
        return
    if getattr(args, "global_", False) or getattr(args, "user_", False):
        _archive_dir_add(cfg, path)
        return
    if getattr(args, "project_", False):
        _set_archive_dir_in_config(cfg, path)
        return
    if (cfg.root / "config.yaml").is_file():
        _set_archive_dir_in_config(cfg, path)
    else:
        _archive_dir_add(cfg, path)


def cmd_list_archive_dir(cfg: Config, args) -> None:
    _archive_dir_list(cfg, as_json=bool(getattr(args, "json", False)))


def cmd_use_archive_dir(cfg: Config, args) -> None:
    rc = _archive_dir_use(cfg, str(args.path))
    if rc:
        sys.exit(rc)


def cmd_remove_archive_dir(cfg: Config, args) -> None:
    path = getattr(args, "path", None)
    if not path:
        print("usage: pha rm archive-dir PATH [--force]", file=sys.stderr)
        sys.exit(2)
    rc = _archive_dir_remove(cfg, str(path), force=bool(getattr(args, "force", False)))
    if rc:
        sys.exit(rc)


def cmd_init_archive(cfg: Config, args) -> None:
    """`pha init-archive <PATH>` — create a new self-contained pha archive.

    Creates the default structure (dropbox/documents, dropbox/collections,
    library, renders, notes, palaeographers/editors/encoders with zero-config
    defaults, skills/ with the pha-specific agent skills) plus a README.md,
    AGENTS.md and a .gitignore. If PATH does not exist it is created; if it
    exists it must be empty (never touches an existing archive)."""
    from .archive_init import init_archive
    try:
        p = init_archive(args.path, project_root=cfg.root)
    except (FileExistsError, NotADirectoryError) as e:
        print(f"error: {e}", file=sys.stderr)
        return
    print(f"created archive at {p}")
    print("  dropbox/documents/  dropbox/collections/   (drop your sources here)")
    print("  library/  renders/  notes/  palaeographers/  editors/  encoders/")
    print("  skills/                                  (pha agent skills)")
    print("  README.md + AGENTS.md + .gitignore written")
    print("point pha at it with:  pha set archive-dir " + str(p))


def cmd_set_dropbox(cfg: Config, args) -> None:
    """DEPRECATED alias for setting just the dropbox (documents) folder.

    Use `pha set archive-dir` instead; this only relocates the documents
    folder, not the rest of the archive."""
    path = getattr(args, "path", None) or (getattr(args, "dropbox", None) or None)
    _set_env_in_dotenv(cfg, "PHA_DROPBOX", "Dropbox (documents) folder",
                       str(getattr(cfg, "dropbox", "")), path)


def _print_embed_window(cfg: Config) -> None:
    """Show the input window chunks will be sized against, asking the server.

    The endpoint does not report truncation, so this is the only way to know
    whether a model change made the effective budget smaller. Best-effort: an
    unreachable server prints the configured fallback.
    """
    from . import embed as embed_lib

    probe = _client(cfg, cfg.embed_base_url, 3)
    try:
        tokens = probe.embedding_window(cfg.embed_model)
        budget = embed_lib.max_input_chars(cfg, probe)
        chunk = embed_lib.chunk_size(cfg, probe)
    finally:
        probe.close()
    if tokens:
        print(f"input window    : {tokens} tokens reported by the server "
              f"(~{budget} chars); chunks <= {chunk} chars")
    else:
        print(f"input window    : {budget} chars from embeddings.context_tokens "
              f"(the server did not report one); chunks <= {chunk} chars")


def cmd_set_embeddings(cfg: Config, args) -> None:
    """Change the embedding model/server for THIS machine.

    `embeddings.*` used to be editable only in the project `config.yaml` — a
    git-tracked file, so switching the embedding model on a checkout dirtied
    the repo (`pha update` pulls with `--ff-only`), and a wheel install had no
    config.yaml at all and fell back to the defaults compiled into pha. The
    embedding model is a MACHINE setting — which server and which model exist
    on this computer — so it lives in the per-user settings and overrides the
    checkout key by key (see `Config.load` and `config.EMBED_SOURCE_TEXT`).

    With no flags, print what is effective and where it came from.
    """
    from . import archive_registry as registry

    changes = {
        "model": getattr(args, "model", None),
        "base_url": getattr(args, "base_url", None),
        "server": getattr(args, "server", None),
        "backend": getattr(args, "backend", None),
        "batch_size": getattr(args, "batch_size", None),
        "timeout_s": getattr(args, "timeout_s", None),
        "context_tokens": getattr(args, "context_tokens", None),
        "max_chars": getattr(args, "max_chars", None),
    }
    changes = {k: v for k, v in changes.items() if v is not None}

    if getattr(args, "unset", False):
        if changes:
            print("error: --unset takes no other setting", file=sys.stderr)
            sys.exit(2)
        if registry.unset_section("embeddings"):
            print(f"removed the embeddings block from {user_settings_file()}")
            print("the project config.yaml (or the built-in default) applies again")
        else:
            print(f"no embeddings block in {user_settings_file()} — nothing to remove")
        return

    if not changes:
        src = EMBED_SOURCE_TEXT.get(cfg.embed_source, cfg.embed_source)
        print(f"embedding model : {cfg.embed_model}")
        print(f"endpoint        : {cfg.embed_base_url}")
        print(f"backend         : {cfg.embed_backend}")
        print(f"server key      : {cfg.embed_server or '(the endpoint URL)'}")
        print(f"batch size      : {cfg.embed_batch_size}   timeout: {cfg.embed_timeout_s}s")
        print(f"source          : {src}")
        print(f"per-user file   : {user_settings_file()}")
        _print_embed_window(cfg)
        print("change it with  : pha set embeddings --model <id> [--base-url URL]")
        return

    if "model" in changes and not str(changes["model"]).strip():
        print("error: --model must not be empty", file=sys.stderr)
        sys.exit(2)
    if "base_url" in changes and not str(changes["base_url"]).startswith(("http://", "https://")):
        print("error: --base-url must start with http:// or https://", file=sys.stderr)
        sys.exit(2)
    for key in ("batch_size", "timeout_s", "context_tokens"):
        if key in changes and int(changes[key]) < 1:
            print(f"error: --{key.replace('_', '-')} must be at least 1", file=sys.stderr)
            sys.exit(2)
    if "max_chars" in changes and int(changes["max_chars"]) < 64:
        print("error: --max-chars must be at least 64", file=sys.stderr)
        sys.exit(2)

    for key, value in changes.items():
        registry.set_setting("embeddings", key, value)
    f = user_settings_file()
    for key, value in changes.items():
        print(f"stored embeddings.{key} -> {value!r}  (in {f})")
    print(f"source: {EMBED_SOURCE_TEXT['user']} — it overrides any "
          "`embeddings:` block in the project config.yaml")
    if changes.get("model") or changes.get("base_url"):
        probe = _client(cfg, str(changes.get("base_url") or cfg.embed_base_url), 3)
        try:
            tokens = probe.embedding_window(
                str(changes.get("model") or cfg.embed_model))
        finally:
            probe.close()
        if tokens:
            print(f"input window   : {tokens} tokens reported by the server "
                  f"for this model — chunks are sized against it")
    if "model" in changes:
        print("run `pha reindex` to re-embed this archive with the new model "
              "(only chunks of another model are re-embedded).")
    elif "context_tokens" in changes or "max_chars" in changes:
        print("chunk and note sizes are derived from this setting: "
              "`pha reindex --force` re-chunks the archive with it.")
    else:
        print("the model name is unchanged, so stored vectors stay valid; "
              "`pha reindex --force` re-embeds if the server itself changed.")


def cmd_encoder(cfg: Config, args) -> None:
    if getattr(args, "new", False):
        cmd_encoder_new(cfg, args)
        return
    if args.file:
        p = cfg.dropbox / args.file if not (cfg.root / args.file).exists() else cfg.root / args.file
        if not p.exists():
            print(f"not found: {args.file}")
            return
        enc_files = encoder_files_for(p.stem, p if p.is_dir() else p.parent, cfg.dropbox)
        if enc_files:
            for f in enc_files:
                e = cfg.encoder_from_file(f)
                pages = f" pages={e.pages}" if e and e.pages else ""
                print(f"encoder: {f.stem} ({e.description or e.model if e else '?'}){pages}")
                print(f"  source: {f}")
        else:
            print("encoder: none (no encoding)")
        return
    # list all collection-local encoders
    found = sorted(cfg.dropbox.rglob("encoders/*.md"))
    found = [f for f in found if not f.name.startswith("_")
             and not re.search(r"\.(prompt|langextract)\.md$", f.name)]
    if not found:
        print("no encoders configured (drop encoders/*.md files next to your documents)")
        return
    print("encoders (next to their sources):")
    for f in found:
        e = cfg.encoder_from_file(f)
        pages = f" pages={e.pages}" if e and e.pages else ""
        print(f"  {f}: {e.description if e else '?'}{pages}")


def _print_encode_page_results(res: dict, dry_run: bool) -> None:
    """Report `pha encode --page` plans/results: what was pinned, what not."""
    results = res.get("results") or []
    for r in results:
        action = r.get("action")
        if action in ("error", "refused", "skipped"):
            print(f"  ! {r.get('filename', '?')}: {r.get('reason', action)}", file=sys.stderr)
            continue
        if action == "unpinned":
            where = f" on page {r['page']}" if r.get("page") else ""
            print(f"  released {r.get('unpinned', 0)} record pin(s) of {r.get('filename')}{where}")
            continue
        page = r.get("page")
        label = f"{r.get('filename')} page {page}"
        if action == "planned":
            flags = []
            if r.get("pin"):
                flags.append("pin")
            if r.get("replace"):
                flags.append("--replace")
            if r.get("outside_range"):
                flags.append(f"OUTSIDE the encoder's declared range {r.get('pages')}")
            extra = f" [{', '.join(flags)}]" if flags else ""
            print(f"  would encode {label} with {r.get('encoder')}@{r.get('model') or '?'}"
                  f" ({r.get('chars')} chars){extra}")
            if r.get("existing_on_page"):
                pinned = r.get("existing_pinned_on_page") or 0
                print(f"      replaces {r['existing_on_page']} existing record(s) on the page"
                      + (f", {pinned} pinned" if pinned else ""))
            continue
        # encoded
        if r.get("no_record"):
            # R4: the pin certifies an extraction that happened. Say it plainly.
            print(f"  no record detected on {label} — nothing pinned")
            continue
        if not r.get("records"):
            print(f"  {label}: nothing stored")
        else:
            detail = f"{r['records']} record(s)"
            if r.get("dropped"):
                detail += f", {r.get('dropped')} duplicate(s) dropped"
            if r.get("refused"):
                detail += f", {r.get('refused')} refused"
            state = "pinned" if r.get("pinned") else "NOT pinned (--no-pin)"
            print(f"  + {label} [{r.get('encoder')}@{r.get('model') or '?'}] {detail} — {state}")
        if r.get("outside_range"):
            print(f"    ! page {page} is outside the encoder's declared range "
                  f"{r.get('pages')} — allowed on purpose (exception repair)",
                  file=sys.stderr)
        for clash in r.get("clashes") or []:
            print(f"    ! {clash.get('record')}: {clash.get('reason')} — "
                  f"re-run with --replace to supersede it", file=sys.stderr)
        for w in r.get("lost_windows") or []:
            print(f"    ! lost window {w.get('pages')}: {w.get('reason')}", file=sys.stderr)
    if dry_run:
        return


def cmd_encode(cfg: Config, args) -> None:
    raw_doc = getattr(args, "doc", None)
    doc_id = None
    if raw_doc not in (None, ""):
        try:
            doc_id = int(raw_doc)
        except (TypeError, ValueError):
            print(f"error: --doc must be a document id (got {raw_doc!r})", file=sys.stderr)
            sys.exit(2)

    pages = _parse_pages(getattr(args, "page", None))
    encoder = getattr(args, "encoder", None)
    model_override = getattr(args, "model", None)
    no_pin = bool(getattr(args, "no_pin", False))
    unpin = bool(getattr(args, "unpin", False))
    replace = bool(getattr(args, "replace", False))
    dry_run = bool(getattr(args, "dry_run", False))
    per_page_only = bool(encoder or model_override or replace or no_pin)
    if per_page_only and not pages:
        print("error: --encoder/--model/--replace/--no-pin are per-page actions — "
              "pass --page N (a bulk pass uses each collection's configured encoders)",
              file=sys.stderr)
        sys.exit(2)
    if pages or unpin:
        res = encode_pages(
            cfg, doc_id=doc_id, path=getattr(args, "path", None), pages=pages,
            encoder_id=encoder, model_override=model_override,
            pin=not no_pin, replace=replace, dry_run=dry_run, unpin=unpin,
            verbose=True,
            include_leased=bool(getattr(args, "include_leased", False)),
            wait_s=_lock_wait_s(args),
        )
        _print_encode_page_results(res, dry_run)
        return

    res = encode_documents(
        cfg,
        path=getattr(args, "path", None),
        doc_id=doc_id,
        reprocess=bool(getattr(args, "reprocess", False)),
        verbose=True,
        dry_run=bool(getattr(args, "dry_run", False)),
        include_leased=bool(getattr(args, "include_leased", False)),
    )
    if getattr(args, "dry_run", False):
        planned = [r for r in res["results"] if r["action"] == "planned"]
        errors = [r for r in res["results"] if r["action"] == "error"]
        target = getattr(args, "path", None) or (f"doc {doc_id}" if doc_id is not None else "every document")
        print(f"would encode {target}: {len(planned)} encoder run(s)")
        for r in planned:
            model = f" model={r['model']}" if r.get("model") else ""
            pages = f" pages={r['pages']}" if r.get("pages") else ""
            structure = f" structure={r['structure']}" if r.get("structure") else ""
            print(f"  - {r['filename']}: {r['encoder']}{model}{pages}{structure}")
        for r in errors:
            print(f"  ! {r['filename']}: {r['encoder']}: {r.get('reason')}", file=sys.stderr)
        if not planned and not errors:
            print("  (nothing to do)")
        return
    encoded = sum(1 for r in res["results"] if r["action"] == "encoded")
    print(f"encoded {encoded} document(s)")
    total_lost = 0
    total_same_page = 0
    for r in res["results"]:
        if r["action"] == "encoded":
            lost = list(r.get("lost_windows") or [])
            total_lost += len(lost)
            dropped = int(r.get("duplicates_dropped") or 0)
            same_page = int(r.get("same_page_duplicates") or 0)
            total_same_page += same_page
            detail = f"{r['records']} records"
            if r.get("windows") is not None:
                detail += f", {r['windows']} windows"
            if dropped:
                detail += f", {dropped} duplicate(s) dropped"
                if same_page:
                    detail += f" ({same_page} same-page)"
            if lost:
                detail += f", {len(lost)} WINDOW(S) LOST"
            print(f"  + {r['filename']} [{r['encoder']}] ({detail})")
            for w in lost:
                print(f"    ! lost {w.get('pages')}: {w.get('reason')}", file=sys.stderr)
            for d in (r.get("same_page_duplicate_examples") or [])[:3]:
                print(f"    ! same-page duplicate: p.{d.get('page')} {d.get('dropped')} "
                      f"~ {d.get('kept')} (score {d.get('score')})", file=sys.stderr)
        elif r.get("reason") not in ("no encoder configured", "records up to date"):
            print(f"  ! {r['filename']}: {r.get('reason', r['action'])}")
    if total_same_page:
        print(f"warning: {total_same_page} same-page record(s) were dropped as duplicates; "
              f"only a re-read of the SAME entry should merge — check them against the "
              f"source if this count looks high", file=sys.stderr)
    if total_lost:
        print(f"warning: {total_lost} encoder window(s) lost; the records are incomplete "
              f"(re-run the affected document after raising max_tokens or fixing the encoder)",
              file=sys.stderr)


def cmd_test(cfg: Config, args) -> None:
    """`pha test [target]` — run transcription/editing/encoding on a sample.

    Tests the resolved pha.yaml configuration on a handful of pages, writing
    the output (and a report.md) to a scratch dir WITHOUT touching the real
    archive. `--show` re-prints the most recent saved report.
    """
    from .testrun import run_test, show_latest, list_runs, clean_runs

    if getattr(args, "show", False):
        sys.exit(show_latest(cfg, getattr(args, "target", None)))

    if getattr(args, "list", False):
        runs = list_runs(cfg)
        if not runs:
            print("no pha test reports found")
            return
        for r in runs:
            ts = datetime.fromtimestamp(r["mtime"]).strftime("%Y-%m-%d %H:%M:%S")
            print(f"  {r['name']}  {r['target']!r}  "
                  f"({r['documents']} doc(s), pages={r['pages']})  {ts}")
        print(f"\n{len(runs)} test run(s). `pha test --clean` removes them.")
        return

    if getattr(args, "clean", False):
        res = clean_runs(cfg, getattr(args, "target", None),
                         dry_run=bool(getattr(args, "dry_run", False)))
        verb = "would remove" if getattr(args, "dry_run", False) else "removed"
        for c in res["cleaned"]:
            print(f"  {verb} {c}")
        if not res["cleaned"]:
            msg = "nothing to clean"
            if getattr(args, "target", None):
                msg += f" matching {args.target!r}"
            print(msg)
        else:
            print(f"{verb} {res['removed']} test run(s)")
        return

    if not getattr(args, "target", None):
        print("error: specify a document or collection to test, e.g.\n"
              "  pha test collections/COLX --pages 3\n"
              "  pha test documents/ms123 --pages 2 --random\n"
              "  pha test --show          # re-print the most recent report\n"
              "  pha test --list          # list saved test reports\n"
              "  pha test --clean         # delete them",
              file=sys.stderr)
        sys.exit(1)

    try:
        res = run_test(
            cfg,
            getattr(args, "target", None),
            pages=getattr(args, "pages", 3),
            randomize=bool(getattr(args, "random", False)),
            seed=getattr(args, "seed", None),
            palaeographer=getattr(args, "palaeographer", None),
            editor=getattr(args, "editor", None),
            encoder=getattr(args, "encoder", None),
            model=getattr(args, "model", None),
            prompt=getattr(args, "prompt", None),
            temperature=getattr(args, "temperature", None),
            max_tokens=getattr(args, "max_tokens", None),
            verbose=True,
            page=getattr(args, "page", None),
        )
    except KeyError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)

    if res.get("skipped"):
        print(f"test skipped: {res['reason']}", file=sys.stderr)
        sys.exit(1)

    report = Path(res["scratch"]) / "report.md"
    if report.exists():
        print(report.read_text(encoding="utf-8"))
    else:
        print(f"results in {res['scratch']}")


def cmd_encoder_new(cfg: Config, args) -> None:
    from .encoder_helper import run
    raise SystemExit(run(cfg))


def cmd_migrate_config(cfg: Config, args) -> None:
    """`pha migrate-config` — one-shot migration to the models/ registry +
    pha.yaml sidecar layout. Idempotent: already-migrated files are skipped."""
    from .migrate import migrate_config, print_report

    report = migrate_config(cfg, dry_run=args.dry_run, remove_selection_files=args.remove)
    if args.dry_run:
        print("dry-run — no files changed")
    print_report(report)


def cmd_mcp(cfg: Config, args) -> None:
    from . import mcp_server

    mcp_server.main(args.transport, args.host, args.port)


def cmd_bench(cfg: Config, args) -> None:
    """`pha bench` — benchmark corpora (readings, comparison, reference, verify)."""
    from . import bench

    rc = bench.run_command(cfg, args)
    if rc:
        sys.exit(rc)


def cmd_serve(cfg: Config, args) -> None:
    """`pha serve` — a read-only viewer with stable page URLs.

    The HTML page shows the render plus the stored raw transcription and the
    effective edited reading when available; the bare JPEG remains at
    `/doc/<slug>/p<NNN>.jpg`. Loopback by default; `--host 0.0.0.0` is a
    deliberate opt-in (it exposes the archive to the network) and logs a
    warning. Nothing here writes: mutations stay behind the scan/edit lock.
    """
    from .serve import run_server

    run_server(cfg, host=args.host or cfg.serve_host, port=args.port or cfg.serve_port,
               quiet=args.quiet)


def cmd_doctor(cfg: Config, args) -> None:
    """`pha doctor` — are the local OCR/parse engines installed and usable?

    Works even when no archive is configured: the binary checks are
    machine-level. A model file that declares `engine: tesseract` /
    `engine: liteparse` makes that engine REQUIRED; `--engine <name>` also
    requires one (handy before configuring a collection, to ask "is lit even
    installed?"). Exits 1 when a required engine is missing/broken; `--json`
    prints the machine-readable report.
    """
    from . import doctor
    from . import locks

    declared: dict[str, list[str]] = {}
    servers: dict[str, dict] = {}
    for m_id, m in sorted((cfg.models or {}).items()):
        eng = (m.engine or "").strip().lower()
        if eng in doctor.ENGINES:
            declared.setdefault(eng, []).append(m_id)
        key = locks.stage_key(m)
        if key:
            entry = servers.setdefault(key, {"key": key, "models": []})
            entry["models"].append(m_id)
    ek = locks.embed_key(cfg)
    servers.setdefault(ek, {"key": ek, "models": []})["models"].append("embeddings")
    for entry in servers.values():
        entry["slots"] = cfg.server_slots(entry["key"])
    unconfigured = _archive_unconfigured(cfg)
    require = set(getattr(args, "engine", None) or [])
    # Library health (F4): a done document with no library folder is reported
    # here too. Best-effort — `pha doctor` must still diagnose the engines on a
    # machine whose archive is unset, empty or unreadable.
    library_missing: list[dict] = []
    if not unconfigured:
        try:
            from .ingest import library_missing_documents
            _dconn = db.connect(cfg.db_path, readonly=True)
            try:
                library_missing = library_missing_documents(cfg, _dconn)
            finally:
                _dconn.close()
        except Exception:  # noqa: BLE001 - the engine report is the contract
            library_missing = []
    embed_report: dict = {}
    if not unconfigured:
        # Ask the server how big its window is (best-effort, no model load):
        # that is what `pha reindex` will size chunks against, so the doctor's
        # view must include it rather than repeating the config.
        from . import embed as embed_lib

        probe = _client(cfg, cfg.embed_base_url, 3)
        try:
            server_tokens = probe.embedding_window(cfg.embed_model)
            embed_report = {
                "model": cfg.embed_model,
                "base_url": cfg.embed_base_url,
                "server": cfg.embed_server,
                "source": cfg.embed_source,
                "source_text": EMBED_SOURCE_TEXT.get(cfg.embed_source, cfg.embed_source),
                "context_tokens": cfg.embed_context_tokens,
                "server_tokens": server_tokens,
                "max_chars": embed_lib.max_input_chars(cfg, probe),
                "chunk_chars": embed_lib.chunk_size(cfg, probe),
                "configured_chunk_chars": cfg.chunk_chars,
            }
        finally:
            probe.close()
    report = doctor.diagnose(
        declared=declared,
        require=require,
        archive=None if unconfigured else str(cfg.archive_dir),
        servers=[] if unconfigured else [servers[k] for k in sorted(servers)],
        lock_dir=None if unconfigured else str(locks.lock_dir()),
        library_missing=library_missing,
        embeddings=embed_report,
    )
    if getattr(args, "json", False):
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(doctor.render(report))
    if not report["ok"]:
        sys.exit(1)


def _whatsnew_after_update(old_version: str) -> str:
    """Run the NEW code's `pha whatsnew --since OLD` after an update.

    The running process still holds the old package, so spawn the same
    interpreter in a fresh process; the files on disk are already updated.
    """
    env = utf8_child_env({"PHA_NO_UPDATE_CHECK": "1"})
    proc = run_utf8(
        [sys.executable, "-m", "personal_historical_archive",
         "whatsnew", "--since", old_version],
        env=env,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        return proc.stdout
    return ""


def _skills_after_update(archive_dir: str | None) -> str:
    """Apply the new code's bundled-skill updates and report what was kept.

    Spawned for the same reason as `_whatsnew_after_update`: this process still
    holds the old package, but the skills bundled with the NEW version are
    already on disk. `skills update` refreshes the files the owner never
    touched and reports the ones they edited — the archive's copy of a skill is
    never overwritten against their wishes.
    """
    if not archive_dir:
        return ""  # no configured archive: nothing to seed, and no default to edit
    env = utf8_child_env({"PHA_NO_UPDATE_CHECK": "1", "PHA_ARCHIVE_DIR": archive_dir})
    proc = run_utf8(
        [sys.executable, "-m", "personal_historical_archive",
         "skills", "update", "--json"],
        env=env,
    )
    if proc.returncode != 0:
        return ""
    try:
        report = json.loads(proc.stdout or "{}")
    except ValueError:
        return ""
    if not isinstance(report, dict):
        return ""
    updated = (len(report.get("created") or []) + len(report.get("stamped") or [])
               + len(report.get("updated") or []))
    replaced = len(report.get("replaced") or [])
    lines = []
    if updated or replaced:
        bits = []
        if updated:
            bits.append(f"{updated} updated")
        if replaced:
            bits.append(f"{replaced} replaced")
        lines.append("skills in the archive: " + ", ".join(bits))
    kept = [p for p in (report.get("kept") or []) if p != "README.md"]
    if kept:
        lines.append(
            f"! {len(kept)} bundled skill file(s) were edited in this archive and "
            f"were kept as they are:")
        for path in kept:
            lines.append(f"    skills/{path}")
        lines.append(
            "  `pha skills status` to review; `pha skills update --replace` to take "
            "pha's version (your copy is backed up under .pha/skills-backup/ first).")
    return "\n".join(lines)


def cmd_update(cfg: Config, args) -> None:
    """`pha update` — check GitHub for a newer pha and install it.

    `pha update --check` only compares versions and reports; `pha update` (or
    `--yes`) applies the update. Editable-from-git installs are fast-forwarded
    in place; wheel installs are reinstalled from the repository.
    """
    from .update import UpdateError, check, current_version, install_update

    try:
        info = check(cfg.root, cfg.update_repo, cfg.update_branch, timeout=cfg.update_timeout)
    except Exception as e:  # noqa: BLE001 - report a network/parse failure cleanly
        print(f"could not check for updates: {e}", file=sys.stderr)
        print(f"  current version: {current_version()}", file=sys.stderr)
        sys.exit(2)

    print(f"current version: {info['current']}")
    print(f"latest version : {info['latest']}  ({info['remote_source']})")
    if not info["update_available"]:
        print("pha is up to date.")
        return
    print(f"a newer version of pha is available ({info['current']} -> {info['latest']}).")
    if args.check:
        print("not installing (--check only).")
        return
    if not args.yes:
        try:
            ans = input("install now? [y/N]: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            ans = ""
        if ans not in ("y", "yes"):
            print("not installing.")
            return
    old_version = current_version()
    try:
        msg = install_update(cfg.update_repo, cfg.update_branch)
    except UpdateError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    except subprocess.CalledProcessError as e:
        print("error: update command failed", file=sys.stderr)
        print(e.stderr or e.stdout or e, file=sys.stderr)
        sys.exit(2)
    print(msg)
    if not getattr(args, "no_notes", False):
        try:
            notes = _whatsnew_after_update(old_version)
        except Exception:  # noqa: BLE001 - notes must never fail the update
            notes = ""
        if notes:
            print()
            print(notes.rstrip())
        else:
            print(f"run `pha whatsnew --since {old_version}` to see what changed.")
    archive_dir = None
    if getattr(cfg, "archive_source_kind", "default") != "default" or cfg.db_path.exists():
        archive_dir = str(cfg.archive_dir)
    project_root = str(cfg.root) if (cfg.root / "config.yaml").is_file() else None
    try:
        from .view import install_after_tool_update
        view_msg = install_after_tool_update(archive_dir=archive_dir, project_root=project_root)
    except Exception as e:  # noqa: BLE001 - the tool update already succeeded
        print(f"warning: pha was updated, but the PHA view plugin was not: {e}", file=sys.stderr)
    else:
        if view_msg:
            print(view_msg)
    # Bring the archive's bundled skills up to date with the version just
    # installed, and say plainly which ones the owner edited (those are kept).
    try:
        skills_msg = _skills_after_update(archive_dir)
    except Exception:  # noqa: BLE001 - the tool update already succeeded
        skills_msg = ""
    if skills_msg:
        print()
        print(skills_msg)
    print()
    print("restart pha to use the new version.")
    print("On the next pha command the agent docs (AGENTS.md / README.md) in your "
          "archive are refreshed if they are outdated.")


def cmd_view(cfg: Config, args) -> None:
    """`pha view` — inspect or install the PHA view plugin (dsh-pha).

    The plugin is a separate npm package that lives inside this repository.  A
    running DeepSeek Harness host loads it once at startup, so any install or
    update ends by asking the caller to restart DSH.
    """
    from .config import source_checkout_root
    from .view import ViewError, dsh_home, install, status

    home = dsh_home()
    if getattr(args, "view_cmd", "install") == "status":
        report = status(profile=getattr(args, "profile", None), home=home)
        if getattr(args, "json", False):
            print(json.dumps(report, ensure_ascii=False, indent=2))
            return
        print("PHA view plugin")
        print(f"  version: {report.get('version') or '(unknown)'}")
        print(f"  payload: {report.get('payload') or '(missing)'}")
        print(f"  DSH home: {report.get('home')}")
        if report.get("error"):
            print(f"  error: {report['error']}")
        profiles = report.get("profiles") or []
        if not profiles:
            print("  profiles: (none found)")
            return
        for entry in profiles:
            state = "linked" if entry.get("linked") else "not linked"
            row = "row" if entry.get("row_present") else "no row"
            print(f"  profile {entry['profile']}: {state}, {row}")
            if entry.get("projectRoot"):
                print(f"    projectRoot: {entry['projectRoot']}")
            if entry.get("archiveDir"):
                print(f"    archiveDir: {entry['archiveDir']}")
        return

    archive_dir = getattr(args, "archive_dir", None)
    if not archive_dir:
        if getattr(cfg, "archive_source_kind", "default") != "default" or cfg.db_path.exists():
            archive_dir = str(cfg.archive_dir)
    project_root = getattr(args, "project_root", None)
    if not project_root:
        root = source_checkout_root()
        if root is None and (cfg.root / "config.yaml").is_file():
            root = cfg.root
        if root is not None:
            project_root = str(root)
    try:
        report = install(
            profile=getattr(args, "profile", None),
            all_profiles=bool(getattr(args, "all_profiles", False)),
            project_root=project_root,
            archive_dir=archive_dir,
            home=home,
        )
    except (ViewError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        sys.exit(2)
    if getattr(args, "json", False):
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    if report.get("skipped"):
        print(report["skipped"])
        return
    print(f"PHA view plugin {report.get('version') or '(unknown)'} installed from {report.get('payload')}")
    for entry in report.get("profiles", []):
        note = " (row updated)" if entry.get("row_updated") else ""
        print(f"  profile {entry['profile']}: {entry['path']}{note}")
    for warning in report.get("warnings") or []:
        print(f"warning: {warning}", file=sys.stderr)
    if report.get("restart_required"):
        print("restart the DSH host to load the updated plugin.")


def cmd_whatsnew(cfg: Config, args) -> None:
    """`pha whatsnew` - packaged release notes for this or another version."""
    from .release_notes import (
        ReleaseNotesError,
        as_json,
        load_changelog,
        render,
        select_releases,
    )

    try:
        data = load_changelog()
        versions = select_releases(
            data,
            version=getattr(args, "version", None),
            since=getattr(args, "since", None),
            all_releases=bool(getattr(args, "all_releases", False)),
        )
    except ReleaseNotesError as e:
        print(f"error: {e}", file=sys.stderr)
        sys.exit(2)
    if getattr(args, "json", False):
        print(json.dumps(as_json(data, versions), ensure_ascii=False, indent=2))
        return
    print(render(data, versions))


def cmd_version(cfg: Config, args) -> None:
    """`pha version` — which pha is this, and where did it come from?

    Read-only and archive-independent by design: it answers "which pha am I
    actually running?" BEFORE anything else runs, because the version number
    alone is ambiguous on a machine with more than one install — a `uv tool`
    shim and an editable checkout both put a `pha` on PATH, and the same
    archive can be driven by either. The install kind and source checkout say
    which one this is.

    Writes nothing of its own — no DB, no `ensure_dirs`, no `pha-location.md` —
    and works before an archive is configured, like `pha help`; it is dispatched
    before the fresh-install guard and the daily self-update notice. (Like every
    command it still goes through `Config.load()`, which seeds the sample
    definitions into the resolved project tree — the separate, already-reported
    defect in `enhancements/pha-archive-pointer-loss-bug-report.md`.) `--short`
    prints just the number for scripts; `--json` the same facts for agents. For
    the ARCHIVE's paths use `pha info`; for a newer release, `pha update --check`.
    """
    from . import __version__
    from .location import build_location

    # Best-effort: discovery must never stop the version from printing.
    try:
        loc = build_location(cfg)["pha"]
        command, python = loc["command"], loc["python"]
        kind, source = loc["install_kind"], loc["source_checkout"]
    except Exception:  # noqa: BLE001 - a version command always answers
        command, python, kind, source = None, sys.executable, None, None
    info = {
        "version": __version__,
        "command": command or f"{python} -m personal_historical_archive",
        "python": python,
        "install_kind": kind,
        "source_checkout": source,
        "archive_configured": not _archive_unconfigured(cfg),
    }
    if getattr(args, "json", False):
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return
    if getattr(args, "short", False):
        print(__version__)
        return
    print(f"pha {__version__}")
    print(f"  command:  {info['command']}")
    print(f"  python:   {info['python']}")
    if kind:
        print(f"  install:  {kind}")
    if source:
        print(f"  source:   {source}")


_HELP_DOCS: dict[str, tuple[str, str]] = {
    "readme": ("README.md", "main manual: pipeline, commands, configuration, quickstart"),
    "pipeline": ("PIPELINE.md", "plain-language guide to the scan → edit → encode pipeline"),
    "mcp": ("MCP_CLIENTS.md", "connecting an AI agent to the archive (MCP `pha_*` tools)"),
    "historians": ("HISTORIANS_README.md", "step-by-step, non-technical guide for historians"),
    "agents": ("AGENTS.md", "conventions for AI agents operating this archive"),
    "multi-computer": ("MULTI_COMPUTER.md", "running pha across two computers: models here, archive there"),
    "harness": ("HARNESS_INTRODUCTION.md",
               "getting DeepSeek Harness (the agent runtime) and an API key"),
    "view": ("DSH_PLUGIN.md",
             "the PHA view in DeepSeek Harness: what it gives you, and how to install it"),
}
# The order `pha help` lists them in.
_HELP_TOPICS = ("readme", "pipeline", "mcp", "historians", "agents", "multi-computer",
                "harness", "view")


def _help_doc_path(name: str, cfg: Config) -> tuple[Path, str | None]:
    """Where a help topic's file actually is, and which copy it is.

    Three places hold these documents, in the order an owner wants them:

    1. **the archive** (`<archive_dir>/<name>`) — `README.md`, `AGENTS.md` and
       `PIPELINE.md` are seeded into every archive and refreshed, so an archive
       carries the version that matches the pha that made it, and the owner's
       own copy is the one to read;
    2. **the project directory** (`<root>/<name>`) — a source checkout, where
       these files are authored;
    3. **the installed package** — a wheel has no checkout, so the build
       force-includes these documents under the package
       (`importlib.resources`); without this, `pha help mcp` in a
       `uv tool install` printed a path that did not exist.

    Returns `(path, source)`, where `source` is None when the file is in none of
    the three — in which case `path` is where it would be expected, so the
    caller can say so instead of printing a plausible lie.
    """
    candidates = [
        (Path(cfg.archive_dir) / name, "your archive"),
        (Path(cfg.root) / name, "the pha project directory"),
    ]
    for path, source in candidates:
        try:
            if path.is_file():
                return path, source
        except OSError:
            pass
    try:
        from importlib.resources import files as _resource_files

        resource = _resource_files(__package__).joinpath(name)
        if resource.is_file():
            return Path(str(resource)), "the installed pha package"
    except (ModuleNotFoundError, TypeError, FileNotFoundError, OSError):
        pass
    return Path(cfg.root) / name, None


def cmd_help(cfg: Config, args) -> None:
    """`pha help [topic]` — orientation and pointers to the instruction files.

    Works for both humans and agents; runs even when no archive is configured.
    """
    docs = _HELP_DOCS
    topic = getattr(args, "topic", None)
    if topic:
        topic = topic.strip().lower().replace("-", "")
        match = next((k for k in docs if k.replace("-", "") == topic), None)
        if not match:
            print(f"unknown help topic: {args.topic}", file=sys.stderr)
            print(f"known topics: {', '.join(_HELP_TOPICS)}", file=sys.stderr)
            return
        name, what = docs[match]
        path, source = _help_doc_path(name, cfg)
        print(f"pha — {name} ({what})")
        print(f"  path: {path}")
        if source:
            print(f"  copy: {source}")
            print("  open this file for the full instructions.")
        else:
            print("  this file is not present in this installation; that path is "
                  "where pha expects it.", file=sys.stderr)
            print("  `pha update` restores the documentation an install ships.")
        return

    print("pha — Personal Historical Archive (local archive of historical documents)")
    print()
    print("USAGE")
    print("  pha <command> [options]       # `pha --help` lists every command")
    print()
    print("COMMON COMMANDS")
    print("  pha status                    per-collection tree of what is ingested, new, pending")
    print("  pha inbox [--move|--dry-run]  list / move documents parked on hold in the inbox")
    print("  pha scan                      extract + index new/changed files in dropbox")
    print('  pha search "query"            search the extracted text')
    print("  pha set archive-dir <path>    point pha at an archive")
    print("  pha list/use/rm archive-dir   manage registered archives")
    print("  pha init-archive <path>       create a new archive")
    print("  pha mcp                       run the MCP server (stdio)")
    print("  pha bundle <collections...>   export collections for another archive (no re-scan there)")
    print("  pha unbundle <bundle>         import a bundle into THIS archive (no re-scan/edit)")
    print("  pha handoff out|in|back|fetch lend a document to another machine, take the work back")
    print("  pha handoff status            what is out on hand-over; `cancel <id>` releases it")
    print("  pha test [target] [--pages N] [--random]  test a config on a sample; --show/--list/--clean manage reports")
    print("  pha update                    update pha and the PHA view plugin")
    print("  pha view install|status       manage the PHA view plugin in DSH profiles")
    print("  pha version [--short|--json]  which pha is this, and where it is installed")
    print("  pha whatsnew [VERSION]        what changed in this release (--since/--json)")
    print("  pha help <topic>              details on " + "|".join(_HELP_TOPICS))
    print()
    print("FIRST-TIME SETUP")
    print("  If no archive is configured, pha asks where it is: point at an")
    print("  existing archive or create a new one under ~/pha-home")
    print("  (Windows: %USERPROFILE%\\pha-home).")
    print()
    print("DOCUMENTATION — read these for full instructions")
    for key in _HELP_TOPICS:
        name, what = docs[key]
        path, source = _help_doc_path(name, cfg)
        where = "" if source is None else f"  [{source}]"
        print(f"  {name:<22} {what}{where}")
    print()
    print("  Each file is read from your archive, the pha project directory, or the")
    print("  installed pha package — whichever has it (`pha help <topic>` prints the")
    print("  exact path and which copy it is).")
    print("  For agents: an archive created with `pha init-archive` also has its")
    print("  own README.md + AGENTS.md inside it describing that archive.")


# --------------------------------------------------------------------------- fresh-install handling
#
# When `pha` is freshly installed (e.g. a global `uv tool install`) no archive
# is configured yet. Without a guard the CLI silently operates on the empty
# default archive (the project root's ./archive.db) and agents see "documents:
# none" and then guess. Instead, detect that state and ask the user/agent to
# point at an existing archive or create a new one under $HOME/pha-home.

def _archive_explicitly_set(cfg: Config) -> bool:
    """True if the archive was resolved from a real pointer (env / legacy .env /
    project config.yaml / the per-user settings), as opposed to the default
    project root.

    Delegates to Config, where the resolution is recorded, so this cannot drift
    from the resolution it describes — and so an EMPTY value counts as no
    pointer (D5).
    """
    return cfg.archive_explicitly_set()


def _archive_unconfigured(cfg: Config) -> bool:
    """A real archive is absent: no explicit archive_dir and the default
    archive holds no documents (DB missing or empty). Delegates to Config."""
    return cfg.archive_unconfigured()


def _prospective_archive(cfg: Config) -> Path | None:
    """Another pha archive sitting where the user probably expected this one.

    Heuristic, and deliberately conservative: look only in the CWD's parents
    for an `archive.db`, and ignore the directory we already resolved to. A
    single `stat` per level, and the walk stops at `$HOME`, so this is cheap
    enough to run on every command.
    """
    try:
        cur = Path.cwd().resolve()
    except OSError:
        return None
    home = Path(os.path.expanduser("~"))
    resolved = cfg.archive_dir.resolve()
    for d in [cur, *cur.parents]:
        if d == resolved:
            return None  # we are already looking at it
        if (d / "archive.db").exists():
            return d
        if d == home:
            break
    return None


def _archive_is_empty(cfg: Config) -> bool:
    """Does the resolved archive hold no documents (or have no DB yet)?"""
    dbp = cfg.db_path
    if not dbp.exists():
        return True
    import sqlite3
    try:
        conn = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True)
        try:
            return conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0] == 0
        finally:
            conn.close()
    except Exception:  # noqa: BLE001 - an unreadable DB is not our problem here
        return False


# HOW the archive was resolved, in two spellings of the same fact: the prose
# `pha info` reports as `archive_source` (long-standing wording — callers and
# tests read it), and the phrasing the one-line resolved-archive notice uses.
# Both are keyed by `Config.archive_source_kind`, which `Config.load` sets.
_ARCHIVE_SOURCE_TEXT = {
    "env": "PHA_ARCHIVE_DIR environment variable",
    "dotenv": "PHA_ARCHIVE_DIR in .env (legacy)",
    "config": "paths.archive_dir in config.yaml",
    "user": "paths.archive_dir in the per-user settings (pha set archive-dir --user)",
    "default": "default (project root)",
}
_RESOLVED_SOURCE_TEXT = {
    "env": "from PHA_ARCHIVE_DIR in the environment",
    "dotenv": "from the legacy PHA_ARCHIVE_DIR line in .env",
    "config": "from paths.archive_dir in config.yaml",
    "default": ("the default (no archive configured) — "
                "`pha set archive-dir <path>` to choose one"),
}


def _resolve_archive_dir_line(cfg: Config) -> str:
    """One line naming the archive in use, and how it was chosen.

    Reads the source `Config.load` recorded (`archive_source_kind`) rather than
    re-deriving it: this line, `pha info` and the fresh-install guard each used
    to parse the same three files independently, and an empty `.env` value made
    them disagree with what was actually used (D3/D5).
    """
    how = _RESOLVED_SOURCE_TEXT.get(
        cfg.archive_source_kind, _RESOLVED_SOURCE_TEXT["default"])
    return f"archive: {cfg.archive_dir}   ({how})"


def _dotenv_archive_dir(cfg: Config) -> str | None:
    """The legacy PHA_ARCHIVE_DIR value in .env, as an absolute string.

    An EMPTY line is not a configuration (D5): it returns None, the same as no
    line at all, so callers cannot mistake an accident for a pointer.
    """
    envp = cfg.root / ".env"
    if not envp.exists():
        return None
    try:
        for line in envp.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith("PHA_ARCHIVE_DIR="):
                raw = line.split("=", 1)[1].strip().strip('"').strip("'")
                if not raw:
                    return None
                return str((cfg.root / raw).resolve()) if not os.path.isabs(raw) else raw
    except OSError:
        return None
    return None


def _warn_resolved_archive(cfg: Config) -> None:
    """Say which archive we resolved, when that is worth saying.

    Two cases, both silent until now:

    - no archive is configured (fallback to the project root / CWD): the user
      is told where it landed, because an empty archive is a VALID archive and
      a wrong one therefore fails silently;
    - an archive IS configured, but it holds no documents while another
      `archive.db` sits in a parent directory — the shape of a stale `.env`
      pointing at the wrong place.

    Printed to stderr (never stdout: `--json` output and piping must stay
    clean) and only for commands that actually work on the archive.
    """
    if not _archive_explicitly_set(cfg):
        print(_resolve_archive_dir_line(cfg), file=sys.stderr)
        return
    if not _archive_is_empty(cfg):
        return
    other = _prospective_archive(cfg)
    if other is not None:
        print(
            f"warning: the configured archive {cfg.archive_dir} has no documents, "
            f"but {other} has an archive.db — is this the archive you meant? "
            f"Check with `pha info`.",
            file=sys.stderr,
        )


def _create_and_set(cfg: Config, path: Path) -> None:
    """Create a new archive at `path` and point pha at it (paths.archive_dir)."""
    from .archive_init import init_archive
    try:
        p = init_archive(str(path), project_root=cfg.root)
    except (FileExistsError, NotADirectoryError) as e:
        print(f"error: {e}", file=sys.stderr)
        return
    _set_archive_dir_smart(cfg, str(p))
    print(f"created and pointed pha at {p}")


def _prompt_archive_setup(cfg: Config) -> bool:
    """Handle a fresh install. Returns True if the archive was configured and
    the caller must reload Config; returns False if the user declined / we are
    non-interactive and should stop."""
    from pathlib import Path
    home_pha = Path(os.path.expanduser("~")) / "pha-home"
    print("No pha archive is configured or found.", file=sys.stderr)
    print("pha keeps everything (documents, model definitions, generated", file=sys.stderr)
    print("output) in one 'archive directory'. You can:", file=sys.stderr)
    print(f"  1. point pha at an EXISTING archive:  pha set archive-dir <path>", file=sys.stderr)
    print(f"  2. create a NEW archive here:        {home_pha}", file=sys.stderr)
    if sys.stdin.isatty():
        try:
            ans = input("\n[1] existing, [2] create new (default), [q] quit: ").strip().lower()
        except (EOFError, KeyboardInterrupt):
            ans = ""
        if ans == "1":
            _set_archive_dir_smart(cfg, None)
            return True
        if ans in ("", "2"):
            _create_and_set(cfg, home_pha)
            return True
        return False  # quit
    # non-interactive (an agent / cron): don't block on stdin; instruct + stop.
    print(file=sys.stderr)
    print("Set one of these, then re-run your command:", file=sys.stderr)
    print(f"  pha set archive-dir <path>                                       # existing archive", file=sys.stderr)
    print(f"  pha init-archive ~/pha-home && pha set archive-dir ~/pha-home     # new archive", file=sys.stderr)
    return False


# --------------------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> None:
    harden_stdio()
    cfg = Config.load()

    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if len(raw_argv) >= 2 and raw_argv[0] in ("rm", "remove") and raw_argv[1] == "archive-dir":
        rest = raw_argv[2:]
        path = next((arg for arg in rest if not arg.startswith("-")), None)
        if not path:
            print("usage: pha rm archive-dir PATH [--force]", file=sys.stderr)
            sys.exit(2)
        rc = _archive_dir_remove(cfg, path, force=("--force" in rest))
        sys.exit(rc)

    parser = argparse.ArgumentParser(
        prog="pha",
        description="Personal Historical Archive (pha): drop folder -> VLM extraction -> index -> MCP search.",
    )
    # The conventional spelling of the `version` command, for scripts and habit.
    from . import __version__ as _version

    parser.add_argument("--version", action="version", version=f"pha {_version}",
                        help="print the pha version and exit (same as `pha version --short`)")
    sub = parser.add_subparsers(dest="cmd")
    # `cmd` is optional so a bare `pha` prints help instead of a terse error.

    s = sub.add_parser("scan", help="extract + index new/changed files in the dropbox")
    s.add_argument("--watch", action="store_true", help="keep watching the dropbox")
    s.add_argument("--debounce", type=int, default=8, help="watch debounce seconds")
    s.add_argument("--prompt", default=None, help="prompt file used for all files")
    s.add_argument("--palaeographer", default=None, help="palaeographer id from config (default: vision.palaeographer)")
    s.add_argument("--path", "--collection", default=None,
                   help="only process this subpath under the dropbox (e.g. "
                        "collections/pfister-notices) instead of the whole dropbox")
    s.add_argument("--reprocess", action="store_true", help="re-extract everything")
    s.add_argument("--include-leased", action="store_true",
                        help="also process documents currently out on a hand-over")
    s.add_argument("--page", action="append", default=None, metavar="N",
                   help="re-read only this page (repeatable, or comma-separated) of "
                        "ONE document: render/transcribe that page alone, with "
                        "--palaeographer/--model authoritative for the run, record "
                        "its provenance and PIN it so a later bulk scan keeps it. "
                        "Implies re-extraction for those pages. Combine with --path "
                        "naming the document.")
    s.add_argument("--model", default=None,
                   help="model interface id for the PALAEOGRAPHER stage on this run "
                        "(with --page/--palaeographer); pairs with the document's "
                        "rules unless --palaeographer also given")
    s.add_argument("--dry-run", action="store_true",
                   help="with --page: print what would be re-read (current pair, pin, "
                        "human-review refusal) and make no model call")
    s.add_argument("--unpin", action="store_true",
                   help="with --path/--page: clear the pin without re-reading — the "
                        "text is kept and a later scan may re-read those pages")
    s.add_argument("--no-pin", action="store_true",
                   help="with --page: record provenance but do NOT pin (a later bulk "
                        "scan may overwrite the reading)")
    s.add_argument("--index", action="store_true",
                   help="embed even a document received here for a hand-over — by "
                        "default the owner embeds it on `handoff fetch` (no duplicate work)")
    _add_wait_args(s)
    s.set_defaults(fn=cmd_scan)

    q = sub.add_parser("search", help="search the extracted text and the notes")
    q.add_argument("query", nargs="?", default="")
    q.add_argument("--mode", choices=["hybrid", "keyword", "semantic"], default=None)
    q.add_argument("--limit", type=int, default=None)
    q.add_argument("--collection", default=None,
                   help="restrict to a collection/dir, e.g. 'documents', 'COLX' or 'collections/COLX'")
    q.add_argument("--source", choices=["pages", "records", "notes", "all"], default="all",
                   help="search page chunks, structured encoder records, the archive's "
                        "notes (its memory of earlier conclusions), or all of them "
                        "(default: all)")
    q.add_argument("--encoder", default=None,
                   help="with --source records/all, restrict to one encoder id")
    q.add_argument("--record-kind", default=None, metavar="KIND",
                   help="with --source records/all, restrict to one record kind "
                        "(e.g. letter, person)")
    q.add_argument("--field", "--where", dest="field_filters", action="append",
                   default=None, metavar="NAME=VALUE",
                   help="with --source records/all, require an exact record field "
                        "value (repeatable, e.g. --field from=Xavier)")
    q.add_argument("--ignore-case", "--case-insensitive", dest="ignore_case",
                   action="store_true",
                   help="match --field values case-insensitively (ASCII, SQLite NOCASE)")
    q.add_argument("--force", "--allow-embed", dest="force", action="store_true",
                   help="embed the query even while a scan/edit/reindex is using the "
                        "embedding server (loads the embed model there — it may evict "
                        "the running job's model)")
    q.add_argument("--json", action="store_true")
    q.set_defaults(fn=cmd_search)

    nt = sub.add_parser(
        "notes",
        help="the notes/ folder as searchable memory of earlier conclusions")
    nsub = nt.add_subparsers(dest="notes_cmd")
    nl = nsub.add_parser("list", help="list the indexed notes (the default)")
    nl.add_argument("--json", action="store_true")
    nl.set_defaults(fn=cmd_notes)
    ni = nsub.add_parser("index", help="index notes/ for search (incremental)")
    ni.add_argument("names", nargs="*", metavar="NAME",
                    help="only these notes (file stem, without .md); default: every "
                         "note that was added or changed — use this after writing one")
    ni.add_argument("--force", action="store_true",
                    help="re-index and re-embed every note")
    ni.add_argument("--json", action="store_true")
    ni.set_defaults(fn=cmd_notes)
    ns = nsub.add_parser("show", help="print one note in full")
    ns.add_argument("name")
    ns.set_defaults(fn=cmd_notes)
    nt.set_defaults(fn=cmd_notes)

    sk = sub.add_parser(
        "skills",
        help="the skills pha ships into this archive: what is current, outdated or edited here")
    ssub = sk.add_subparsers(dest="skills_cmd")
    skst = ssub.add_parser("status", help="show bundled-skill state (the default)")
    skst.add_argument("--json", action="store_true")
    skst.set_defaults(fn=cmd_skills)
    skup = ssub.add_parser("update", help="update the bundled skills you have not edited")
    skup.add_argument("--replace", action="store_true",
                      help="also take pha's version of the files edited here "
                           "(the local version is backed up under .pha/skills-backup/)")
    skup.add_argument("skill", nargs="*", metavar="SKILL",
                      help="with --replace, only these skills or files "
                           "(e.g. `pha skills update --replace pha-search-context`; "
                           "default: every edited file)")
    skup.add_argument("--json", action="store_true")
    skup.set_defaults(fn=cmd_skills)
    sk.set_defaults(fn=cmd_skills)

    st = sub.add_parser("status", help="archive summary")
    st.add_argument("--json", action="store_true",
                    help="structured output for agents and the view")
    st.set_defaults(fn=cmd_status)

    inf = sub.add_parser(
        "info",
        help="print the archive's resolved paths (fast, read-only: no DB, no engine probing)")
    inf.add_argument("--json", action="store_true", help="structured output")
    inf.set_defaults(fn=cmd_info)

    ver = sub.add_parser(
        "version",
        help="print the pha version and the install it came from "
             "(read-only; works before an archive is configured)")
    ver.add_argument("--short", action="store_true",
                     help="print only the version number (for scripts)")
    ver.add_argument("--json", action="store_true", help="structured output")
    ver.set_defaults(fn=cmd_version)

    wn = sub.add_parser("whatsnew", help="show packaged release notes")
    wn.add_argument("version", nargs="?", default=None,
                    help="one release version; default: the installed version")
    wn.add_argument("--since", default=None,
                    help="show every packaged release newer than this version")
    wn.add_argument("--all", dest="all_releases", action="store_true",
                    help="show every packaged release, newest last")
    wn.add_argument("--json", action="store_true", help="structured output")
    wn.set_defaults(fn=cmd_whatsnew)

    ib = sub.add_parser("inbox", help="list documents on hold, or move them into the dropbox")
    ib.add_argument("path", nargs="?", default=None,
                    help="a file or folder inside the inbox (relative); default: the whole inbox")
    ib.add_argument("--move", action="store_true",
                    help="move held documents into the dropbox (then `pha scan`)")
    ib.add_argument("--dry-run", action="store_true",
                    help="show what --move would do without moving anything")
    ib.add_argument("--json", action="store_true", help="structured output for agents and the view")
    ib.set_defaults(fn=cmd_inbox)

    pg = sub.add_parser("page", help="print the full transcription of one page")
    pg.add_argument("doc", help="document id (number) or a filename substring")
    pg.add_argument("page", type=int, help="page number")
    pg.add_argument("--edited", action="store_true",
                    help="show the edited variant (translated/modernized) instead of the raw reading")
    pg.add_argument("--editor", default=None, help="editor id when --edited (default: the document's editor)")
    pg.add_argument("--json", action="store_true",
                    help="structured output for agents (includes `encoded`, the "
                         "records that start on this page, and nav/address fields)")
    pg.set_defaults(fn=cmd_page)

    rr = sub.add_parser(
        "records",
        help="list the structured records produced by encoders (no search, no model)")
    rr.add_argument("--doc", type=int, default=None, metavar="N",
                    help="only records of document #N (see `pha status`)")
    rr.add_argument("--encoder", default=None,
                    help="only records produced by this encoder id")
    rr.add_argument("--kind", "--record-kind", dest="record_kind", default=None,
                    metavar="KIND",
                    help="only records of this kind (e.g. letter, person)")
    rr.add_argument("--collection", default=None,
                    help="restrict to a collection/dir, e.g. 'COLX' or 'collections/COLX'")
    rr.add_argument("--field", "--where", dest="field_filters", action="append",
                    default=None, metavar="NAME=VALUE",
                    help="require an exact record field value (repeatable, e.g. --field year=1557)")
    rr.add_argument("--ignore-case", "--case-insensitive", dest="ignore_case",
                    action="store_true",
                    help="match --field values case-insensitively (ASCII, SQLite NOCASE)")
    rr.add_argument("--limit", type=int, default=20,
                    help="max records to show (default 20; capped at 1000)")
    rr.add_argument("--offset", type=int, default=0,
                    help="skip the first N matching records (pagination)")
    rr.add_argument("--page", type=int, default=None, metavar="P",
                    help="only records that START on page P (for the page reader)")
    rr.add_argument("--json", action="store_true",
                    help="structured output for agents and the view")
    rr.set_defaults(fn=cmd_records)

    ct = sub.add_parser(
        "cite",
        help="print a durable citation for one page (stable slug + the exact FILLED variant)")
    ct.add_argument("doc", help="document id (number) or a filename substring")
    ct.add_argument("page", type=int, help="page number")
    ct.add_argument("--edited", action="store_true",
                    help="cite the edited variant (default: the raw transcription)")
    ct.add_argument("--editor", default=None,
                    help="editor id to disambiguate when several edited variants are filled")
    ct.add_argument("--palaeographer", default=None,
                    help="palaeographer id to disambiguate when several transcriptions are filled")
    ct.add_argument("--json", action="store_true", help="structured output for agents/note generators")
    ct.set_defaults(fn=cmd_cite)

    bb = sub.add_parser(
        "bib",
        help="bibliographic references: coverage, one document's reference, or problems")
    bb.add_argument("doc", nargs="?", default=None,
                    help="document id or filename substring (omit for a coverage report)")
    bb.add_argument("--check", action="store_true",
                    help="report only sidecars that are broken, empty or duplicated")
    bb.add_argument("--to-json", action="store_true",
                    help="print the reference as an editable JSON sidecar (a Zotero MODS import "
                         "does not have to be hand-edited as XML)")
    bb.add_argument("--to-bibtex", action="store_true",
                    help="print the reference as a BibTeX entry — the format an agent can draft "
                         "from a scan with no Zotero, and a human can still edit")
    bb.add_argument("--write", action="store_true",
                    help="with --to-json/--to-bibtex: write the sidecar beside the document")
    bb.add_argument("--keep-others", action="store_true",
                    help="with --write: keep sidecars in other formats (JSON would win the lookup)")
    bb.add_argument("--origin", default=None,
                    help="with --to-bibtex: the provenance to record, e.g. "
                         "agent-drafted-unverified for a reference drafted from a scan")
    bb.add_argument("--qualified", action="store_true",
                    help="with --to-json: emit Dublin Core JSON-LD (dcterms:/pha: keys) "
                         "instead of plain readable keys, for handing to another tool")
    bb.add_argument("--json", action="store_true", help="structured output for agents")
    bb.set_defaults(fn=cmd_bib)

    op = sub.add_parser(
        "open",
        help="open an archive page, markdown file, or a document's original PDF/image folder "
             "in the OS-default app")
    op.add_argument("doc", help="document id or filename substring, or a path inside the "
                                "archive (with --source: any file or directory of page images)")
    op.add_argument("page", type=int, nargs="?", default=None,
                    help="page number — omit to treat <doc> as a file path instead")
    op.add_argument("--edited", action="store_true",
                    help="open the edited variant instead of the raw reading")
    op.add_argument("--editor", default=None,
                    help="editor id when --edited (default: the document's editor)")
    op.add_argument("--source", action="store_true",
                    help="open the document itself — its PDF, image, or directory of page "
                         "images — instead of a library page")
    op.set_defaults(fn=cmd_open)

    pd = sub.add_parser(
        "pending",
        help="list library page files edited but not yet imported into the DB (DB out of sync with the library)")
    pd.add_argument("--doc", type=int, default=None, help="limit to one document id")
    pd.add_argument("--json", action="store_true", help="structured output for agents")
    pd.set_defaults(fn=cmd_pending)

    cf = sub.add_parser(
        "config",
        help="show how a document/collection is processed (pha.yaml), generating it from the legacy selection files when needed")
    cf.add_argument("--doc", default=None, help="document id (number) or a filename substring")
    cf.add_argument("--path", default=None, help="dropbox-relative path to a document or collection dir")
    cf.add_argument("--write", action="store_true",
                    help="generate pha.yaml when it is missing or legacy selection files are still present")
    cf.add_argument("--json", action="store_true", help="structured output for the PHA view / agents")
    cf.set_defaults(fn=cmd_config)

    m = sub.add_parser("mcp", help="run the MCP server (stdio or sse)")
    m.add_argument("--transport", choices=["stdio", "sse"], default="stdio")
    m.add_argument("--host", default="127.0.0.1")
    # 8010, not the conventional 8000: other local MCP servers (e.g. Zotero's)
    # and dev servers hold 8000, and `pha mcp` would die at startup with
    # "address already in use". See MCP_CLIENTS.md.
    m.add_argument("--port", type=int, default=8010)
    m.set_defaults(fn=cmd_mcp)

    sv = sub.add_parser(
        "serve",
        help="run the read-only page viewer (stable /doc/<slug>/p<NNN> URLs)")
    sv.add_argument("--host", default=None,
                    help="bind address (default: serve.host from config, else 127.0.0.1; "
                         "0.0.0.0 exposes the archive to the LAN)")
    sv.add_argument("--port", type=int, default=None,
                    help="port (default: serve.port from config, else 8765)")
    sv.add_argument("--quiet", action="store_true", help="suppress per-request logging")
    sv.set_defaults(fn=cmd_serve)

    up = sub.add_parser("update", help="update pha and the PHA view plugin")
    up.add_argument("--check", action="store_true",
                    help="only compare versions and report; do not install")
    up.add_argument("--yes", "-y", action="store_true",
                    help="install without asking for confirmation")
    up.add_argument("--no-notes", action="store_true",
                    help="do not print what changed after updating")
    up.set_defaults(fn=cmd_update)

    vw = sub.add_parser("view", help="install/update the PHA view plugin used by DeepSeek Harness")
    vsub = vw.add_subparsers(dest="view_cmd", required=True)
    vi = vsub.add_parser("install", help="install or update the PHA view plugin in DSH profiles")
    vi.add_argument("--profile", default=None,
                    help="DSH profile name (default: running profile, or profiles that already have the plugin)")
    vi.add_argument("--all-profiles", action="store_true", help="update every DSH profile")
    vi.add_argument("--project-root", default=None, help=argparse.SUPPRESS)
    vi.add_argument("--archive-dir", default=None, help=argparse.SUPPRESS)
    vi.add_argument("--from-update", action="store_true", help=argparse.SUPPRESS)
    vi.add_argument("--json", action="store_true", help="print a JSON report")
    vi.set_defaults(fn=cmd_view)
    vs = vsub.add_parser("status", help="show PHA view plugin status in DSH profiles")
    vs.add_argument("--profile", default=None, help="DSH profile name")
    vs.add_argument("--json", action="store_true", help="print a JSON report")
    vs.set_defaults(fn=cmd_view)

    doc = sub.add_parser("doctor", help="check that local OCR/parse engines (tesseract, liteparse) are installed")
    doc.add_argument("--engine", action="append", choices=sorted(DOCTOR_ENGINES),
                     help="treat this engine as required (repeatable); default: only engines a model file declares")
    doc.add_argument("--json", action="store_true", help="machine-readable output (agents)")
    doc.set_defaults(fn=cmd_doctor)

    h = sub.add_parser("help", help="orientation and pointers to the instruction files")
    h.add_argument("topic", nargs="?", help="readme | pipeline | mcp | historians | agents | multi-computer")
    h.set_defaults(fn=cmd_help)

    r = sub.add_parser("reindex", help="re-embed chunks (incremental; all documents, or a doc/page/path)")
    r.add_argument("--path", "--collection", default=None,
                   help="only reindex the document or collection at this dropbox subpath "
                        "(e.g. collections/COLX or collections/COLX/doc.pdf); default: every document")
    r.add_argument("--doc", action="append", type=int, default=None, metavar="N",
                   help="only reindex document #N (repeatable: --doc 110 --doc 111); "
                        "with --page, exactly one --doc")
    r.add_argument("--page", action="append", type=int, default=None, metavar="P",
                   help="only reindex page P of --doc N (repeatable); the other pages "
                        "keep their chunks and vectors untouched")
    r.add_argument("--source", choices=["pages", "records", "notes", "all"], default="all",
                   help="rebuild page chunks, the record keyword index, the notes "
                        "index, or all of them (default: all)")
    r.add_argument("--force", action="store_true",
                   help="re-embed EVERY chunk even when its text is unchanged "
                        "(default: reuse unchanged chunks and embed only what changed)")
    r.add_argument("--include-leased", action="store_true",
                        help="also process documents currently out on a hand-over")
    _add_wait_args(r)
    r.set_defaults(fn=cmd_reindex)

    e = sub.add_parser(
        "export",
        help="regenerate library page files and records-*.json from the DB")
    e.add_argument("--path", "--collection", default=None,
                   help="only export the document or collection at this dropbox subpath "
                        "(e.g. collections/COLX or collections/COLX/doc.pdf); default: every document")
    e.add_argument("--doc", type=int, default=None, metavar="N",
                   help="only export document #N (see `pha status`)")
    e.set_defaults(fn=cmd_export)

    fl = sub.add_parser("filters", help="list the archive's stage filters (filters/<id>/)")
    fl.add_argument("--json", action="store_true", help="machine-readable output")
    fl.set_defaults(fn=cmd_filters)

    f1 = sub.add_parser("filter", help="run ONE stage filter over text (authoring/testing)")
    f1.add_argument("name", help="filter id (filters/<id>/)")
    f1.add_argument("--input", default=None, help="read text from this file (default: stdin)")
    f1.add_argument("--hook", default="editor.pre",
                    help="which hook's contract to use (default: editor.pre)")
    f1.add_argument("--params", action="append", metavar="K=V",
                    help="override a manifest param (repeatable)")
    f1.add_argument("--ctx", action="append", metavar="K=V",
                    help="add/replace a context key, e.g. page=12 (repeatable)")
    f1.add_argument("--doc", type=int, default=None,
                    help="populate the context from this document id")
    f1.add_argument("--json", action="store_true",
                    help="print the result envelope instead of the bare value")
    f1.set_defaults(fn=cmd_filter)

    rv = sub.add_parser("review", help="import corrections from library .md files into the DB")
    rv.add_argument("--doc", type=int, default=None, help="only review this document id")
    rv.add_argument("--page", type=int, default=None,
                    help="only review this page (with --doc; used by --unset)")
    rv.add_argument("--all", action="store_true",
                    help="import and stamp EVERY library page file, changed or not "
                         "(the deliberate blanket review; off by default)")
    rv.add_argument("--force", action="store_true",
                    help="import even while a scan/edit/reindex is writing library pages "
                         "(or a document is still 'processing') — risks stamping "
                         "machine-written pages as human-reviewed")
    rv.add_argument("--unset", action="store_true",
                    help="clear the reviewed stamp instead of importing, so the pages "
                         "can be re-scanned/re-edited (undoes a review; keeps the text)")
    rv.set_defaults(fn=cmd_review)

    rm = sub.add_parser("rm", aliases=["remove"],
                        help="remove document(s): bin their files and clear the index")
    rm.add_argument("target")
    mode = rm.add_mutually_exclusive_group()
    mode.add_argument("--purge", action="store_true",
                      help="delete the files for good instead of moving them to bin/")
    mode.add_argument("--keep-files", action="store_true",
                      help="clear only the index; leave the dropbox and library files in place")
    rm.add_argument("--all", action="store_true",
                    help="allow one filename substring to remove several documents")
    rm.add_argument("--force", action="store_true",
                    help="proceed despite unimported corrections / a processing document")
    rm.add_argument("--dry-run", action="store_true", help="print the plan; touch nothing")
    rm.add_argument("--json", action="store_true", help="machine-readable output")
    rm.set_defaults(fn=cmd_rm)

    bn = sub.add_parser("bin", help="list / restore / purge documents removed to bin/")
    bsub = bn.add_subparsers(dest="bin_cmd")
    bl = bsub.add_parser("list", help="list the bin batches")
    bl.add_argument("--json", action="store_true")
    bl.set_defaults(fn=cmd_bin)
    br = bsub.add_parser("restore", help="move binned files back to their original locations")
    br.add_argument("target", help="batch stamp, or a document id/filename inside the bin")
    br.add_argument("--doc", type=int, action="append", default=None,
                    help="restore only this document id (repeatable)")
    br.add_argument("--force", action="store_true",
                    help="overwrite a destination that exists again")
    br.add_argument("--dry-run", action="store_true")
    br.add_argument("--json", action="store_true")
    br.set_defaults(fn=cmd_bin)
    bp = bsub.add_parser("purge", help="delete a bin batch (or --doc some of it) for good")
    bp.add_argument("target")
    bp.add_argument("--doc", type=int, action="append", default=None)
    bp.add_argument("--dry-run", action="store_true")
    bp.add_argument("--json", action="store_true")
    bp.set_defaults(fn=cmd_bin)
    bn.set_defaults(bin_cmd="list", json=False, dry_run=False, fn=cmd_bin)

    mvp = sub.add_parser("mv", aliases=["move"],
                         help="move an already-processed document to another dropbox directory")
    mvp.add_argument("target", help="document id, or a filename substring matching exactly one document")
    mvp.add_argument("dest", help="destination directory inside the dropbox (created if missing)")
    mvp.add_argument("--force", action="store_true",
                     help="overwrite an existing destination / move a processing document, "
                          "and accept a changed processing route")
    mvp.add_argument("--carry-config", action="store_true",
                     help="if the destination would process the document differently "
                          "(palaeographer/editor/encoders/render inherited from another "
                          "pha.yaml), pin the current route in a <stem>.pha.yaml beside it "
                          "and carry any encoder definitions it needs")
    mvp.add_argument("--dry-run", action="store_true")
    mvp.add_argument("--json", action="store_true")
    mvp.set_defaults(fn=cmd_mv)

    prn = sub.add_parser("prune", help="remove orphaned render image caches (no registered document)")
    prn.add_argument("--dry-run", action="store_true",
                     help="report what would be removed without deleting")
    prn.add_argument("--library-variants", action="store_true",
                     help="instead of renders: delete a bare `edited-<rules>` folder whose pages "
                          "all survive elsewhere (the database, or its `@<model>` sibling) — a "
                          "folder holding a different reading is reported, never deleted")
    prn.add_argument("--doc", type=int, default=None,
                     help="with --library-variants: sweep only this document id")
    prn.set_defaults(fn=cmd_prune)

    rn = sub.add_parser(
        "render",
        help="render missing page images, or reduce the cache to its reading resolution")
    rn.add_argument("--path", default=None, help="only documents under this dropbox path")
    rn.add_argument("--doc", type=int, default=None, help="only this document id")
    rn.add_argument("--dry-run", action="store_true",
                    help="report what would be rendered/downscaled; write nothing")
    rn.add_argument("--status", action="store_true",
                    help="report the cache by resolution, and the free disk space")
    rn.add_argument("--missing", action="store_true",
                    help="name the finished documents that have no page image at all "
                         "(each rebuilds with --doc N; combine with --status for both)")
    rn.add_argument("--downscale", action="store_true",
                    help="reduce full-resolution page images to the reading dpi "
                         "(render.reading_dpi / extraction.reading_dpi)")
    rn.add_argument("--to", type=int, default=None,
                    help="with --downscale: target dpi (never above the collection's render_dpi)")
    rn.add_argument("--all", action="store_true",
                    help="with --downscale: every document (otherwise give --doc or --path)")
    rn.set_defaults(fn=cmd_render)

    pr = sub.add_parser("prompts", help="show prompt resolution")
    pr.add_argument("file", nargs="?")
    pr.set_defaults(fn=cmd_prompts)

    pa = sub.add_parser("palaeographer", help="show palaeographer resolution for a file")
    pa.add_argument("file", nargs="?")
    pa.set_defaults(fn=cmd_palaeographer)

    ed = sub.add_parser("editor", help="show editor resolution for a file")
    ed.add_argument("file", nargs="?")
    ed.set_defaults(fn=cmd_editor)

    e2 = sub.add_parser("edit", help="run the editor pass (all documents, or only a subpath)")
    e2.add_argument("--path", "--collection", default=None,
                    help="only edit documents under this subpath of the dropbox "
                         "(e.g. collections/COLX); default: every document")
    e2.add_argument("--page", action="append", default=None, metavar="N",
                    help="only edit this page number of each matched document "
                         "(repeatable or comma-separated: --page 12,337) — with "
                         "--editor/--model it re-edits THAT page with the override; "
                         "only the named pages' chunks are re-embedded")
    e2.add_argument("--reprocess", action="store_true", help="re-edit everything matched")
    e2.add_argument("--editor", default=None,
                    help="re-edit ONE page (--page N) with these editor rules "
                         "instead of the document's, and pin it")
    e2.add_argument("--model", default=None,
                    help="re-edit ONE page (--page N) with this model interface "
                         "instead of the document's (pairs with --editor)")
    e2.add_argument("--dry-run", action="store_true",
                    help="with --page: print what would be re-edited, call no model")
    e2.add_argument("--no-pin", action="store_true",
                    help="record the per-page override but do not protect it from "
                         "a later bulk pass")
    e2.add_argument("--unpin", action="store_true",
                    help="release the per-page override pins of one document "
                         "(optionally --page N); the text is kept")
    e2.add_argument("--include-leased", action="store_true",
                        help="also process documents currently out on a hand-over")
    e2.add_argument("--index", action="store_true",
                    help="embed even a document received here for a hand-over — by "
                         "default the owner embeds it on `handoff fetch` (no duplicate work)")
    _add_wait_args(e2)
    e2.set_defaults(fn=cmd_edit)

    en = sub.add_parser("encoder", help="show encoder resolution for a file, or create one")
    en.add_argument("file", nargs="?", help="file to show encoder resolution for")
    en.add_argument("--new", action="store_true",
                    help="interactive wizard: create a new encoder file from samples")
    en.set_defaults(fn=cmd_encoder)

    ec = sub.add_parser("encode", help="run the encoder pass (structured records) over documents with an encoder")
    ec.add_argument("--path", "--collection", dest="path", default=None,
                    help="encode only the document/collection under this dropbox-relative path")
    ec.add_argument("--doc", default=None, metavar="ID",
                    help="encode only this document id (see `pha status` / `pha_documents`)")
    ec.add_argument("--reprocess", action="store_true", help="re-encode even when records are up to date")
    ec.add_argument("--page", action="append", default=None, metavar="N",
                    help="encode ONE page of one document (repeatable/comma list: "
                         "--page 195,196): no entry detection, the record(s) pinned so a "
                         "bulk encode keeps them — with --dry-run this plans it")
    ec.add_argument("--encoder", default=None,
                    help="with --page: the encoder rules id to run (default: the one whose "
                         "declared pages range covers the page)")
    ec.add_argument("--model", default=None,
                    help="with --page: the model interface to run this page with (one run only)")
    ec.add_argument("--no-pin", action="store_true",
                    help="with --page: store the record(s) but do not protect them from a "
                         "later bulk encode")
    ec.add_argument("--unpin", action="store_true",
                    help="release the record pins of one document (optionally --page N); "
                         "the records are kept")
    ec.add_argument("--replace", action="store_true",
                    help="with --page: supersede a record already stored on ANOTHER page "
                         "with the same number (default: refuse and name that page)")
    ec.add_argument("--dry-run", action="store_true",
                    help="plan only: list the documents/encoders that would run (with --page: "
                         "the page/encoder/model/pin plan); no model call, no write")
    ec.add_argument("--include-leased", action="store_true",
                        help="also process documents currently out on a hand-over")
    _add_wait_args(ec)
    ec.set_defaults(fn=cmd_encode)

    tt = sub.add_parser("test", help="test a configuration on a sample of pages (transcription + editing + encoding)")
    tt.add_argument("target", nargs="?",
                    help="document or collection path under the dropbox (required unless --show)")
    tt.add_argument("--pages", "-n", type=int, default=3, help="number of pages to sample (default 3)")
    tt.add_argument("--page", type=int, default=None, metavar="N",
                    help="test exactly page N (not a count; beats --pages) — the "
                         "no-write preview of `pha scan --page N`")
    tt.add_argument("--random", action="store_true", help="sample random pages instead of the first N")
    tt.add_argument("--seed", type=int, default=None, help="random seed (with --random, for reproducibility)")
    tt.add_argument("--palaeographer", default=None, help="override palaeographer rules id")
    tt.add_argument("--editor", default=None, help="override editor rules id (or 'none'/'null'/'passthrough')")
    tt.add_argument("--encoder", default=None, help="override encoder id (collection-local or global)")
    tt.add_argument("--model", default=None, help="override the model interface id for all stages")
    tt.add_argument("--prompt", default=None, help="override the transcription prompt file")
    tt.add_argument("--temperature", type=float, default=None, help="override temperature for all stages")
    tt.add_argument("--max-tokens", type=int, default=None, help="override max_tokens for all stages")
    tt.add_argument("--show", action="store_true",
                    help="re-print the most recent test report without re-running the models")
    tt.add_argument("--list", action="store_true",
                    help="list saved test reports (no models are run)")
    tt.add_argument("--clean", action="store_true",
                    help="delete saved test report scratch dirs (all, or those matching target)")
    tt.add_argument("--dry-run", action="store_true",
                    help="with --clean: report what would be removed without deleting")
    tt.set_defaults(fn=cmd_test)

    bn = sub.add_parser(
        "bench",
        help="benchmark corpora: readings, comparison, reference, verification")
    bnsub = bn.add_subparsers(dest="bench_cmd", required=True)

    binit = bnsub.add_parser("init", help="write bench.yaml for a corpus (infers readers/models)")
    binit.add_argument("path", help="corpus folder (the one holding the reader folders)")
    binit.add_argument("--title", default=None, help="corpus title (default: folder name)")
    binit.add_argument("--palaeographer", default=None,
                       help="transcription rules id shared by the readings")
    binit.add_argument("--force", action="store_true", help="rewrite an existing bench.yaml")
    binit.add_argument("--all-readers", action="store_true",
                       help="include reader folders the comparison does not cover")
    binit.set_defaults(fn=cmd_bench)

    blist = bnsub.add_parser("list", help="list configured corpora under the bench root")
    blist.add_argument("--root", default=None, help="override bench.root")
    blist.add_argument("--json", action="store_true", help="structured output for agents")
    blist.set_defaults(fn=cmd_bench)

    bstat = bnsub.add_parser(
        "status", help="coverage of a corpus: readings, comparison, gold, stale")
    bstat.add_argument("corpus", help="corpus path, or a path suffix under the bench root")
    bstat.add_argument("--all", action="store_true", help="print every page")
    bstat.add_argument("--pages", action="store_true", help="print every page (same as --all)")
    bstat.add_argument("--json", action="store_true", help="structured output for agents")
    bstat.set_defaults(fn=cmd_bench)

    bver = bnsub.add_parser("verify", help="verify comparison + gold skeletons")
    bver.add_argument("corpus")
    bver.add_argument("--readings", type=int, default=None,
                      help="expected number of readings per entry (default: the corpus's readers)")
    bver.add_argument("--require-images", action="store_true",
                      help="fail when the corpus images/ folder or a page image is missing")
    bver.add_argument("--no-gold", action="store_true", help="skip the gold pages")
    bver.set_defaults(fn=cmd_bench)

    bcmp = bnsub.add_parser("compare", help="build comparison/ from the readings")
    bcmp.add_argument("corpus")
    bcmp.add_argument("--profile", choices=["auto", "tabular", "lines"], default="auto",
                      help="tabular rows, positional lines, or auto (default)")
    bcmp.add_argument("--readings", type=int, default=None)
    bcmp.add_argument("--dry-run", action="store_true", help="print what would be written")
    bcmp.set_defaults(fn=cmd_bench)

    bar = bnsub.add_parser(
        "add-reader",
        help="append a reader to bench.yaml and insert its column into the "
             "existing comparison files (does not regenerate them)")
    bar.add_argument("corpus")
    bar.add_argument("--dir", required=True, help="new reader directory name")
    bar.add_argument("--model", required=True, help="model interface id")
    bar.add_argument("--label", default=None, help="display name (default: --dir)")
    bar.add_argument("--access", default=None, help="access note, e.g. 'OpenRouter'")
    bar.add_argument("--rules", default=None, help="palaeographer rules id (provenance)")
    bar.add_argument("--no-run", action="store_true",
                     help="do not run the model; use readings that already exist")
    bar.add_argument("--dry-run", action="store_true", help="print the plan only")
    bar.add_argument("--reference", action="store_true",
                     help="rebuild reference/ from the extended comparisons")
    bar.add_argument("--force-lines", action="store_true",
                     help="allow inserting a column into a non-row-numbered "
                          "(hand-aligned) comparison by line position; check "
                          "every inserted entry")
    bar.set_defaults(fn=cmd_bench)

    bref = bnsub.add_parser("reference", help="build reference/ (slashed merge) from comparison/")
    bref.add_argument("corpus")
    bref.add_argument("--readings", type=int, default=None,
                      help="expected readings per entry; refuses to write on MORE")
    bref.add_argument("--divergent", action="append", default=[], metavar="PAGE",
                      help="keep this page unconsolidated (repeatable)")
    bref.add_argument("--dry-run", action="store_true")
    bref.set_defaults(fn=cmd_bench)

    bprompt = bnsub.add_parser(
        "prompt", help="show the corpus's own palaeographer prompt (or copy one in)")
    bprompt.add_argument("corpus")
    bprompt.add_argument("--from", dest="from_palaeographer", default=None, metavar="ID",
                         help="copy the archive palaeographers/<ID>.md into the corpus "
                              "(replaces the corpus prompt)")
    bprompt.add_argument("--json", action="store_true")
    bprompt.set_defaults(fn=cmd_bench)

    brun = bnsub.add_parser(
        "run", help="produce readings with `pha test` (never writes to the archive)")
    brun.add_argument("corpus")
    brun.add_argument("--pages", default=None,
                      help="comma/space-separated page ids (default: every page in the corpus)")
    brun.add_argument("--readers", default="all",
                      help="all | comma-separated reader dirs")
    brun.add_argument("--force", action="store_true", help="re-read pages that already have a reading")
    brun.add_argument("--dry-run", action="store_true", help="print the plan; run no model")
    brun.add_argument("--max-tokens", type=int, default=32768,
                      help="max_tokens for every reader (reasoning models need room; default 32768)")
    brun.set_defaults(fn=cmd_bench)

    bsc = bnsub.add_parser("score", help="score the readings against the human gold")
    bsc.add_argument("corpus")
    bsc.add_argument("--dry-run", action="store_true", help="report without writing scores/")
    bsc.add_argument("--json", action="store_true", help="print results.json to stdout")
    bsc.set_defaults(fn=cmd_bench)

    bex = bnsub.add_parser("export", help="write a self-contained static site for a corpus")
    bex.add_argument("corpus")
    bex.add_argument("--out", default=None,
                     help="output directory (default: <archive>/exports/bench/<corpus>)")
    bex.add_argument("--no-images", action="store_true", help="text-only export")
    bex.add_argument("--no-score", action="store_true", help="do not compute/embed scores")
    bex.add_argument("--force", action="store_true", help="overwrite a non-empty output directory")
    bex.add_argument("--max-image-px", type=int, default=1600,
                     help="downscale page images to this long edge (0 = copy originals)")
    bex.set_defaults(fn=cmd_bench)

    bserve = bnsub.add_parser(
        "serve", help="run the local workbench: image + readings + gold editor (writes only the gold)")
    bserve.add_argument("--host", default="127.0.0.1",
                        help="bind address (default 127.0.0.1; wider binding has no auth)")
    bserve.add_argument("--port", type=int, default=8766,
                        help="port (default 8766, next to `pha serve`'s 8765)")
    bserve.add_argument("--quiet", action="store_true", help="suppress per-request logging")
    bserve.set_defaults(fn=cmd_bench)

    bpage = bnsub.add_parser("page", help="print one page's readings, comparison and gold")
    bpage.add_argument("corpus")
    bpage.add_argument("page")
    bpage.add_argument("--json", action="store_true")
    bpage.set_defaults(fn=cmd_bench)

    k = sub.add_parser("key", help="manage API keys (OS secret store or .env)")
    k.add_argument("--set", metavar="NAME", help="store a value for NAME (read from stdin)")
    k.set_defaults(fn=cmd_key)

    sset = sub.add_parser("set", help="set a machine/project setting (archive dir in config.yaml; embeddings per machine; secrets in .env)")
    ssub = sset.add_subparsers(dest="setting", required=True)
    sad = ssub.add_parser("archive-dir", help="set the archive data root (documents + definitions + generated output)")
    sad.add_argument("path", nargs="?", help="path to the archive directory (or prompted)")
    sad.add_argument("--global", dest="global_", action="store_true",
                     help="store the pointer in the per-user settings "
                          "(~/.config/pha/config.yaml, %%APPDATA%%\\pha\\config.yaml); "
                          "this is the default when no project config.yaml exists")
    sad.add_argument("--user", dest="user_", action="store_true",
                     help="alias for --global: store in the per-user settings")
    sad.add_argument("--project", dest="project_", action="store_true",
                     help="store in this project's config.yaml (creates one if needed)")
    sad.add_argument("--list", dest="list_", action="store_true",
                     help="list the active per-user archive and registered alternatives")
    sad.add_argument("--use", default=None, metavar="PATH",
                     help="make a registered archive the active per-user default")
    sad.add_argument("--remove", default=None, metavar="PATH",
                     help="remove an archive from the per-user registry (files are not touched)")
    sad.add_argument("--force", action="store_true",
                     help="with --remove: clear the active default too")
    sad.set_defaults(fn=cmd_set_archive_dir)
    sdb = ssub.add_parser("dropbox", help="DEPRECATED: set only the dropbox documents folder")
    sdb.add_argument("path", nargs="?", help="path to the documents folder (or prompted)")
    sdb.set_defaults(fn=cmd_set_dropbox)
    sem = ssub.add_parser(
        "embeddings",
        help="set the embedding model/server for this machine "
             "(per-user, overrides the project config.yaml; no flags = show)")
    sem.add_argument("--model", help="embedding model id as the server names it "
                                     "(e.g. text-embedding-nomic-embed-text-v1.5@q4_k_m)")
    sem.add_argument("--base-url", dest="base_url",
                     help="OpenAI-compatible /embeddings endpoint (http://host:port/v1)")
    sem.add_argument("--server", help="model-server identity for the lock (e.g. mac-studio)")
    sem.add_argument("--backend", help="embedding backend (default: lmstudio)")
    sem.add_argument("--batch-size", dest="batch_size", type=int,
                     help="chunks sent per /embeddings request")
    sem.add_argument("--timeout-s", dest="timeout_s", type=int,
                     help="per-request timeout in seconds")
    sem.add_argument("--context-tokens", dest="context_tokens", type=int,
                     help="fallback input window in tokens, used when the server "
                          "does not report one (default 2048)")
    sem.add_argument("--max-chars", dest="max_chars", type=int,
                     help="hard cap on embedded text, for token-dense scripts "
                          "(default: context-tokens x 4)")
    sem.add_argument("--unset", action="store_true",
                     help="remove the per-user embeddings block (project/default applies again)")
    sem.set_defaults(fn=cmd_set_embeddings)
    sub.add_parser("archive-dir", help="alias for `pha set archive-dir`").set_defaults(fn=cmd_set_archive_dir)
    sub.add_parser("dropbox", help="DEPRECATED alias for `pha set dropbox`").set_defaults(fn=cmd_set_dropbox)

    lst = sub.add_parser("list", help="list registered archive directories")
    lsub = lst.add_subparsers(dest="list_cmd", required=True)
    larch = lsub.add_parser("archive-dir", help="list registered archive directories")
    larch.add_argument("--json", action="store_true")
    larch.set_defaults(fn=cmd_list_archive_dir)

    use = sub.add_parser("use", help="make a registered archive directory active")
    usub = use.add_subparsers(dest="use_cmd", required=True)
    uarch = usub.add_parser("archive-dir", help="make a registered archive directory active")
    uarch.add_argument("path", help="registered archive root")
    uarch.set_defaults(fn=cmd_use_archive_dir)

    mg = sub.add_parser("migrate-config", help="migrate legacy config to the models/ registry + pha.yaml sidecar layout")
    mg.add_argument("--dry-run", action="store_true", help="report what would change without writing")
    mg.add_argument("--remove", action="store_true", help="remove converted palaeographer/editor selection files")
    mg.set_defaults(fn=cmd_migrate_config)

    ia = sub.add_parser("init-archive", help="create a new self-contained pha archive directory")
    ia.add_argument("path", help="path for the new archive (created if missing; must be empty if it exists)")
    ia.set_defaults(fn=cmd_init_archive)

    up = sub.add_parser("upload", help="copy a document or collection into the dropbox")
    upsub = up.add_subparsers(dest="kind", required=True)
    for k in ("document", "collection"):
        ps = upsub.add_parser(k, help=f"upload a {k} into the dropbox")
        ps.add_argument("path", help=f"path to the {k} (file , image-dir, or collection dir)")
        ps.add_argument("--name", default=None, help="destination name in the dropbox (default: source name)")
        ps.add_argument("--replace", action="store_true", help="replace an existing destination")
        ps.add_argument("--merge", action="store_true", help="copy into an existing destination, updating files")
        ps.set_defaults(fn=cmd_upload)

    bnd = sub.add_parser("bundle", help="export collections/documents into a portable bundle for another archive")
    bnd.add_argument("targets", nargs="+",
                     help="collection or document path(s) under the dropbox (e.g. collections/COLX or COLX)")
    bnd.add_argument("--out", "-o", default=None,
                     help="bundle directory (default: <target>_<date>.pha-bundle in the current directory)")
    bnd.add_argument("--force", action="store_true", help="overwrite an existing bundle directory")
    bnd.add_argument("--move", action="store_true",
                     help="MOVE, not copy: delete the bundled documents from THIS archive "
                          "after the bundle is written (the bundle is the backup)")
    bnd.set_defaults(fn=cmd_bundle)

    ho = sub.add_parser(
        "handoff",
        help="lend a document to a second machine and take the results back")
    hsub = ho.add_subparsers(dest="handoff_cmd")

    ho_out = hsub.add_parser("out", help="lease documents and write a hand-out payload")
    ho_out.add_argument("targets", nargs="+",
                        help="collection or document path(s) under the dropbox, or "
                             "inbox/<rel> to move a held document in first")
    ho_out.add_argument("--out", "-o", default=None, help="payload directory (default: <target>.pha-handoff)")
    ho_out.add_argument("--worker", default="", help="name of the machine taking the work (for `status`)")
    ho_out.add_argument("--force", action="store_true", help="supersede an existing hand-out of the same document")
    ho_out.add_argument("--force-inbox", action="store_true",
                        help="when an inbox target would overwrite a file already in the "
                             "dropbox, replace it instead of refusing")
    ho_out.add_argument("--send", metavar="PEER", default=None,
                        help="also taildrop the payload to a tailnet device (a name "
                             "substring or IP; see `pha handoff peers`) — no ssh keys, "
                             "no shared folders")

    ho_in = hsub.add_parser("in", help="import a hand-out here (the worker machine) and leave it resumable")
    ho_in.add_argument("directory", help="the hand-out payload directory")
    ho_in.add_argument("--dry-run", action="store_true", help="print the plan; touch nothing")
    ho_in.add_argument("--keep-defs", action="store_true",
                       help="keep THIS archive's own definition files when they differ "
                            "from the hand-out's (default: adopt the hand-out's, so the "
                            "worker resolves the owner's stages exactly)")

    ho_work = hsub.add_parser("work", help="scan -> edit -> encode the handed-out documents")
    ho_work.add_argument("directory", help="the hand-out payload directory")
    ho_work.add_argument("--pages", action="append", default=None, metavar="N",
                         help="only these pages (repeatable or comma-separated: "
                              "--pages 12,337); without --resume they are RE-DONE")
    ho_work.add_argument("--resume", action="store_true",
                         help="work only what is still missing — planned from the DB "
                              "(no progress file), so an interrupted page list continues "
                              "and a finished document is skipped")
    ho_work.add_argument("--dry-run", action="store_true", help="print the commands; run nothing")

    ho_back = hsub.add_parser("back", help="build the return payload from this archive's rows")
    ho_back.add_argument("directory", help="the hand-out payload directory")
    ho_back.add_argument("--out", "-o", default=None, help="result directory (default: <directory>-back)")
    ho_back.add_argument("--dry-run", action="store_true", help="report what would travel")
    ho_back.add_argument("--send", metavar="PEER", default=None,
                         help="also taildrop the result to a tailnet device (a name "
                              "substring or IP; see `pha handoff peers`)")

    ho_fetch = hsub.add_parser("fetch", help="apply a returned payload in place")
    ho_fetch.add_argument("directory", help="the result directory written by `handoff back`")
    ho_fetch.add_argument("--dry-run", action="store_true", help="print the plan; touch nothing")
    ho_fetch.add_argument("--index", action="store_true",
                          help="also embed the applied documents (takes the embedding "
                               "lock; default: apply only and print the reindex command)")
    _add_wait_args(ho_fetch)

    ho_status = hsub.add_parser("status", help="what is out on hand-over")
    ho_status.add_argument("--json", action="store_true", help="machine-readable output")

    ho_cancel = hsub.add_parser("cancel", help="release a lease without applying a result")
    ho_cancel.add_argument("handoff_id", help="the hand-off id from `pha handoff status`")

    ho_recv = hsub.add_parser(
        "recv", help="receive a hand-over over the tailnet and unpack it (no ssh, no keys)")
    ho_recv.add_argument("--wait", action="store_true",
                         help="block until a hand-over arrives")
    ho_recv.add_argument("--loop", action="store_true",
                         help="stay open as a drop box, receiving each hand-over as it "
                              "is sent (Ctrl-C to stop)")
    ho_recv.add_argument("--from", dest="from_", default=None, metavar="PATH",
                         help="stage this archive — or report this already-unpacked "
                              "directory — instead of the Tailscale inbox")
    ho_recv.add_argument("--no-downloads", action="store_true",
                         help="do not also look for archives the macOS app delivered "
                              "to ~/Downloads")

    ho_peers = hsub.add_parser("peers",
                               help="tailnet devices that can receive a hand-over")
    ho_peers.add_argument("--json", action="store_true", help="machine-readable output")

    ho_worker = hsub.add_parser(
        "worker",
        help="run unattended: receive a hand-over, work it, send the result back")
    ho_worker.add_argument("--send-to", metavar="PEER", default=None,
                           help="the tailnet device that OWNS the documents — where "
                                "results are sent back (`pha handoff peers` lists them)")
    ho_worker.add_argument("--once", action="store_true",
                           help="process what is waiting, return, and exit")
    ho_worker.add_argument("--poll-s", type=float, default=60.0, metavar="SECONDS",
                           help="how long to wait before retrying while the owner's "
                                "machine is offline (default 60)")
    ho_worker.add_argument("--max-retries", type=int, default=0, metavar="N",
                           help="give up sending after N attempts (default 0 = wait "
                                "indefinitely, which is the point of a resident worker)")
    ho_worker.add_argument("--install", action="store_true",
                           help="install + start a user LaunchAgent so the worker runs "
                                "at login (macOS; no admin password)")
    ho_worker.add_argument("--uninstall", action="store_true",
                           help="stop and remove the LaunchAgent")
    ho_worker.add_argument("--status", action="store_true",
                           help="is the worker installed and running?")
    ho_worker.add_argument("--json", action="store_true",
                           help="with --status: machine-readable output")
    ho_worker.add_argument("--dry-run", action="store_true",
                           help="with --install: print what would change; write nothing")

    ho.set_defaults(fn=cmd_handoff)

    ub = sub.add_parser("unbundle", help="import a pha bundle into this archive (no re-scan/re-edit)")
    ub.add_argument("bundle", help="path to the bundle directory created by `pha bundle`")
    ub.add_argument("--force", action="store_true",
                    help="replace documents/files that already exist in this archive")
    ub.set_defaults(fn=cmd_unbundle)

    args = parser.parse_args(argv)

    # Bare `pha` (no subcommand) shows help rather than a terse argparse error.
    if args.cmd is None:
        from types import SimpleNamespace
        cmd_help(cfg, SimpleNamespace(topic=None))
        return

    # `pha version` answers before anything else runs: it must work in any
    # directory and before an archive is configured (like `pha help`), and it
    # writes nothing — so it deliberately skips the fresh-install guard,
    # `ensure_dirs()` and the daily self-update notice below.
    if args.cmd in ("version", "whatsnew"):
        args.fn(cfg, args)
        return

    # `pha info` is the DISCOVERY command — the one a caller (the PHA View, an
    # agent) uses to ask "is there an archive here?". It must therefore ANSWER
    # (configured: true|false) rather than be intercepted by the fresh-install
    # guard, which prompts interactively and, on a non-interactive run, exits 1
    # with prose on stderr — exactly what made the view die on every page click.
    # Dispatching it here, before `ensure_dirs()`, also keeps it genuinely
    # read-only: `ensure_dirs()` would CREATE an archive layout (dropbox,
    # library, seeded defaults, the location trace) in whatever directory
    # resolution fell back to. See D1/D3 in
    # enhancements/pha-archive-pointer-loss-bug-report.md.
    if args.cmd == "info":
        cmd_info(cfg, args)
        return

    if args.cmd == "view":
        cmd_view(cfg, args)
        return

    if args.cmd in ("list", "use"):
        args.fn(cfg, args)
        return

    # Fresh-install guard: if no archive is configured and the default one is
    # empty, ask the user/agent where the archive is before running a command
    # that needs it. Setup commands (`set archive-dir`, `init-archive`,
    # `dropbox`, `key`), `help`, and `mcp` must always run: the first so the
    # guard can be resolved, and `mcp` because a stdio MCP client's stdin
    # carries JSON-RPC, so prompting there would consume protocol input —
    # `mcp_server.main` reports an unconfigured archive itself.
    if args.cmd not in ("set", "archive-dir", "dropbox", "init-archive", "key",
                        "help", "update", "doctor", "mcp") \
            and _archive_unconfigured(cfg):
        if _prompt_archive_setup(cfg):
            cfg = Config.load()  # reload now that archive_dir may have changed
        else:
            sys.exit(1)

    # Say which archive we resolved when it is worth saying (never to stdout:
    # `--json` output and piping must stay clean). Setup/diagnostic commands
    # are excluded so the notice cannot get in the way of fixing the problem.
    if args.cmd not in ("set", "archive-dir", "dropbox", "init-archive", "key",
                        "help", "update", "doctor", "info", "mcp"):
        try:
            _warn_resolved_archive(cfg)
        except Exception:  # noqa: BLE001 - a notice must never break a command
            pass

    cfg.ensure_dirs()

    # Daily self-update notice: at most once per day, best-effort, and only
    # outside the `update` command itself (which does its own reporting). It
    # keeps its state under the project root, so it is skipped when that root is
    # not a pha project pha owns: the notice would otherwise write `data/` into
    # whatever cwd an installed pha happened to be launched from.
    if args.cmd != "update" and cfg.owns_archive():
        try:
            from .update import maybe_notify_update

            maybe_notify_update(cfg)
        except Exception:  # noqa: BLE001 - the notice must never break a command
            pass

    try:
        args.fn(cfg, args)
    except sqlite3.OperationalError as e:
        if "locked" in str(e).lower():
            # _write already retries through short contention; reaching here
            # means another job held the DB past that window. Fail cleanly
            # instead of dumping a traceback.
            print(
                "the archive database is busy: another pha job (scan / edit / "
                "encode / review / reindex) is writing right now.\n"
                "Wait for it to finish, then run the command again.",
                file=sys.stderr,
            )
            sys.exit(2)
        raise


if __name__ == "__main__":
    main()
