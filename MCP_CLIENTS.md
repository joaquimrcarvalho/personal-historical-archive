# Connecting agents to the archive (MCP)

The archive exposes search, ingestion, upload, and configuration through an
MCP server. An MCP-capable agent (Claude Desktop, Cursor, Claude Code, the
`mcp` CLI / MCP Inspector, …) can connect to it and, with plain language,
query a manuscript corpus, upload documents, and configure how documents are
processed (palaeographer / editor / encoder).

## Tools available to the agent

| tool | purpose |
| --- | --- |
| `pha_search(query, mode, limit, collection, allow_embed, source, encoder, record_kind, fields, ignore_case)` | ranked passages — hybrid (keyword+semantic, default), keyword, semantic; source (pages, records, notes, or all — `all` is the default and includes the archive's notes), collection, encoder, record-kind and exact field filters are optional. Returns `{mode, query, results, note}` (the same shape as `pha search --json`): a note hit is `kind: "note"` with `note`/`title`/`path` and no document id — the researcher's own earlier conclusion, not evidence; `note` explains any degradation, e.g. hybrid falling back to keyword while a scan holds the embedding server (`allow_embed: true` to force it) |
| `pha_get_document(document_id, max_chars)` | metadata + full extracted per-page text |
| `pha_get_page(document_id, page_no, include_image)` | all versions of one page: transcribed, edited (per editor), `encoded` (always a list; each item has a parsed `data` object; records that START on this page), and the cached page image as base64 |
| `pha_records(document_id, encoder, kind, collection, field, ignore_case, limit, offset)` | browse encoder records with no text query: filters combine, `field` is one exact `NAME=VALUE` match (e.g. `place=Malaca`), `document_id`/`encoder`/`kind`/`collection` narrow the set, page-grounded records carry `page_no`. Returns `{total, limit, offset, records:[{id, document_id, filename, collection, path, page_no, encoder, kind, created_at, data}]}` with parsed `data`; reads the DB directly, so it works without rebuilding the record index |
| `pha_list_documents(status, limit, collection)` | browse the archive |
| `pha_upload(kind, name, content_b64, replace, merge)` | put a file into the dropbox (send base64 bytes) |
| `pha_get_archive()` | diagnostic: effective archive_dir + its dropbox/library/renders/bin/db paths, and whether each registered doc's file exists on disk |
| `pha_remove_document(document_id, mode, dry_run, force)` | remove ONE document: `mode="bin"` (default) moves its dropbox payload + library folder to the archive bin and clears the index (reversible); `"purge"` deletes the files for good; `"keep-files"` clears only the index |
| `pha_bin_list()` | list the reversible removals parked in `<archive>/bin/` (batch id, documents, paths) |
| `pha_bin_restore(batch, document_ids, dry_run, force)` | move one bin batch's files back to their original locations; the DB row is not resurrected, so run `pha_scan_now()` afterwards |
| `pha_move_document(document_id, dest, dry_run, force, carry_config)` | move a processed document to another dropbox directory IN PLACE (same id; pages/chunks/edits/records/renders survive) instead of making the next scan re-extract it. Refused if the destination would resolve a different processing route; `carry_config=true` pins the current route in a `<stem>.pha.yaml` beside it, `force=true` accepts the change |
| `pha_palaeographers()` | list configured vision (palaeographer) models and the active default |
| `pha_editors()` | list configured text (editor) models |
| `pha_encoders(document_relpath)` | list the encoder files that apply to a document |
| `pha_collection_config(document_relpath)` | resolved palaeographer / editor / prompt for a document or collection |
| `pha_collection_status(collection)` | per-collection status report: documents with recorded vs resolved pal/editor/encoders, progress (pages done/total), pipeline stage (transcribed / edited / encoded), and render phase (rendering / transcribing / complete) |
| `pha_scan_now()` | ingest files that were dropped / uploaded into the dropbox |
| `pha_extraction_status()` | ingestion summary |
| `pha_handoff_status()` | documents lent to another machine (`pha handoff`): hand-off id, worker, state, age and the documents — read-only; applying a returned result is a CLI step (`pha handoff fetch`) |
| `pha_schema()` | real SQLite schema: columns per table + the foreign-key joins (read this before writing your own SQL) |

## Requirements

- Python + the venv with this package installed: `.venv/bin/pha` (see README →
  New machine setup). Paths below assume the project lives at
  `/path/to/personal-historical-archive` — use your real path on each machine.
- **Already running pha on this machine? Don't reconstruct the paths by hand.**
  The archive itself records them: `<archive>/pha-location.md` and
  `<archive>/.pha/location.json` (`mcp.stdio` / `mcp.sse` are ready to paste into
  a client config, with the right `command`, `args` and both env vars; the JSON
  is written and refreshed on every pha run). It is machine-local and
  gitignored, so it describes ONLY the machine that last ran pha there — if it
  is absent, pha has never run in that directory on this machine.
- For **search** (hybrid/semantic) an embedding model must be served — e.g. LM
  Studio `text-embedding-nomic-embed-text-v1.5` on `http://127.0.0.1:1234`.
  Keyword search works without it.
- For **pha_scan_now** the configured palaeographer (vision model) must be
  served — e.g. LM Studio `qwen/qwen3-vl-8b`.
- Set `PHA_HOME` so the server finds `config.yaml` regardless of where the
  client launches it: `PHA_HOME=/path/to/personal-historical-archive`.
- Point pha at the archive data root **once for this machine**:
  `pha set archive-dir --global /path/to/archive`. That writes the per-user
  settings (`~/.config/pha/config.yaml`; `%APPDATA%\pha\config.yaml` on
  Windows), which pha finds even when the client launches it from an arbitrary
  working directory such as `/`. Inside a pha **project** you can instead run
  `pha set archive-dir /path/to/archive` (this project's `config.yaml`), or set
  `PHA_ARCHIVE_DIR` in the client's `env` — it wins over both.
- An MCP client often starts the server with no useful working directory. pha
  therefore **refuses to serve an unconfigured archive** instead of creating
  one wherever it happens to run; if the client log shows *"no pha archive is
  configured for the MCP server"*, do one of the three things above.

---

## Local connection (stdio — one client on the same machine)

### Claude Desktop (macOS)
Edit `~/Library/Application Support/Claude/claude_desktop_config.json`:

```json
{
  "mcpServers": {
    "personal-historical-archive": {
      "command": "/path/to/personal-historical-archive/.venv/bin/python",
      "args": ["-m", "personal_historical_archive", "mcp"],
      "env": { "PHA_HOME": "/path/to/personal-historical-archive" }
    }
  }
}
```
Restart Claude Desktop — the `pha_*` tools appear under MCP tools.

### Cursor
Project `.cursor/mcp.json` (or Settings → MCP → Add):

```json
{
  "mcpServers": {
    "personal-historical-archive": {
      "command": "/path/to/personal-historical-archive/.venv/bin/python",
      "args": ["-m", "personal_historical_archive", "mcp"],
      "env": { "PHA_HOME": "/path/to/personal-historical-archive" }
    }
  }
}
```

### Claude Code (CLI)
```bash
claude mcp add personal-historical-archive \
  --env PHA_HOME=/path/to/personal-historical-archive -- \
  /path/to/personal-historical-archive/.venv/bin/python \
  -m personal_historical_archive mcp
```

### MCP Inspector (debug/try manually)
```bash
npx @modelcontextprotocol/inspector \
  /path/to/personal-historical-archive/.venv/bin/python \
  -m personal_historical_archive mcp
```

---

## Machine-to-machine (remote): connect an agent on machine A to the archive on machine B

The archive (documents, dropbox, models) lives on **machine B**; you want an
agent on **machine A** to search it, add documents, and configure processing.

### 1. On machine B — start the MCP server over the network

Bind to a reachable interface (not just `127.0.0.1`) and choose a port:

```bash
cd /path/to/personal-historical-archive
pha set archive-dir /path/to/archive          # one-time; B's own archive dir
pha mcp --transport sse --host 0.0.0.0 --port 8010
```

Notes / security:
- **Port 8010, not 8000.** `--port` already defaults to 8010. 8000 is the first
  port another local MCP server or dev server grabs (Zotero's MCP agent,
  `python -m http.server`, most web frameworks), and a server that cannot bind
  dies at startup with `[Errno 48] address already in use` — which reads like
  "the MCP server keeps dying". If 8010 is taken too, choose another port and
  use it consistently in the URLs below.
- `pha mcp` uses this machine's `config.yaml`, `.env`, and models. The remote
  agent drives **B's** dropbox and B's LM Studio — nothing runs on A.
- There is **no authentication**. Bind to a private/LAN address or run behind
  a VPN/SSH tunnel. On macOS, bind to your LAN IP (e.g. `192.168.1.20`) rather
  than `0.0.0.0` to limit exposure; or use an SSH tunnel:

```bash
# machine A: SSH tunnel to B, forwards local 8010 -> B's 8010
ssh -N -L 8010:127.0.0.1:8010 user@<machineB>
```
Then point the client at `http://127.0.0.1:8010/sse`.

### 2. On machine A — point your agent's MCP client at B

- **Claude Desktop / Cursor**: MCP does not natively expose remote SSE servers
  in every client. Use the **MCP Inspector** or a terminal, or a browser-based
  MCP client that supports SSE URLs. Point it at:
  ```
  http://<machineB>:8010/sse
  ```
- **Claude Code (CLI)** supports remote MCP via a URL:
  ```bash
  claude mcp add personal-historical-archive remote \
    --transport sse --url http://<machineB>:8010/sse
  ```
- If the client only accepts stdio `command`, put a tiny wrapper on A that
  proxies to B, or use the `mcp` CLI:
  ```bash
  npx @modelcontextprotocol/inspector \
    --transport sse --url http://<machineB>:8010/sse
  ```

### 3. Machine A has no local models / dropbox

Because the server runs on B, the agent on A needs **only an MCP connection** —
no LM Studio, no dropbox, no `pha` install on A. All model calls happen on B.

---

## Uploading documents from another machine

An agent on A pushes a document/collection/selection-file into **B's** dropbox
with `pha_upload`. Files travel as base64 bytes; only single files are
transferred per call (for a folder, upload its files one by one, or zip).

- **A single document file** (PDF/image):
  ```
  pha_upload(kind="document", name="letters-1894.pdf",
             content_b64="<base64>")
  → B:/dropbox/documents/letters-1894.pdf
  ```
- **A document folder of page images**: upload each image under
  `documents/<name>/...`:
  ```
  pha_upload(kind="document", name="documents/ms123/p01.jpg", content_b64="…")
  ```
- **A collection file**: place it under the collection:
  ```
  pha_upload(kind="collection", name="COLX/source1.pdf", content_b64="…")
  ```
- Same `replace`/`merge` policy as `pha upload`; it refuses if the target
  exists unless `replace=True` / `merge=True`.

After uploading, run `pha_scan_now()` to ingest the new files.

---

## Setting palaeographers, editors and encoders from another machine

Configuration is three layers: **model-interface** files (`models/*.md`),
**content-rule** files (`palaeographers/`, `editors/`, `encoders/` — id = file
stem, front matter = `model:` ref + stage params, body = prompt), and a
per-document/collection **`pha.yaml` sidecar** (or the legacy plain
`palaeographer` / `editor` selection files) next to the documents. A remote
agent configures these on B with the config helpers + `pha_upload`.

### Inspect current configuration (read)

```python
pha_palaeographers()                  # list palaeographers + active default
pha_editors()                         # list editors
pha_encoders("collections/COLX/doc.pdf")  # encoder files that apply
pha_collection_config("collections/COLX")# resolved pal/editor/prompt for a collection
```

### Select a palaeographer / editor for a collection

Write a **`pha.yaml` sidecar** in B's dropbox with `pha_upload`:

```python
# for the collection collections/COLX:
sidecar = """palaeographer:
  rules: portuguese-secretary
  model: minimax-m3          # optional vision-model override
editor:
  rules: generic
"""
pha_upload(kind="document", name="collections/COLX/pha.yaml",
           content_b64=base64(sidecar))
```
The legacy plain `palaeographer` / `editor` files (one id each) still work as a
fallback. After that, `pha_collection_config("collections/COLX")` shows the new
resolved palaeographer/editor. Run `pha_scan_now()` to (re)extract with the
new settings.

### Add a new palaeographer / editor / encoder definition

The model-interface files (`models/*.md`) and content-rule files
(`palaeographers/*.md`, `editors/*.md`) live at the **project root** (or the
archive root), outside the dropbox, so `pha_upload` cannot write them
directly (it is scoped to the dropbox for safety). Two ways a remote agent
adds one:

- **Ask on the archive machine** (the one running the server) to run
  `pha editor` / `pha palaeographer` setup, or to copy a `*-sample.md` into
  the folder — e.g. the operator runs: `cp palaeographers/_sample.md
  palaeographers/my-hand.md` and edits it.
- Or stage the definition **inside** the dropbox (e.g. under a temporary
  folder) with `pha_upload`, then have an operator move it into
  `palaeographers/` on the archive machine. Keep API keys as `${ENV}`
  placeholders (`pha key --set VAR` stores the secret on the archive
  machine) — never commit a resolved key.

Uploading a definition **file** as a dropbox **payload** and then placing it is
the safe pattern; avoid paths with `..` that escape the dropbox.

**Encoder** definition files, by contrast, live *inside* the dropbox (one per
structure type in `collections/COLX/encoders/`), so a remote agent can upload
them directly:

```python
pha_upload(kind="collection", name="collections/COLX/encoders/letters.md",
           content_b64=base64(encoder_front_matter + "\n" + prompt))
```
`pha_encoders("collections/COLX/doc.pdf")` then lists it.

---

## Suggested agent workflow

1. `pha_extraction_status()` — what is ingested.
2. `pha_list_documents(status="processing")` / browse.
3. `pha_upload(...)` + `pha_scan_now()` — add a document/collection.
4. `pha_palaeographers()` / `pha_editors()` / `pha_encoders()` /
   `pha_collection_config(...)` — see or set how a collection is processed.
5. `pha_search("…", collection="…")` — find relevant passages.
6. `pha_get_document(id)` — read the full extracted text of the best hit.

---

## SQL schema (before writing your own queries)

The archive is SQLite. If you bypass the `pha_*` tools and query
`data/archive.db` directly, call `pha_schema()` (or
`SELECT * FROM sqlite_master`) to get the REAL column names — do not guess
them. Common gotchas:

- **`pages` links to a document via `document_id`** (NOT `doc_id`). It holds
  `id`, `document_id`, `page_no`, `raw_text`, `status`, `error`,
  `source_name`, `reviewed_at`, `exported_at`. It has **no `path` and no
  `sha256`**.
- **`path` and `sha256` live on `documents`** (`id`, `filename`, `path`,
  `sha256`, `size_bytes`, `mtime`, `kind`, `page_count`, `status`,
  `prompt_source`, `dir_path`, `palaeographer`, `editor`, `encoder`,
  `created_at`, `updated_at`).
- **`page_edits`** keys on `(page_id, editor)` and holds the edited `text`
  and `raw_sha`, plus `status`, `error`, `updated_at`, `reviewed_at`,
  `exported_at`.
- The foreign-key joins you will need:
  - `pages.document_id -> documents.id` (page → its document)
  - `page_edits.page_id -> pages.id` (edited text → the page)
  - `chunks.document_id -> documents.id` and `chunks.page_id -> pages.id`
  - `records.document_id -> documents.id` (encoded structured records)

Example — pages with their document's path/sha256:

```sql
SELECT p.id, d.filename, d.path, d.sha256, p.page_no, p.status
FROM pages p JOIN documents d ON d.id = p.document_id
LIMIT 10;
```

---

## Notes

- **`pha` is not on PATH?** On a shared/archive machine `pha` is often installed
  inside a virtualenv that isn't activated, so a bare `pha` fails with
  "command not found". Do NOT guess a path. Run `command -v pha`; if empty,
  call it by its venv's full path (e.g. `personal-historical-archive/.venv/bin/pha status`,
  `.../.venv/bin/pha reindex`) or install it globally with
  `uv tool install --editable .` so plain `pha` works in every shell.
  See README.md → "Troubleshooting: `pha` not on PATH".
- **`pha` reports "No pha archive is configured or found"** — fresh install,
  no `archive_dir` set. Don't guess; point it at the real archive with
  `pha set archive-dir <path>` (or create one:
  `pha init-archive ~/pha-home && pha set archive-dir ~/pha-home`). It stops rather
  than running against an empty default DB.
- **One local model at a time.** On machine B LM Studio holds a single model;
  `pha scan` and `pha edit` share a lock and never run concurrently. The
  remote agent should not start `pha_scan_now` while a `pha edit` job is
  running on B.
- **Remote models don't compete** with B's local LM Studio (e.g. a
  MiniMax editor runs over its own API).
- **Dropping a raw file via `pha_upload` does not require writing to the dropbox
  from A** — the bytes are written on B, so A needs no access to B's disk.
