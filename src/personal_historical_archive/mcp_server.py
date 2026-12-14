from __future__ import annotations

import json
import sys

from fastmcp import FastMCP

from . import addresses
from . import db
from . import doctor
from . import manage
from . import notes as notes_memory
from .config import EMBED_SOURCE_TEXT, Config
from .ingest import make_vision_client, scan_once
from .model_client import ModelClient
from .search import search as run_search


def _verified_from_origin(origin: str | None) -> bool | None:
    """Map a stored recordOrigin to a verified flag. The rule lives in `bibliography`."""
    from .bibliography import verified_from_origin

    return verified_from_origin(origin)


def _bibliography_fields(conn, doc_id: int) -> dict:
    """The stored bibliographic reference for a document, if it has one.

    Read from the snapshot rather than the sidecar so a remote client never
    needs the dropbox. `pha cite` on the archive machine reads the file live.
    """
    row = db.get_bibliography(conn, doc_id)
    if row is None:
        return {"reference": None, "reference_verified": None,
                "reference_source": None, "bibliography": None}
    try:
        parsed = json.loads(row["parsed_json"]) if row["parsed_json"] else None
    except (ValueError, TypeError):
        parsed = None
    return {
        "reference": row["citation"] or None,
        "reference_verified": _verified_from_origin(row["record_origin"]),
        "reference_source": row["sidecar_path"],
        "bibliography": parsed,
    }


def make_server(cfg: Config) -> FastMCP:
    mcp = FastMCP(
        "personal-historical-archive",
        instructions=(
            "This server provides access to a local archive of historical documents (manuscripts, old books, maps, ...) "
            "that have been transcribed page-by-page by a vision model. Use `pha_search` to "
            "find relevant passages, `pha_get_document` to read full extracted text, "
            "`pha_list_documents` to browse, `pha_upload` to add a document/collection file "
            "into the dropbox (send its base64 bytes — the client and server may be on "
            "different machines), `pha_scan_now` after new files are dropped into the "
            "dropbox, and `pha_extraction_status` to see ingestion progress. Use `pha_remove_document` to remove a document (default: reversible, to the archive bin), `pha_bin_list` / `pha_bin_restore` to inspect or undo a removal, and `pha_move_document` to move a processed document to another dropbox directory without re-extracting it. "
            "Call `pha_doctor` to check whether the local OCR/parse engines "
            "(tesseract, liteparse) are installed on this machine."
        ),
    )

    @mcp.tool()
    def pha_search(query: str = "", mode: str = "hybrid", limit: int = 10, collection: str | None = None,
                   allow_embed: bool = False, source: str = "all",
                   encoder: str | None = None, record_kind: str | None = None,
                   fields: dict | None = None, ignore_case: bool = False) -> dict:
        """Search extracted manuscript text, encoder records and the archive's notes.

        Args:
            query: free-text search query. May be empty when `fields` is given
                with source records/all, in which case records are listed by
                field match only.
            mode: hybrid (keyword + semantic, default), keyword (FTS5), or semantic (embeddings).
            limit: maximum number of results (1-50).
            collection: restrict to a collection or directory, e.g. 'documents',
                'COLX' (resolves to collections/COLX), or 'collections/COLX'.
            allow_embed: embed the query even while a scan/edit/reindex is using the
                embedding server. By default a running job makes hybrid/semantic
                fall back to keyword results (with a `note`) instead of loading the
                embed model and evicting the model that job is using.
            source: pages (page chunks), records (structured encoder records),
                notes (the researcher's own notes — the archive's memory of
                earlier conclusions), or all (default: pages + records + notes).
            encoder: with source records/all, restrict to one encoder id.
            record_kind: with source records/all, restrict to one record kind
                (letter, person, ...).
            fields: with source records/all, an object of exact record field
                matches, e.g. {"from": "Xavier", "place": "Malaca"}.
            ignore_case: match the field values case-insensitively (ASCII).
        Returns:
            The same shape as `pha search --json`: {mode, query, results, note}.
            `results` are ranked passages: page hits carry document id/name,
            collection, page number, variant and the chunk text; record hits
            carry the structured `data`; note hits have `kind: "note"`, `note`
            (file stem), `title`, `path`, and the note `text` (capped at 20000
            chars — read `path` for the rest; a note's `text_truncated` says so).
            A note hit is the researcher's own conclusion, NOT evidence: verify
            it against the pages before presenting it as fact. `note` explains
            any degradation (null when nothing was degraded).
        """
        if mode not in ("hybrid", "keyword", "semantic"):
            mode = "hybrid"
        limit = max(1, min(int(limit), 50))
        # The notes must be current before the query — whatever this query reads.
        # A page-only or collection-scoped search is still a moment when the
        # archive is being used, and a note written just before it has to be
        # indexed; tying the refresh to `source` let the index stay stale
        # whenever an agent searched only pages. `ensure_indexed` probes
        # read-only and writes only when a note changed; a failure here degrades
        # the query, never fails it.
        search_note: str | None = None
        note_client = (None if mode == "keyword" else
                       ModelClient(cfg.embed_base_url,
                                   timeout_s=cfg.embed_timeout_s))
        try:
            search_note = notes_memory.describe(notes_memory.ensure_indexed(
                cfg, embed_client=note_client, allow_embed=allow_embed,
            ))
        except Exception as e:  # noqa: BLE001 - a stale index must not fail a query
            search_note = f"notes index could not be refreshed ({e})"
        finally:
            if note_client is not None:
                note_client.close()
        conn = db.connect(cfg.db_path, readonly=True)   # query tool: no DDL on connect
        client = ModelClient(cfg.embed_base_url, timeout_s=cfg.embed_timeout_s)
        try:
            res = run_search(conn, client, cfg, query, mode=mode, limit=limit,
                             collection=collection, allow_embed=allow_embed,
                             source=source, encoder=encoder, record_kind=record_kind,
                             fields=fields, ignore_case=ignore_case)
        finally:
            client.close()
            conn.close()
        if search_note and res is not None:
            parts = [n for n in (search_note, res.get("note")) if n]
            res["note"] = " | ".join(parts) if parts else None
        return res

    @mcp.tool()
    def pha_get_document(document_id: int, max_chars: int = 20000) -> dict:
        """Return metadata and the extracted per-page text of one document.

        Args:
            document_id: id from `search` or `list_documents`.
            max_chars: cap on how many characters of extracted text to return.
        """
        conn = db.connect(cfg.db_path, readonly=True)   # query tool: no DDL on connect
        try:
            doc = db.get_document(conn, document_id)
            if not doc:
                return {"error": f"no document with id {document_id}"}
            pages = db.get_pages(conn, document_id)
            out = {k: doc[k] for k in doc.keys()}
            texts: list[str] = []
            used = 0
            truncated = False
            for p in pages:
                t = p["raw_text"] or ""
                if used >= max_chars:
                    truncated = True
                    break
                take = t[: max_chars - used]
                texts.append(f"## Page {p['page_no']}\n\n{take}")
                used += len(take)
            if truncated:
                texts.append(f"… (truncated at {max_chars} chars; ask again with a larger max_chars)")
            out["text"] = "\n\n".join(texts)
            out["pages"] = len(pages)
            rel_path = addresses.document_rel_path(cfg, doc)
            out["slug"] = addresses.doc_slug(rel_path)
            out["rel_path"] = rel_path
            out.update(_bibliography_fields(conn, document_id))
            return out
        finally:
            conn.close()

    @mcp.tool()
    def pha_get_page(document_id: int, page_no: int, include_image: bool = False) -> dict:
        """Return every version of ONE page of a document.

        Args:
            document_id: id from `pha_list_documents`.
            page_no: the page number (1-based PDF/page number).
            include_image: also return the cached page render as base64 JPEG.
                This is the READING COPY (`render.reading_dpi`, default 200 dpi)
                once a document has been swept — enough to look at a passage,
                not the model-resolution image a scan reads. A page is
                re-rendered at the collection's render_dpi before it is read.

        Returns, when present:
            transcribed: the faithful raw transcription (palaeographer output).
            edited: dict of editor-id -> edited text (optional editor pass).
            encoded: ALWAYS a list (empty when there are none) of structured
                records that START on this page; each item is
                {id, encoder, kind, data} with `data` the parsed record object.
                A record spanning several pages is listed on its start page.
            image_base64: JPEG bytes of the page render (if include_image and
                the render exists), plus its JPEG size.
        """
        import base64
        from pathlib import Path
        conn = db.connect(cfg.db_path, readonly=True)   # query tool: no DDL on connect
        try:
            doc = db.get_document(conn, document_id)
            if not doc:
                return {"error": f"no document with id {document_id}"}
            page = None
            for p in db.get_pages(conn, document_id):
                if p["page_no"] == page_no:
                    page = p
                    break
            if page is None:
                return {"error": f"no page {page_no} in document {document_id}",
                        "page_count": doc["page_count"]}
            out = {
                "document_id": document_id,
                "filename": doc["filename"],
                "page_no": page_no,
                "status": page["status"],
                "transcribed": page["raw_text"] or None,
            }
            # Stable public identity + the variant set: an external consumer (a
            # note generator, a citation tool) must not re-derive the sha/render
            # join or the `edited-<editor>[@model]` grammar itself.
            rel_path = addresses.document_rel_path(cfg, doc)
            out["slug"] = addresses.doc_slug(rel_path)
            out["rel_path"] = rel_path
            out["sha256"] = doc["sha256"]
            out["variants"] = addresses.variant_files(cfg, doc, page_no, page["source_name"])
            # Navigation: an agent can walk a document without asking for the
            # page count first (the served viewer exposes the same links).
            total = doc["page_count"] or 0
            out["page_count"] = total
            out["prev_page"] = page_no - 1 if page_no > 1 else None
            out["next_page"] = page_no + 1 if (total and page_no < total) else None
            out["page_url"] = addresses.viewer_url(cfg.serve_base_url, out["slug"], page_no)
            out["overview_url"] = addresses.overview_url(cfg.serve_base_url, out["slug"])
            out["records_url"] = addresses.records_url(
                cfg.serve_base_url, out["slug"], page_no)
            # The document's bibliographic reference, so a client can cite the
            # work without re-parsing a sidecar it cannot reach.
            out.update(_bibliography_fields(conn, document_id))
            # edited versions (all editors that produced one)
            edits = conn.execute(
                "SELECT editor, text FROM page_edits WHERE page_id = ? AND status='done'",
                (page["id"],)).fetchall()
            out["edited"] = {r["editor"]: r["text"] for r in edits} or None
            # Which of those the archive SERVES for this page — a human
            # correction, else a deliberate per-page override (`pha edit --page N
            # --editor X --model Y`), else the document's editor — plus the
            # page's own reading pair, so a client cites the reading it read.
            eff = db.effective_edit_for_page(conn, page["id"], doc["editor"])
            out["edited_served"] = ({
                "editor": eff["editor"], "model": db.row_get(eff, "editor_model"),
                "text": eff["text"], "pinned": bool(db.row_get(eff, "pinned_at")),
                "reviewed": bool(db.row_get(eff, "reviewed_at")),
            } if eff is not None else None)
            out["page_palaeographer"] = (db.row_get(page, "palaeographer")
                                        or doc["palaeographer"])
            out["page_model"] = (db.row_get(page, "palaeographer_model")
                                 or doc["palaeographer_model"])
            out["pinned"] = bool(db.row_get(page, "pinned_at"))
            # Encoder records that START on this page — the same reader as
            # `pha page --json`, so both surfaces agree. Always a list, and
            # `data` is the parsed record object (not the raw JSON string).
            out["encoded"] = db.page_records(conn, document_id, page_no)
            # cached page render: the reading copy. A scan re-renders the pages
            # it reads at the collection's render_dpi (see render_cache.py).
            render = addresses.render_path(cfg, doc, page_no, page["source_name"])
            out["render"] = str(render) if render else None
            out["render_exists"] = render is not None
            if include_image:
                if render is not None:
                    blob = render.read_bytes()
                    out["image_base64"] = base64.b64encode(blob).decode()
                    out["image_bytes"] = len(blob)
                else:
                    out["image_base64"] = None
                    out["image_bytes"] = 0
                    out["render_missing"] = str(cfg.renders / str(doc["sha256"]))
            return out
        finally:
            conn.close()

    @mcp.tool()
    def pha_get_record(record_id: int) -> dict:
        """Return one structured encoder record by its record id.

        Args:
            record_id: id from a record search hit (kind == "record").
        """
        conn = db.connect(cfg.db_path, readonly=True)
        try:
            row = conn.execute(
                "SELECT r.*, d.filename, d.path, d.dir_path "
                "FROM records r JOIN documents d ON d.id = r.document_id "
                "WHERE r.id = ?",
                (record_id,),
            ).fetchone()
            if row is None:
                return {"error": f"no record with id {record_id}"}
            out = {k: row[k] for k in row.keys()}
            rec = {}
            try:
                rec = json.loads(row["data"])
            except (TypeError, ValueError):
                rec = {}
            out["data"] = rec
            out["page_no"] = db.record_start_page(rec)
            return out
        finally:
            conn.close()

    @mcp.tool()
    def pha_records(document_id: int | None = None, encoder: str | None = None,
                    kind: str | None = None, collection: str | None = None,
                    field: str | None = None, ignore_case: bool = False,
                    limit: int = 25, offset: int = 0, page: int | None = None) -> dict:
        """List encoder records — browse encoder output without a text query.

        The MCP counterpart of `pha records`: reads the records table directly,
        so no FTS or embedding model is needed and it works on an archive whose
        record index was never rebuilt. Filters combine; `page_no` is the
        record's START page (None when the record is not page-grounded).

        Args:
            document_id: only records of this document (from `pha_list_documents`).
            encoder: only records produced by this encoder id.
            kind: only records of this kind (e.g. letter, person).
            collection: restrict to a collection/directory, e.g. "COLX".
            field: one exact record field match as NAME=VALUE, e.g. "place=Malaca".
            ignore_case: match the field value case-insensitively (ASCII).
            limit: maximum records to return (1-500; default 25).
            offset: skip this many matching records (pagination).
            page: only records that START on this page (for the page reader).

        Returns:
            {total, limit, offset, records:[{id, document_id, filename,
            collection, path, page_no, encoder, kind, created_at, data}]} with
            `data` the parsed record object.
        """
        fields = None
        if field:
            name, sep, value = str(field).partition("=")
            if not sep or not name:
                return {"error": "field must be NAME=VALUE, e.g. place=Malaca"}
            fields = {name: value}
        limit = max(1, min(int(limit), 500))
        offset = max(0, int(offset))
        conn = db.connect(cfg.db_path, readonly=True)   # query tool: no DDL on connect
        try:
            if document_id is not None and db.get_document(conn, document_id) is None:
                return {"error": f"no document with id {document_id}"}
            try:
                listing = db.record_listing(
                    conn, limit=limit, offset=offset,
                    document_id=document_id, collection=collection,
                    encoder=encoder, record_kind=kind, fields=fields,
                    ignore_case=ignore_case, page=page,
                )
            except ValueError as exc:
                return {"error": str(exc)}
            return {
                "total": listing["total"],
                "limit": listing["limit"],
                "offset": listing["offset"],
                "records": [db.record_public(row) for row in listing["records"]],
            }
        finally:
            conn.close()

    @mcp.tool()
    def pha_list_documents(status: str | None = None, limit: int = 100, collection: str | None = None) -> list[dict]:
        """List documents in the archive.

        Args:
            status: optional filter: done, error, processing, pending.
            limit: maximum number of entries (1-500).
            collection: restrict to a collection/directory (see `search`).
        """
        limit = max(1, min(int(limit), 500))
        if status and status not in ("done", "error", "processing", "pending"):
            status = None
        conn = db.connect(cfg.db_path, readonly=True)   # query tool: no DDL on connect
        try:
            docs = db.list_documents(conn, status=status, limit=limit, collection=collection)
            refs = db.bibliography_for_documents(conn)
            out = []
            for d in docs:
                row = {k: d[k] for k in d.keys()}
                row["slug"] = addresses.document_slug(cfg, d)
                stored = refs.get(d["id"])
                row["reference"] = (stored["citation"] if stored else None) or None
                row["reference_verified"] = (
                    _verified_from_origin(stored["record_origin"]) if stored else None)
                out.append(row)
            return out
        finally:
            conn.close()

    @mcp.tool()
    def pha_scan_now() -> dict:
        """Scan the dropbox for new or changed files, extract text with the active
        palaeographer (vision model), and index them. Call this after the user has
        dropped new files."""
        client, pal = make_vision_client(cfg)
        try:
            return scan_once(cfg, client, pal, verbose=False)
        finally:
            client.close()

    @mcp.tool()
    def pha_handoff_status() -> dict:
        """Documents currently OUT on a hand-over to another machine.

        Read-only, and the way an agent driving this archive learns that work
        is in flight elsewhere: while a document is out, `pha scan` / `pha edit`
        / `pha encode` / `pha reindex` skip it here, so an "unfinished" document
        may simply be leased. Mutations still go through the `pha` CLI
        (`pha handoff out|in|work|back|fetch|cancel`).
        """
        try:
            from . import handoff
        except Exception as e:  # noqa: BLE001
            return {"error": f"hand-off support unavailable: {e}"}
        leases = handoff.active_leases(cfg)
        return {
            "out": [
                {
                    "handoff_id": l.handoff_id,
                    "worker": l.worker,
                    "created_at": l.created_at,
                    "age_s": round(l.age_s(), 1),
                    "documents": [
                        {"relpath": d.get("relpath"), "sha256": d.get("sha256"),
                         "doc_id": d.get("doc_id")}
                        for d in l.documents
                    ],
                }
                for l in leases
            ],
            "count": len(leases),
        }

    @mcp.tool()
    def pha_extraction_status() -> dict:
        """Summary of the archive: documents by status, pages extracted, chunks
        indexed, and the encoder records (total, how many documents carry them,
        how many are embedded). `records.by_encoder` says what each encoder
        produced, and `pha_list_documents` / `pha_collection_status` say which
        documents were encoded."""
        conn = db.connect(cfg.db_path, readonly=True)   # query tool: no DDL on connect
        try:
            return db.summary(conn)
        finally:
            conn.close()

    @mcp.tool()
    def pha_doctor() -> dict:
        """Check that the local OCR/parse engines (tesseract, liteparse) are
        installed and usable ON THIS archive machine.

        pha has no other engine probe — a scan only discovers a missing engine
        when it actually runs it. Call this to learn whether the engines that
        model files declare (`engine: tesseract` / `engine: liteparse`) can
        run here, and how to install them when not. Returns one entry per
        engine: binary, found, path, version, ok, which model files declare
        it, and install/verify hints for broken ones. Also reports the
        effective embedding model (`embeddings.model`), its endpoint and the
        source of that setting (`user` per-machine | `config` | `default`).
        """
        declared: dict[str, list[str]] = {}
        for m_id, m in (cfg.models or {}).items():
            eng = (m.engine or "").strip().lower()
            if eng in doctor.ENGINES:
                declared.setdefault(eng, []).append(m_id)
        from . import embed as embed_lib

        probe = ModelClient(cfg.embed_base_url, timeout_s=3)
        try:
            server_tokens = probe.embedding_window(cfg.embed_model)
            embeddings = {
                "model": cfg.embed_model,
                "base_url": cfg.embed_base_url,
                "server": cfg.embed_server,
                "source": cfg.embed_source,
                "source_text": EMBED_SOURCE_TEXT.get(cfg.embed_source, cfg.embed_source),
                "context_tokens": cfg.embed_context_tokens,
                "server_tokens": server_tokens,
                "max_chars": embed_lib.max_input_chars(cfg, probe),
                "chunk_chars": embed_lib.chunk_size(cfg, probe),
            }
        finally:
            probe.close()
        return doctor.diagnose(declared=declared, archive=str(cfg.archive_dir),
                               embeddings=embeddings)

    @mcp.tool()
    def pha_schema() -> dict:
        """Return the real SQLite schema of the archive: columns per table plus
        the foreign-key joins between them.

        Read this BEFORE writing your own SQL against the archive. Note in
        particular that:
          - `pages` links to a document via `document_id` (NOT `doc_id`), and
            holds `page_no`, `raw_text`, `status`, `error` — but NO `path` or
            `sha256`.
          - `path` and `sha256` live on `documents`.
          - `page_edits` links to `pages` via `page_id` and keys on
            (page_id, editor); it holds the edited `text` and `raw_sha`.
        """
        conn = db.connect(cfg.db_path, readonly=True)   # query tool: no DDL on connect
        try:
            return db.schema(conn)
        finally:
            conn.close()

    @mcp.tool()
    def pha_upload(kind: str, name: str, content_b64: str, replace: bool = False,
                   merge: bool = False) -> dict:
        """Upload ONE document or collection file into this server's dropbox.

        Call this when you have a file on YOUR (client) machine and want it in
        the dropbox of the machine running this MCP server. Because the client
        and server are different machines, you send the file's bytes as
        base64 (content_b64) plus a destination name, instead of a path.

        Args:
            kind: 'document' (a single file, e.g. a PDF or image) or
                  'collection' (a file that belongs to a collection directory).
            name: the destination filename in the dropbox. For a collection,
                  use a path like 'COLX/filename.pdf' to place it inside
                  collections/COLX/. For a document, a bare filename goes to
                  documents/.
            content_b64: the file bytes, base64-encoded.
            replace: overwrite the destination if it exists.
            merge: copy into / update the existing destination instead of
                   refusing.

        Returns a report with the destination path in the dropbox.
        """
        import base64
        from .upload import _resolve_dest_b64, save_upload

        dest = _resolve_dest_b64(cfg, kind, name)
        exists = dest.exists()
        if exists and not (replace or merge):
            raise FileExistsError(
                f"already exists in the dropbox: {dest} (pass replace=True to "
                f"overwrite, or merge=True to update)"
            )
        blob = base64.b64decode(content_b64)
        return save_upload(cfg, kind, name, blob, dest, exists, replace, merge)

    @mcp.tool()
    def pha_remove_document(document_id: int, mode: str = "bin", dry_run: bool = False,
                            force: bool = False) -> dict:
        """Remove ONE document from the archive (by id) and clear its index entry.

        Args:
            document_id: id from `pha_list_documents`.
            mode: "bin" (default) moves the dropbox payload and the library
                folder into <archive>/bin/<stamp>/ and clears the index; it is
                reversible with the `pha bin restore` command. "purge" deletes
                the files for good. "keep-files" clears only the index and
                leaves everything on disk (a later scan re-adds the document).
            dry_run: report what would happen without touching anything.
            force: with "purge", proceed even when the library holds unimported
                human corrections.

        Returns the structured report from the removal, including the bin batch
        id when mode is "bin".
        """
        if mode not in ("bin", "purge", "keep-files"):
            return {"ok": False, "error": f"unknown mode {repr(mode)}"}
        conn = db.connect(cfg.db_path)
        try:
            doc = db.get_document(conn, int(document_id))
            if doc is None:
                return {"ok": False, "error": f"no document with id {document_id}"}
            try:
                if mode == "purge":
                    res = manage.purge_documents(cfg, conn, [doc], dry_run=dry_run, force=force)
                elif mode == "keep-files":
                    res = manage.unregister_documents(cfg, conn, [doc], dry_run=dry_run, force=force)
                else:
                    res = manage.bin_documents(cfg, conn, [doc], dry_run=dry_run, force=force)
            except manage.ManageError as e:
                return {"ok": False, "error": str(e)}
            return res
        finally:
            conn.close()

    @mcp.tool()
    def pha_move_document(document_id: int, dest: str, dry_run: bool = False,
                          force: bool = False, carry_config: bool = False) -> dict:
        """Move ONE processed document to another directory inside the dropbox.

        The document's dropbox file(s), bibliographic sidecars and library
        folder move together, and the SAME database row is rewritten (pages,
        chunks, edits, records and the render cache survive). A plain
        filesystem move would instead make the next scan re-extract everything.

        The move also resolves the PROCESSING ROUTE (palaeographer/editor/
        encoders/render) before and after. If it would change — typically
        because the destination inherits a different `pha.yaml` or `encoders/`
        from above — nothing is moved and the report lists the differences.

        Args:
            document_id: id from `pha_list_documents`.
            dest: destination directory inside the dropbox, e.g.
                "collections/pfister-notices"; created if missing.
            dry_run: print the plan without moving anything.
            force: overwrite an existing destination / move a processing doc,
                and accept a changed processing route.
            carry_config: when the route would change, pin the current route in
                a `<stem>.pha.yaml` beside the document and copy the encoder
                definitions it needs, instead of refusing.

        Returns the move report, including the new relative path and the new
        citation slug (note: citations derived from the path change on a move),
        plus `route`: whether the processing route changed and how.
        """
        conn = db.connect(cfg.db_path)
        try:
            doc = db.get_document(conn, int(document_id))
            if doc is None:
                return {"ok": False, "error": f"no document with id {document_id}"}
            try:
                return manage.move_document(cfg, conn, doc, dest,
                                            dry_run=dry_run, force=force,
                                            carry_config=carry_config)
            except manage.ManageError as e:
                return {"ok": False, "error": str(e)}
        finally:
            conn.close()

    @mcp.tool()
    def pha_bin_list() -> dict:
        """List the documents parked in <archive>/bin/ (reversible removals).

        Each batch records where its files came from, so `pha_bin_restore` can
        put them back. Read-only.
        """
        return {"ok": True, "bin": str(cfg.bin), "batches": manage.list_batches(cfg)}

    @mcp.tool()
    def pha_bin_restore(batch: str, document_ids: list[int] | None = None,
                        dry_run: bool = False, force: bool = False) -> dict:
        """Move one bin batch's files back to their original dropbox/library paths.

        Restoring files does NOT rebuild the index: the database row was deleted
        when the document was removed, so run `pha_scan_now` (or `pha scan`)
        afterwards to re-read the document. Returns the `rescan` commands to use.

        Args:
            batch: a batch stamp from `pha_bin_list`, or a document id/filename
                that identifies exactly one batch.
            document_ids: restore only these document ids from the batch.
            dry_run: print the plan without moving anything.
            force: overwrite a destination that exists again (never one that a
                registered document owns).
        """
        try:
            target = manage.resolve_batch(cfg, batch)
        except manage.ManageError as e:
            return {"ok": False, "error": str(e)}
        conn = db.connect(cfg.db_path)
        try:
            try:
                return manage.restore_batch(cfg, conn, target, doc_ids=document_ids,
                                            dry_run=dry_run, force=force)
            except manage.ManageError as e:
                return {"ok": False, "error": str(e)}
        finally:
            conn.close()

    @mcp.tool()
    def pha_palaeographers() -> list[dict]:
        """List the configured palaeographer (vision) models and the active default."""
        out = []
        for pid in sorted(cfg.palaeographers):
            p = cfg.palaeographers[pid]
            out.append({"id": pid, "description": p.description or "",
                        "model": p.model, "base_url": p.base_url,
                        "active": pid == cfg.active_palaeographer})
        return out

    @mcp.tool()
    def pha_editors() -> list[dict]:
        """List the configured editor (text) models."""
        return [{"id": eid, "description": e.description or "", "model": e.model,
                 "base_url": e.base_url}
                for eid, e in sorted(cfg.editors.items())]

    @mcp.tool()
    def pha_encoders(document_relpath: str) -> list[dict]:
        """List the encoders that apply to a document in the dropbox.

        Args:
            document_relpath: path of the document relative to the dropbox,
                e.g. "collections/pfister-notices/...t1.pdf".
        """
        from .sidecar import resolve_stages
        from pathlib import Path
        p = (cfg.dropbox / document_relpath).resolve()
        stem = p.stem
        parent = p.parent
        # Resolve through the sidecar, exactly like the encode pass: an explicit
        # `encoders:` list (including `encoders: []`) wins over discovery, so
        # this listing cannot name an encoder that will not run.
        res = resolve_stages(cfg, parent, stem=stem, sidecar_stem=stem)
        out: list[dict] = []
        for e in res["encoders"]:
            f = e.get("path")
            if not f:
                continue
            try:
                shown = str(Path(f).resolve().relative_to(cfg.dropbox.resolve()))
            except ValueError:
                shown = str(f)
            out.append({"file": shown, "id": e.get("id"),
                        "model": e.get("model_ref") or e.get("model"),
                        "pages": e.get("pages")})
        return out

    @mcp.tool()
    def pha_collection_config(document_relpath: str) -> dict:
        """Resolved palaeographer, editor, and prompt for a document/collection.

        Args:
            document_relpath: path relative to the dropbox, e.g.
                "collections/letters-from-missons" (a collection dir) or a
                specific file inside it.
        """
        from .sidecar import resolve_stages
        from pathlib import Path
        p = (cfg.dropbox / document_relpath).resolve()
        # ONE resolution for every caller: this tool, pha_collection_status and
        # the CLI all go through sidecar.resolve_stages. Hand-rolling the
        # sidecar-vs-legacy precedence here is what let the two config tools
        # disagree about a pha.yaml-configured collection.
        sel_dir, stem = (p, None) if p.is_dir() else (p.parent, p.stem)
        res = resolve_stages(cfg, sel_dir, stem=stem, sidecar_stem=stem)
        return {
            "document": document_relpath,
            "palaeographer": res["palaeographer"],
            "editor": res["editor"],
            "prompt_source": res["prompt_source"],
            "prompt": res["prompt"],
            "encoders": res["encoders"],
            "problems": res["problems"],
        }

    @mcp.tool()
    def pha_get_archive() -> dict:
        """Diagnostic: the server's effective archive_dir and the data paths it
        owns (dropbox, library, renders, db), plus whether the documents
        registered in the DB still exist on disk.

        Use this to debug a scan that is finding 0 documents (e.g. an
        archive_dir / dropbox path mismatch, or files that were moved/removed)."""
        import os
        conn = db.connect(cfg.db_path, readonly=True)   # query tool: no DDL on connect
        try:
            docs = db.list_documents(conn, limit=10000)
        finally:
            conn.close()
        return {
            "archive_dir": str(cfg.archive_dir),
            "dropbox": str(cfg.dropbox),
            "library": str(cfg.library),
            "renders": str(cfg.renders),
            "bin": str(cfg.bin),
            "db": str(cfg.db_path),
            "dropbox_index": list(cfg.dropbox.rglob("*.pdf"))[:10] if cfg.dropbox.exists() else [],
            "documents": [
                {"id": d["id"], "filename": d["filename"],
                 "recorded_path": d["path"],
                 "file_on_disk": os.path.exists(d["path"])}
                for d in docs
            ],
        }

    @mcp.tool()
    def pha_get_dropbox() -> dict:
        """DEPRECATED alias for pha_get_archive (kept for existing clients)."""
        return pha_get_archive()

    @mcp.tool()
    def pha_collection_status(collection: str | None = None) -> list[dict]:
        """Status report, grouped by collection, for the remote dropbox.

        For each collection (or just `collection` if given, e.g.
        "collections/pfister-notices") returns its documents with:
          - config status: the RECORDED palaeographer/editor/encoder (the models
            used when the last pass ran) and the LIVE/RESOLVED ones — resolved
            with the SAME precedence the pipeline uses (a `pha.yaml` sidecar,
            else the legacy palaeographer/editor selection files, else the
            configured default) — so you can see if a config change is pending;
          - progress: pages done / total;
          - stage: which pipeline passes have run (transcribed / edited /
            encoded / embedded) and which have not.

        A document in the same directory as the dropbox root is reported under
        "(root)"; collections are the subdirectories of collections/.
        """
        conn = db.connect(cfg.db_path, readonly=True)   # query tool: no DDL on connect
        try:
            docs = db.list_documents(conn, limit=10000)
            # per-doc done-page counts in one query
            counts = {}
            for row in conn.execute(
                "SELECT document_id, COUNT(*) n FROM pages WHERE status='done' GROUP BY document_id"
            ).fetchall():
                counts[row["document_id"]] = row["n"]
            stats = db.chunk_stats(conn)  # per-doc chunks / embedded chunks
        finally:
            conn.close()
        from collections import OrderedDict
        from .sidecar import resolve_stages
        from pathlib import Path

        def stage(doc) -> list[str]:
            s = []
            if doc["status"] == "done" or doc["palaeographer"]:
                s.append("transcribed")
            if doc["editor"]:
                s.append("edited")
            if doc["encoder"]:
                s.append("encoded")
            cs = stats.get(doc["id"], {"chunks": 0, "embedded": 0})
            if cs["chunks"] and cs["embedded"] == cs["chunks"]:
                s.append("embedded")
            return s

        groups: "OrderedDict[str, list]" = OrderedDict()
        for d in docs:
            rel = d["dir_path"] or "(root)"
            groups.setdefault(rel, []).append(d)

        out = []
        for rel, ds in groups.items():
            if collection and rel != collection:
                continue
            items = []
            for d in ds:
                p = (cfg.dropbox / (d["dir_path"] or "") / d["filename"])
                sel_dir = p.parent if p.exists() or d["dir_path"] else cfg.dropbox
                # recorded config:
                rec = {"palaeographer": d["palaeographer"],
                       "editor": d["editor"], "encoder": d["encoder"]}
                # resolved (live) config: explicit selection, else the
                # effective default that would actually run.
                # Resolve the LIVE config with the SAME helper the pipeline uses
                # (`sidecar.resolve_stages`): a pha.yaml sidecar (nearest-wins,
                # including a document-level <stem>.pha.yaml) takes precedence
                # over the legacy palaeographer/editor selection files, and only
                # then does the configured default apply. Resolving with the
                # legacy resolvers alone reported every pha.yaml-configured
                # collection as the default palaeographer with no editor.
                try:
                    res = resolve_stages(cfg, sel_dir, stem=Path(d["filename"]).stem)
                    rpal, red = res["palaeographer"], res["editor"]
                    eff_pal = rpal["id"] or cfg.active_palaeographer
                    pal_src = rpal["source"] or "config default (vision.palaeographer)"
                    pal_model = rpal["model_ref"]
                    ed_id, ed_src, ed_model = red["id"], red["source"], red["model_ref"]
                    enc_names = [e["id"] for e in res["encoders"]]
                    problems = res["problems"]
                except Exception:
                    eff_pal, pal_src, pal_model = None, None, None
                    ed_id, ed_src, ed_model, enc_names, problems = None, None, None, [], []
                total = d["page_count"] or 0
                done = counts.get(d["id"], 0)
                # render phase: how many page images have been rendered to the
                # cache dir vs how many transcripts exist. If rendered > done,
                # the scan is (or was) in the render phase.
                render_dir = cfg.renders / d["sha256"]
                rendered = 0
                if render_dir.is_dir():
                    try:
                        rendered = len([f for f in render_dir.glob("p*.jpg")
                                        if f.name[1:-4].isdigit()])
                    except OSError:
                        rendered = 0
                if done >= total and total:
                    phase = "complete"
                elif rendered >= total and total:
                    phase = "transcribing"   # all pages rendered, not yet transcribed
                else:
                    phase = "rendering"      # fewer renders than pages
                items.append({
                    "document_id": d["id"],
                    "filename": d["filename"],
                    "status": d["status"],
                    "progress": {"pages_done": done, "pages_total": total,
                                 "fraction": round(done / total, 3) if total else None},
                    "render": {"pages_rendered": rendered, "pages_transcribed": done,
                               "phase": phase,
                               "render_dir": str(render_dir)},
                    "index": {"chunks": stats.get(d["id"], {}).get("chunks", 0),
                              "embedded": stats.get(d["id"], {}).get("embedded", 0)},
                    "config_recorded": rec,
                    "config_resolved": {"palaeographer": eff_pal,
                                        "palaeographer_model": pal_model,
                                        "palaeographer_source": pal_src,
                                        "editor": ed_id,
                                        "editor_model": ed_model,
                                        "editor_source": ed_src,
                                        "encoders": enc_names,
                                        "problems": problems},
                    "stage": stage(d),
                })
            out.append({"collection": rel, "documents": items})
        return out

    return mcp


def main(transport: str = "stdio", host: str = "127.0.0.1", port: int = 8010) -> None:
    cfg = Config.load()
    # An MCP client launches this with whatever cwd it happens to have (often
    # "/") and with no TTY, so the CLI's interactive fresh-install guard never
    # runs here — and `ensure_dirs()` below MUST NOT be reached with an
    # unconfigured archive, or it would create a dropbox/library/renders/... tree
    # under the filesystem root. Say what is missing and stop. This was the
    # "MCP wrapper runs from / with no PHA_HOME" failure: Config.load used to
    # seed "/models" and die with PermissionError before anything could report.
    if cfg.archive_unconfigured():
        print(
            "error: no pha archive is configured for the MCP server.\n"
            f"  project root: {cfg.root}\n"
            f"  archive:      {cfg.archive_dir}\n"
            "Point pha at one, in order of precedence:\n"
            "  - PHA_ARCHIVE_DIR (or PHA_HOME) in the MCP client's environment,\n"
            "  - `pha set archive-dir --global <path>` for this machine, or\n"
            "  - `pha set archive-dir <path>` in the pha project directory.\n"
            "Refusing to start with an archive it does not own.",
            file=sys.stderr,
        )
        raise SystemExit(2)
    cfg.ensure_dirs()
    mcp = make_server(cfg)
    if transport == "sse":
        mcp.run(transport="sse", host=host, port=port)
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
