# personal-historical-archive (pha)

> [!TIP]
> **For human historians:** this README is the technical reference. If you
> just want to get your documents into the archive and ask your AI assistant
> questions about them, head to
> **[HISTORIANS_README.md](HISTORIANS_README.md)** — a step-by-step guide
> written for historians, no terminal experience needed. Everything here also
> works from there, through your agent.

A local research archive for **historical documents — manuscripts, old books,
maps, and more — as PDFs and images**: drop files into a folder, a **vision
model (a *palaeographer*)** reads each page and transcribes it, an optional
**text model (an *editor*)** can then modernize or translate the transcriptions
and refine the named entities, an optional **encoder** turns the transcriptions
into structured records (e.g. letter from/to/date/place), everything is indexed,
and any LLM can search the corpus through an **MCP server**.

The key design choice: text extraction is done with a **vision model and an
optional per-file custom prompt** (not with plain OCR). For historical
documents — where low-quality embedded OCR text is common — a model that
"reads" the page image with instructions tailored to the document's structure
gives far better results, and you control the prompts per document. Then an
**editor** (a different, text-only model, possibly remote) transforms the
faithful transcription — modernizing spelling, translating, and correcting the
named entities that get indexed. Finally an **encoder** (another text model,
possibly remote) reads the whole concatenated document text and returns
structured records grounded to the page each one starts on.

```
 dropbox/documents/*.pdf, *.png, ...        individual documents
 dropbox/collections/COLX/*, ...            collections of sources
     │  (optional prompts: <stem>.prompt.md next to a file,
     │   or prompt.md inside a directory → applies to everything under it)
     ▼
 ┌─────────────────────── watcher / `pha scan` ───────────────────────┐
 │  1. render pages → JPEG (200 dpi, long edge ≤ 1800 px)             │
 │  2. per page: palaeographer (vision) transcribes the page          │
 │     with the resolved prompt (local or remote model)               │
 │  3. optional editor (text model): modernize/translate, refine      │
 │     named entities, keep footnotes separate — `pha edit`           │
 │  4. optional encoder (text model): structured records from the     │
 │     concatenated document text, grounded to start pages — `pha encode`
 │  5. per page text stored in SQLite + per-page files in library/    │
 │  6. chunk (2000 chars) → embeddings → FTS5 + vector index          │
 └────────────────────────────────────────────────────────────────────┘
     │
     ▼
 SQLite (data/archive.db) ──► `pha search` (hybrid keyword+semantic,
     ▲                           optional --collection filter)
     └────────────────────────── FastMCP server: pha_search / pha_records /
                                 pha_get_document / pha_list_documents /
                                 pha_scan_now / pha_extraction_status
```

**How the phases and their configuration files fit together:**
[PIPELINE.md](PIPELINE.md). **Running pha on two computers** — the heavy models
on a bigger machine, or handing a document out to be processed elsewhere:
[MULTI_COMPUTER.md](MULTI_COMPUTER.md).

---

## Requirements

- macOS / Linux / Windows, Python ≥ 3.11 (managed with [uv](https://docs.astral.sh/uv/))
- Any **OpenAI-compatible model server** (tested with **LM Studio**, default):
  - a **vision model** (palaeographer) for reading pages — e.g. `qwen/qwen3-vl-8b`
  - an **embedding model** for semantic search — e.g.
    `text-embedding-nomic-embed-text-v1.5` (LM Studio catalog) or
    `nomic-embed-text` (Ollama)
  - a **text model** (editor, optional) for modernizing/translating — e.g.
    `amalia-9b-0626-dpo` (LM Studio) or any remote OpenAI-compatible model
- Runs locally by default; **remote OpenAI-compatible models** (e.g. MiniMax)
  are supported for palaeographers and editors via an API key
  (`pha key --set` stores it in the OS secret store).
- **Model interface, content rules, and per-collection selection are three
  separate layers.** A `models/<id>.md` file holds the pure model interface
  (`base_url`, `model`, `api_key`, `api_style`, `thinking`, `max_vision_px`,
  `vision_jpeg_quality`, `context_tokens`); a `palaeographers/`, `editors/` or
  `encoders/<id>.md` file holds **content rules only** (no model); a
  `pha.yaml` sidecar pairs each stage's `rules` with its `model` (both
  required) per document/collection. Run `pha migrate-config` to split legacy
  files that still inline their interface.
  - `api_style: openai` (default — `/chat/completions`, works with LM Studio,
    Ollama, vLLM, OpenAI, OpenRouter, ...) **or** `anthropic`
    (`/anthropic/v1/messages`; needed for MiniMax, whose OpenAI-compatible
    endpoint silently drops `image_url` blocks — the image goes as a
    plain-text data URI);
  - `max_vision_px` + `vision_jpeg_quality` (model) are now applied on EVERY
    vision call regardless of wire format: the page image is resized to
    ≤`max_vision_px` and re-encoded at `vision_jpeg_quality` before it is
    sent. Lower `vision_jpeg_quality` (e.g. 55) keeps full resolution at a
    fraction of the token cost;
  - `context_tokens` (model) — the model's input window; the encoder's
    single-pass/chunked decision derives from it (~4 chars/token, override
    with `max_input_chars`). MiniMax M2.5 = 200000; a local 7B might be 32768;
  - `timeout_s` is per-stage (on the palaeographer/editor/encoder file), not
    on the model — vision defaults to 900s, text to 300s.
  - `deadline_s` (also per-stage, next to `timeout_s`) is a **wall-clock
    ceiling on ONE model request**, enforced by pha. `timeout_s` is httpx's
    per-OPERATION timeout, and a provider that trickles keep-alive bytes resets
    it on every byte — so a request whose answer never arrives could otherwise
    sit for hours (measured: ~6 h 30 and ~4 h 17 on cloud-vision volumes). The
    two are complementary: `timeout_s` still bounds a *silent* connection (no
    byte at all), `deadline_s` bounds the *trickle*. Default: `2 × timeout_s`,
    at least 60s; set it explicitly to tune, or `0` to disable the ceiling. When
    it expires, the page is **abandoned for that pass**, named in the output and
    retried by the next `pha scan`/`pha edit` (never recorded as a page
    failure). See `enhancements/pha-request-stall-timeout-bug-report.md`.

## Quickstart

```bash
# 1. environment — recommended: install `pha` as a GLOBAL tool so it is
#    available in every shell / for every agent (no venv activation needed).
#    `uv` puts the `pha` command in ~/.local/bin, which is already on PATH.
curl -LsSf https://astral.sh/uv/install.sh | sh
cd personal-historical-archive
uv tool install --editable .        # symlinks `pha` into ~/.local/bin
pha --help                          # sanity check (plain `pha` works everywhere)

#    (Development only: to also run the test suite use a dev venv instead —
#    `uv venv --python 3.12 .venv && uv pip install --python .venv/bin/python -e .`
#    — and keep the global tool only if you want it everywhere too.)

# 2. start LM Studio, load qwen/qwen3-vl-8b (+ an embedding model),
#    and start the local server (default port 1234). Check config.yaml.

# 3. drop manuscripts into dropbox/ and extract
pha scan                            # one-shot (whole dropbox)
pha scan --path collections/COLX    # only a specific collection/subpath
pha scan --watch                    # keep watching the dropbox

# 4. search
pha search "doação de Évora ao mosteiro"
pha search "alfange" --mode keyword
pha search "monastery donation charter" --mode semantic
pha search "padroado" --force      # embed even while a scan uses the embed server
pha search --source records --record-kind letter --field from=Xavier   # structured records
pha records --encoder letters --kind letter    # browse encoder output (no query, no model)
pha search "Timor" --source notes  # only the notes/ folder — what you already concluded
# every hit prints its library page file + a shortcut to read the full page:
pha page 12 37              # full raw transcription of doc 12, page 37
pha page 12 37 --edited     # the edited (modernized/translated) variant
pha page NAME 37 --json     # structured output for agents (slug/rel_path/render/variants + encoded records)

# 5. cite a page durably (stable slug + the exact filled variant)
pha cite 12 37 --edited     # paste-ready; survives a re-scan (no date, no hash)
pha serve                   # read-only viewer: /doc/<slug>/p037 (image + text)

# 6. MCP server (stdio)
pha mcp
```

> [!TIP]
> **`pha` is not on PATH?** Don't guess a path. Run `command -v pha`. If it's
> empty, either install it globally (`uv tool install --editable .`) or call it
> by its venv's full path, e.g. `.venv/bin/pha status`. See
> [Troubleshooting: `pha` not on PATH](#troubleshooting-pha-not-on-path) below.

> [!NOTE]
> **First run / no archive yet?** On a fresh install pha detects that no
> archive is configured and asks where your archive is: point at an existing
> one (`pha set archive-dir <path>`) or create a new one under `~/pha-home`
> (Windows: `%USERPROFILE%\pha-home`). It will NOT silently run against an empty
> default database. This only triggers when no archive is configured *and* the
> default holds no documents — existing archives are never disturbed.

### New machine setup

To set this project up on a fresh machine (or another Mac), from scratch:

```bash
# 1. clone (defaults to the `main` branch — the base branch)
git clone https://github.com/joaquimrcarvalho/personal-historical-archive.git
cd personal-historical-archive

# 2. environment (uv-managed Python)
curl -LsSf https://astral.sh/uv/install.sh | sh
# Recommended: install `pha` as a global tool -> available in every shell /
# agent via ~/.local/bin (already on PATH). No venv activation, ever.
uv tool install --editable .
pha --help
# Alternative (dev venv, for running the test suite): keep `.venv` and call
# `pha` through it instead:
#   uv venv --python 3.12 .venv
#   uv pip install --python .venv/bin/python -e .
#   PHA=.venv/bin/pha      # full path so it works in fresh / non-interactive shells
#   # or: export PATH="$PWD/.venv/bin:$PATH"  (only lasts for the one shell)

# 3. point at your ARCHIVE directory (a single self-contained data root:
#    documents + model definitions + generated output). Two ways:
#    - create a NEW archive from scratch (default structure + AGENTS.md +
#      .gitignore + zero-config defaults):
#      pha init-archive /path/to/new-archive
#    - or point at an existing archive (records it in config.yaml):
#      pha set archive-dir /path/to/your/archive
#      (or interactively: run `pha set archive-dir` and type the path when asked)
#    Equivalent: set the PHA_ARCHIVE_DIR env var for one run (it takes
#    precedence over everything), or edit paths.archive_dir in config.yaml.
#    Note the full precedence: environment > a legacy PHA_ARCHIVE_DIR line in
#    a gitignored .env > paths.archive_dir in config.yaml > the default "."
#    (the project dir). The legacy .env line outranks config.yaml on purpose —
#    the shipped config.yaml carries `archive_dir: .` as a default, so treating
#    that as authoritative would move every pre-existing .env user's archive.
#    `pha set archive-dir` writes paths.archive_dir AND removes the legacy .env
#    line, which is what makes the file pointer effective.
#    Defaults to the project dir, so a fresh clone works with zero config:
#    palaeographers/, editors/ and encoders/ are seeded with a default that
#    uses qwen/qwen3-vl-8b on LM Studio.
#    (If you chose the dev-venv fallback above, replace `pha` with `$PHA`.)
#
#    WHICH ARCHIVE AM I USING? `pha info` prints the resolved archive plus an
#    `archive_source` line saying WHY that one (environment / legacy .env /
#    config.yaml / the default) — check it before a long background job.
#    `pha info --json` adds `configured` (false = the project-root default, i.e.
#    no archive is configured and the default one is empty) and
#    `archive_source_kind` (`env`/`dotenv`/`config`/`default`) for callers that
#    must not string-match the prose. `pha info` never prompts and never creates
#    anything, so it is the safe way to ask.
#    `pha status` etc. also warn when a configured archive holds no documents
#    but another archive.db sits in a parent directory (the shape of a stale
#    pointer). The location itself lives in config.yaml (`paths.archive_dir`,
#    written by `pha set archive-dir`), and an explicit PHA_ARCHIVE_DIR in the
#    environment overrides it for a single run. In full: environment > legacy
#    .env line > paths.archive_dir in config.yaml > default "." (see the note
#    above on why the legacy line is checked first). An EMPTY value (an
#    `PHA_ARCHIVE_DIR=` left by a truncated file or a redirect) counts as unset
#    and warns — it never silently lands you on a different archive.

# 4. start LM Studio, load qwen/qwen3-vl-8b (or your palaeo model), and the
#    embedding model; start the local server on port 1234
pha key --set MINIMAX_API_KEY   # only if you use remote MiniMax editors

# 5. extract + search
pha scan
pha search "your query"
```

### Troubleshooting: `pha` not on PATH

`pha` is not on PATH when it was installed inside a virtualenv but that venv
is not activated and its `bin` dir is not exported into PATH (a very common
setup on a shared/archive machine). Do NOT guess or invent a path.

1. **Look in the archive first — it probably already knows.** Every pha run
   leaves a machine-local trace of where the tool lives on THIS machine:
   - `<archive>/pha-location.md` — plain language: the exact executable, the
     version, the source checkout, the MCP commands, and a PATH-proof fallback.
   - `<archive>/.pha/location.json` — the same record, machine-readable.

   Both are written by pha itself (refreshed on every run) and gitignored: they
   describe one machine, and a copied archive must not inherit them. The
   fallback always works — it needs neither PATH nor an activated venv, because
   it names the interpreter and passes the archive explicitly:
   ```bash
   PHA_ARCHIVE_DIR=/path/to/this-archive \
     /path/to/python -m personal_historical_archive status
   ```
   `pha info` prints the same tool fields (`pha_command`, `pha_version`,
   `pha_module_command`, `location_file`) once pha does run, and
   `pha version` prints the version, install kind and source checkout without
   needing an archive at all. Since the file is
   machine-local, a reinstall or a move can leave it stale — if the recorded
   path fails, use the interpreter form just above.
2. Confirm it is actually missing: `command -v pha` → if it prints nothing,
   `pha` is not on PATH.
3. If the archive carries no trace (pha has never run in that directory on this
   machine), find the real executable instead of guessing. It will be the `pha`
   file inside whichever Python venv it was installed into, e.g.:
   - project-local dev venv: `personal-historical-archive/.venv/bin/pha`
   - pipx/uv global tool: `~/.local/bin/pha` (or `~/.local/pipx/venvs/.../bin/pha`)
4. Then either:
   - **Recommended (permanent fix):** make it available everywhere:
     ```bash
     cd /path/to/personal-historical-archive
     uv tool install --editable .     # symlinks `pha` into ~/.local/bin
     pha status
     ```
     Now plain `pha` works in every shell and for every agent — no venv
     activation or PATH export needed.
   - Or, for the one command / one shell only: call it by its full path,
     e.g. `.venv/bin/pha status`, `.venv/bin/pha reindex`, etc. Never rely on
     `alias` (lasts one interactive shell only).

Model notes for a new machine:

- **Only ONE local model at a time.** LM Studio holds a single model in
  memory; loading two local models (e.g. qwen vision + amalia editor)
  concurrently causes swap/page-out that fills the disk and hangs the server.
  `pha scan` and `pha edit` share a lock, so they refuse to run at the same
  time. A palaeographer and editor that use the SAME local model (e.g. qwen
  for both on Pfister) keep one slot loaded. **Quit LM Studio when you are not
  ingesting** — its model page-out is the thing that eats disk space.
- **LM Studio + LM Link: model locality is not in the API.** `GET /v1/models`
  and `/api/v0/models` show ids and loaded state, but not whether an instance
  is local or on another LM Link device. Before a long `pha scan`/`pha edit`,
  read [`skills/lmstudio-model-locality/SKILL.md`](skills/lmstudio-model-locality/SKILL.md)
  and run `python3 skills/lmstudio-model-locality/scripts/lmstudio_locality.py --model <id>`;
  if the local copy exists but is not loaded, pre-load it under a unique
  identifier so the request cannot be routed to another machine.
  For the full picture, the source checkout also ships
  [`scripts/lmstudio_smoke.py`](scripts/lmstudio_smoke.py): `--list` prints
  every model as `this device` or `remote/unknown` together with its loaded
  state; a run with `--model-store /Volumes/SSD/models --archive-dir <archive>`
  proves the moved weights are on the mounted disk and that a local copy still
  does real embedding/vision work; `--pin-local` forces the local copy. It is a
  checkout-only dev tool (the wheel does not include `scripts/`).
- **Picking a palaeographer per collection**: put a `palaeographer` file (the
  model id) next to a document/collection;
  `dropbox/collections/COLX/palaeographer -> minimax-vl` for MiniMax, or
  `-> qwen-local-19-20c-books` for a local 19th–20th c. printed-book model.
- **Renders are a reading copy**: default `render_dpi: 72` is fast and
  adequate for printed books (qwen reads fine at 72 dpi). Bump it in
  `config.yaml` if your source needs more detail. Rendered page images are
  cached under `renders/<content-sha>/`, and that cache serves the *reader*
  (`pha serve`, the PHA view plugin, an agent asking to see a page) — not the
  palaeographer, which re-renders the pages it is about to read at the
  collection's `render_dpi`. So the cache may be reduced to a much smaller
  **reading resolution**: `render.reading_dpi` (collection `pha.yaml`) or
  `extraction.reading_dpi` (config.yaml), default **200**; `0`/`null` keeps
  full-resolution images. `pha render --status` reports the cache by resolution
  and the free disk, and `pha render --downscale --all` (add `--dry-run`)
  reduces every document that is still above its reading resolution. A scan
  never feeds a reduced image to a model: it re-renders the pages it reads, and
  reuses a page already at the configured resolution. `.render.json` in each
  render folder records what the images are (page size in points, dpi, pixels),
  so a later reduction is exact; a folder without it is reported as untracked
  and measured from the source once. Changing a document's content supersedes
  that folder, and `pha rm` (or `--purge`) / `pha bundle --move` remove the
  document — so orphaned render folders are deleted automatically when no other
  document still uses their content hash. Anything left behind (pre-existing
  orphans, manual deletions) can be swept with `pha prune` (`--dry-run` to
  preview). When free disk drops below `extraction.disk_low_gb` (default 10),
  `pha scan`/`pha status` prints the downscale suggestion after their report.
- **Duplicate edited folders**: an older pha could write one edited variant into
  two folders, `edited-<editor>` and `edited-<editor>@<model>` (the bare name
  recorded that the model was unknown at write time). They are one variant and
  pha only ever reads the model-qualified one, so the leftovers are harmless but
  waste disk. `pha prune --library-variants [--dry-run] [--doc N]` deletes a bare
  folder **only when nothing lives in it alone** — every page with text is either
  exactly what the database holds, or byte-identical to the same page in the
  `@<model>` folder — so nothing unique can be lost; a folder holding a different
  reading (an older OCR pass, another translation generation) is reported and
  kept for you to look at. A `*waiting*` file is a placeholder, not text, so a
  folder that is only placeholders (plus pages the sibling also has) is deleted.

### Uploading documents & collections

Copy a document (a file, or a folder of page images) or a whole collection
directory into the dropbox's conventional location:

```bash
pha upload document /path/to/myfile.pdf        # -> dropbox/documents/myfile.pdf
pha upload document /path/to/pages_folder      # image-dir document -> dropbox/documents/<name>/
pha upload collection /path/to/COLX_dir        # -> dropbox/collections/<name>/
pha upload document /path/f.pdf --name gone.md # custom destination name
```

By default it REFUSES if the destination already exists; pass `--replace` to
overwrite it, or `--merge` to copy into an existing destination (updating the
files).

**From another machine (remote dropbox):** expose the archive through the
MCP server on the machine that owns the dropbox (`pha mcp`), and use the
`pha_upload` MCP tool. It takes the file's bytes as base64 plus a destination
name, so a client on machine A can push a document into the dropbox that
lives on machine B. Uploading then `pha_scan_now` ingests it. See
[`MCP_CLIENTS.md`](MCP_CLIENTS.md) for the full **machine-to-machine** setup —
connecting an agent to another machine's server, uploading documents, and
setting palaeographers/editors/encoders remotely.

### MCP client setup

Point any MCP-capable client at the stdio server. **For remote / networked
connections (another machine, SSE, security, SSH tunnels) see
[`MCP_CLIENTS.md`](MCP_CLIENTS.md).** Example for **Claude Desktop**
(`~/Library/Application Support/Claude/claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "personal-historical-archive": {
      "command": "/Users/jrc/develop/personal-historical-archive/.venv/bin/python",
      "args": ["-m", "personal_historical_archive", "mcp"],
      "env": { "PHA_HOME": "/Users/jrc/develop/personal-historical-archive" }
    }
  }
}
```

`PHA_HOME` makes the server find `config.yaml` regardless of the working
directory. An SSE variant is available: `pha mcp --transport sse --port 8010`
(8010 is the default; 8000 is left to the other local MCP/dev servers).

**Full agent setup instructions** (Claude Desktop, Cursor, Claude Code,
MCP Inspector, SSE, and a suggested agent workflow) live in
[MCP_CLIENTS.md](MCP_CLIENTS.md).

Exposed tools:

| tool | purpose |
| --- | --- |
| `search(query, mode, limit, collection)` | ranked passages — hybrid (keyword+semantic), keyword, semantic; optionally restricted to a collection |
| `get_document(document_id, max_chars)` | metadata + full extracted per-page text |
| `pha_list_documents(status, limit, collection)` | browse the archive, optionally by collection |
| `pha_scan_now()` | ingest newly dropped files |
| `pha_extraction_status()` | ingestion summary |

### Agent skills (SKILL files)

Agents that operate the archive benefit from bundled skills that fix common
failure modes. They live in the repo so they are versioned with pha and
installed by anyone who sets up agents from the repo:

- **Search context** — [`skills/pha-search-context/SKILL.md`](skills/pha-search-context/SKILL.md):
  after `pha search` / `pha_search`, present hits numbered; retrieve the
  complete page text of each hit (raw transcription *and* the edited variant
  when one exists) before answering; and when a hit is a page of a
  document/item that started on an earlier page, read back to the
  document/item start so answers have real context.
- **Document operations** — [`skills/pha-document-operations/SKILL.md`](skills/pha-document-operations/SKILL.md):
  re-run the pipeline on an *already ingested* document or collection — the
  common "rescan / re-edit / re-encode this document" request. Teaches how to
  find a document's dropbox-relative path, how to *force* the pass
  (`pha scan` skips an unchanged document as `unchanged` unless you pass
  `--reprocess`), how to re-run just the editor on one page
  (`pha edit --path … --page N`), and how to verify with `pha status` /
  `pha page`. It branches by capability: CLI+files agents, dsh-pha plugin
  `pha_*` tools, and FastMCP tools (which lack a per-document re-scan).

- **Library folders** — [`skills/pha-library-folders/SKILL.md`](skills/pha-library-folders/SKILL.md):
  find and consolidate a document whose library folder was split in two — two
  dated `<stem>_<date>` folders (what a timezone change did to the folder name
  before 0.43.1), or a bare `edited-<editor>` beside its
  `edited-<editor>@<model>` sibling. Ships
  `scripts/consolidate_library_date_dupes.py` (dry run by default; moves the
  encoder deliverables into the canonical folder, repoints the moved segments'
  `source:` provenance and parks the remainder under `bin/` with a rollback
  README) and points at the guarded `pha prune --library-variants` for the bare
  alias. It exists because the "duplicate" folder usually holds the records and
  segments — deleting it would destroy the generated output.

- **LM Studio model locality** — [`skills/lmstudio-model-locality/SKILL.md`](skills/lmstudio-model-locality/SKILL.md):
  with LM Studio and LM Link, decide whether the model a `pha scan`/`pha edit`
  will use is local or remote (`lms ls --json`, `lms ps --json`,
  `lms link status --json`), and pre-load a local copy under a unique
  identifier when the same model is already loaded on another device. The
  checkout also ships `scripts/lmstudio_smoke.py`, a fuller local-vs-remote and
  model-store check (see the LM Studio notes under *New machine setup*).
- Zotero bibliography — [`skills/pha-zotero-bibliography/SKILL.md`](skills/pha-zotero-bibliography/SKILL.md):
  import a PDF from Zotero with its bibliographic sidecar — the local API gives
  both the record (MODS) and the attachment's own path, with an RDF export as the
  fallback — or build/refresh one document's reference from the owner's Zotero
  library (`pha bib <doc> --to-json --write`), with the provenance rules that keep
  an unverified reference from being cited as fact, and the two-way backlinks
  between the Zotero item and the archive document.
- Palaeographers compare — [`skills/palaeographers-compare/SKILL.md`](skills/palaeographers-compare/SKILL.md):
  compare or collate two or more readings (palaeographers or transcription
  models) of the same pages into a uniform comparative edition (per-page
  files with the readings stacked plus `overview.md`, and the page images in a sibling `images/` folder); ships `scripts/` to
  normalise, verify and build the slashed one-line `reference/` variant.
- Obsidian vault — [`skills/obsidian-vault/SKILL.md`](skills/obsidian-vault/SKILL.md):
  search, create and organise notes in an Obsidian vault (wikilinks, index
  notes) and keep archive-derived notes in sync (YAML provenance, stale
  check/stamp via `scripts/archive_note_sync.py`; paths come from
  `OBSIDIAN_VAULT` / `PHA_ARCHIVE_DIR` or `--vault`/`--archive`).
- Timelink / Kleio provenance — [`skills/timelink-kleio-provenance/SKILL.md`](skills/timelink-kleio-provenance/SKILL.md):
  go from a Timelink/Dehergne SQLite attribute row to the Kleio `.cli` file
  and line, and render a `vscode://file/<absolute-path>:<line>` citation
  (`MHK_HOME`; helper `timelink_provenance.py`).

The first two branch by capability: MCP-tools-only agents vs agents with CLI + library
file access. **Installing them for your agents:** copy the folders into the
user-level skills directory used by agent runtimes on this machine
(`~/.agents/skills/` — where DSH and other agent tools pick skills up from):

```bash
cp -R skills/pha-search-context ~/.agents/skills/
cp -R skills/pha-document-operations ~/.agents/skills/
cp -R skills/lmstudio-model-locality ~/.agents/skills/
cp -R skills/pha-zotero-bibliography ~/.agents/skills/
cp -R skills/palaeographers-compare ~/.agents/skills/
cp -R skills/obsidian-vault ~/.agents/skills/
cp -R skills/timelink-kleio-provenance ~/.agents/skills/
```

(Re-copy to update after pulling a newer repo version. A skill's front matter
`name` must match its folder name, so keep the folder names unchanged.)

**More skills (the open pha skill index).** Skills beyond the bundled ones are
listed — not copied — in
[`joaquimrcarvalho/pha-skill-index`](https://github.com/joaquimrcarvalho/pha-skill-index),
which gives each one's name, description, repository, the folder inside that
repository, and its licence (today `digitarq-get` and `bnp-digital-download`,
which download page images from the Portuguese archives). The index README is
written for agents: point yours at it, and it should present the list and **ask
which one to install**, never inventing an entry. Installing is a clone plus a
copy of the folder the index names into `skills/` — and into
`~/.agents/skills/` to use it in an agent runtime.

#### Every archive carries its own `skills/` folder

An agent handed only the archive directory has no checkout and no network, so
the archive holds its own copy:

```
<archive>/skills/README.md                  what these are, and the format
<archive>/skills/pha-search-context/SKILL.md
<archive>/skills/pha-document-operations/SKILL.md
<archive>/skills/lmstudio-model-locality/SKILL.md
<archive>/skills/pha-zotero-bibliography/SKILL.md
<archive>/skills/palaeographers-compare/SKILL.md
<archive>/skills/obsidian-vault/SKILL.md
<archive>/skills/timelink-kleio-provenance/SKILL.md
    (+ its scripts/, examples/, README and LICENSE - every bundled file is seeded)
```

`pha init-archive` seeds it, and every pha run adds anything missing to an
existing dedicated archive (`Config.ensure_dirs`). Every bundled file pha
writes ends with a stamp recording a hash of what it wrote, so an update can
tell its own text from yours: `pha update` (via `pha skills update`) refreshes
the files you never touched and **keeps, and tells you about, the ones you
edited** — `pha skills update --replace [skill]` takes pha's version after
backing yours up under `.pha/skills-backup/`. `pha skills status` lists what is
current, outdated or edited here. Your own skills are never touched. The
archive's own `AGENTS.md` and `README.md` point agents at `<archive>/skills/`
first.

Every file of a bundled skill is **embedded in the pha package**
(`archive_skills.py`), not read from the source tree, precisely because the
machine that owns the archive may have pha installed with no access to this
repository. This `skills/` folder stays the authored copy;
`tests/test_archive_skills.py` asserts the embedded files match these byte
for byte, so the two cannot drift. To ship an update to existing archives,
edit here (the embedded data is regenerated from these files) and bump the
version.

## DeepSeek Harness plugin (dsh-pha)

This repo also ships a [DeepSeek Harness](https://www.deepseek.com/en/harness/)
host plugin, [`dsh-pha/`](dsh-pha/), that lets a Harness agent drive pha from chat on any
machine with both installed. It provides the thirteen `pha_*` model tools, a read-only archive
accessor (`immutable=1` sqlite open), a background job runner, a same-origin `/pha/*` JSON
API, and a PHA conversation view (client module).

- **Quick-start / what-you-get:** [`DSH_PLUGIN.md`](DSH_PLUGIN.md)
- **Full install + build reference:** [`dsh-pha/README.md`](dsh-pha/README.md)
- **Install/update:** `pha view install` (or `pha update`, which runs it after updating
  pha) links the bundled plugin into every DSH profile that already has it, writes the
  [`cordis.patch` row](dsh-pha/cordis.patch.example.yml), and asks for a restart. The
  `pha_*` tools and `/pha/*` API are live immediately; the PHA view additionally needs the
  Harness `dev:web` client build (`dsh-pha/src/client/index.js` → `lib/client.js`) and a
  restart.

The view's document list also has an **open** button on every row — archived documents, new
items still only in the dropbox, and parked items in the inbox — which launches that
document's original file (the PDF, a single image, or a directory of page images) in the
OS-default application. The selected document's header carries the same action as **Open
source**; `pha open --source DOC|PATH` is its CLI form.

While reading a page, the image also links to that same page in the `pha serve` viewer — a
roomier browser tab (`pha serve` must be running on the machine for it to answer). The link
uses the page's stable served address, so it is the same URL `pha cite` prints.

## Dropbox layout: documents and collections

The dropbox is scanned recursively, so any subdirectory structure works.
The suggested convention:

```
dropbox/
  documents/                  individual documents
    myfile.pdf
    myfile.pdf.prompt.md      (optional per-file prompt)
    ms123/                    a document made of page-scan images:
      p01.jpg, p02.jpg, ...     each image is scanned as one page
      prompt.md                 (optional: applies to scanning EACH image)
  collections/
    COLX/                     one directory per collection of sources
      source1.pdf
      source2/                (a document made of images inside a collection)
      prompt.md               (optional: prompt for the whole collection)
```

A **document** is either a single file (PDF or image) or a directory of
images (auto-detected: images and no subdirectories/PDFs — each image becomes
a page, exactly like the pages of a PDF). Such a directory is indexed as one
document, its images share one prompt, and the library output is a single
markdown file. Set `extraction.dir_documents: false` to treat every directory
as a plain grouping of separate files instead.

Every document is tagged with its relative directory (`documents`,
`documents/ms123`, `collections/COLX`, …), which shows up in search results
and can be used to filter: `pha search "..." --collection COLX` or via the MCP
`collection` parameter. `pha status` lists documents grouped by collection.

## Parking documents on hold (the inbox)

Documents you don't want processed yet can be **parked on hold** in an
`inbox/` folder beside the dropbox (a sibling of `dropbox/`, i.e.
`<archive_dir>/inbox`, configurable via `paths.inbox`). The inbox mirrors the
dropbox layout, so a held collection lives at `inbox/collections/COLX/…`.
`pha scan` never touches the inbox — held documents are neither extracted nor
indexed — and `pha status` reports them as **on hold**:

```
on hold (inbox)
  documenta-indica
    16 file(s)  (DOCUMENTA-INDICA-1550-1553.pdf, …)
  (inbox root)
    1 file(s)  (teixeira-documentos-historia-jesuitas.pdf)
  →  run `pha inbox --move` to put them in the dropbox, then `pha scan`
```

To actually process them: `pha inbox --dry-run` shows what would move
(nothing is touched), then `pha inbox --move` relocates everything into the
dropbox preserving the relative layout, then `pha scan` ingests them. `pha
inbox` with no flags just lists the held documents.

## Removing and moving documents

An ingested document is more than its file in the dropbox: it has a DB row,
per-page transcriptions/edits in `library/`, a render cache keyed by content
hash, and a bibliography snapshot. Use pha (not the shell) to take one out or
relocate it, so all of those stay consistent.

**Remove** (`pha rm ID|NAME`, default reversible):

```bash
pha rm 47                       # -> bin/<stamp>/, index cleared
pha rm DOCUMENTA-INDICA --all   # a substring may name several documents
pha rm 47 --purge               # delete the files for good (refuses to discard
                                #   unimported library corrections unless --force)
pha rm 47 --keep-files          # clear only the index; leave every file in place
pha rm 47 --dry-run             # show the plan first
```

The default mode MOVES the dropbox payload (plus its bibliographic sidecars)
and the document's library folder into `<archive_dir>/bin/<stamp>/`, writes a
`manifest.json`, and then deletes the DB row, chunks, FTS entries and any
render cache no other document still shares. The `bin/` location is
configurable via `paths.bin`.

```bash
pha bin                         # list batches and their documents
pha bin restore 20261004-101530 # put the files back; prints the `pha scan` to run
pha bin purge 20261004-101530   # empty that batch for good
```

Restoring files does not rebuild the index: the removed row is gone, so
`pha bin restore` prints `pha scan --path ...` for each document, and that scan
re-reads the pages (the library markdown is preserved, but it is not re-imported
as raw transcriptions). Renders are a regenerable cache and are dropped on
removal, so a restore may re-render.

**Move** (`pha mv ID|NAME DEST`):

```bash
pha mv 93 collections/academic-works   # bare names resolve under collections/
pha mv 93 collections/academic-works --dry-run
```

The source file(s), bibliographic sidecars, its own `<stem>.pha.yaml` and the
library folder move together, and the SAME DB row is rewritten, so the id,
pages, chunks, edits, records and sha-keyed render cache all survive. Two things
change and are reported:

- the **citation slug** (derived from the dropbox-relative path) changes, so
  external links to the old path break;
- the **processing route** — the palaeographer, editor, encoders and render
  settings a later `pha scan`/`pha edit`/`pha encode` would use. It can be
  inherited from a `pha.yaml` higher up the tree, which stops applying at the
  destination (encoders are never inherited; a work runs only the encoders its
  own `encoders:` list names). The move is **refused** when the route would
  change; `--carry-config` pins the current route in a `<stem>.pha.yaml` beside
  the document (copying any encoder definitions it needs), and `--force`
  accepts the change. What is already stored is unaffected either way.

A destination that exists is refused unless `--force`; a document already
registered there is never overwritten. A processing document is refused (pass
`--force` only if you know the scan is dead).

## Custom extraction prompts

Each document can carry its own extraction instructions. Prompt resolution
order:

1. `--prompt <file>` CLI/MCP flag
2. **file sidecar** — `<stem>.prompt.md` / `<stem>.pdf.prompt.md` next to the
   document (works in any subdirectory)
3. **directory chain** — for each directory from the document's location up to
   the dropbox root (nearest wins): `<dir>/prompt.md`, then
   `<dir>/<dirname>.prompt.md`, then `<parent>/<dirname>.prompt.md` (a sidecar
   next to the directory). This is how:
   - a collection prompt in `dropbox/collections/COLX/prompt.md` applies to
     every file under it,
   - a document-directory prompt (`documents/ms123/prompt.md` or
     `documents/ms123.prompt.md`) applies to **scanning each image** in that
     folder.
4. `prompts/<stem>.prompt.md`
5. `prompts/default_prompt.md` (the shipped scholarly-transcription prompt)
6. built-in default

A sidecar lets the VLM return **structured data** for a specific document
type. Example (`dropbox/sample_charter.prompt.md` asks for JSON with
`document_type`, `date`, `parties`, `places`, `summary`, `transcription`,
`archival_marks`; the sample collection uses a Markdown table instead).
Editing a prompt file (sidecar, collection `prompt.md`, or the default)
**automatically re-extracts** the affected documents on the next scan
(prompt mtime is compared against the document's last update). Use
`pha scan --reprocess` to force a full re-extraction.

`pha prompts [file]` shows how a prompt resolves.

## Palaeographers (vision models)

A **palaeographer** is a named set of transcription rules (content only). Each
palaeographer is **one file** in the `palaeographers/` directory (the file
name, without extension, is the id): YAML front matter holds only
`temperature`/`max_tokens`/`timeout_s`/`deadline_s`/`thinking`; the body is the
base prompt. It carries
**no model** — the endpoint/model/api-key/resolution limits live in the model
file, and the pairing is made in `pha.yaml`:

```markdown
# palaeographers/qwen-local.md   (content rules)
---
description: qwen3-vl-8b via LM Studio (local, default)
temperature: 0.1
max_tokens: 4096
timeout_s: 900          # per-operation HTTP timeout
deadline_s: 1800        # wall-clock ceiling per request (default: 2x timeout_s)
---

You are a palaeographer specialised in Western European manuscripts …
```

```markdown
# models/default.md   (model interface)
---
description: qwen3-vl-8b via LM Studio (local)
base_url: http://127.0.0.1:1234/v1   # local or remote OpenAI-compatible endpoint
model: qwen/qwen3-vl-8b
api_key: ""                           # remote APIs: "${MY_API_KEY}" (env expansion)
api_style: openai
max_vision_px: 1800
vision_jpeg_quality: 88
context_tokens: 32768
---
```

**`thinking:` — a stage-level override that beats the model file.**
`thinking: on|off` may be set in a rules file (palaeographer, editor or
encoder) as well as on a model file. Set on the **rules** file it applies to
that stage only and **wins** over the paired model's value: the model file
says what the model *can* do, the rules file says what this pass *needs*.
Omit it to inherit the model's setting. This matters because reasoning is
not always free — an editor prompt with an OCR-cleanup step followed by a
translation step, run with reasoning disabled, stopped after the cleanup and
left the page untranslated. `pha palaeographer` and `pha editor` print the
resolved `temperature`/`max_tokens`/`thinking`, so the effective value is
visible without reading either file.

**To add a palaeographer**: duplicate `palaeographers/_sample.md`, rename
(the name becomes the id), replace the body with your expertise, save. To add
a **model**, duplicate `models/_sample.md`. Invalid files are skipped with a
warning — a typo never breaks the load. `pha palaeographer` lists the
configured palaeographers.

**Model servers (`server:`) and concurrency.** A model file may declare which
machine serves its endpoint:

```markdown
# models/qwen3-vision-local.md
---
server: mac-studio                    # operator-declared; see below
base_url: http://127.0.0.1:1234/v1
model: qwen/qwen3-vl-8b
---
```

`pha scan`, `pha edit`, `pha reindex`, `pha test`, `pha unbundle` and
`pha handoff fetch --index` each take a lock on **every model-server they will
talk to** and refuse if one is busy, naming the server and the holding job. Add
`--wait[=SECONDS]` (or set `PHA_LOCK_WAIT`) to **queue** instead of refusing, up
to that ceiling: the wait names the holder and how long it has held the server.
There is deliberately no unbounded form, because "wait for the embedding server"
can mean waiting for a scan that runs for hours — so `--wait` bare means 300 s
and `--no-wait` overrides the environment. Two jobs may run concurrently **iff
their servers are disjoint** — so a job against a remote model no longer blocks
a local one, and two archives on one machine that share a server serialise
(lock files live in a user-global directory, `~/Library/Caches/pha/locks` on
macOS). A model file with **no** `server:` is unknown, so it serialises with
everything (the conservative default); the embedding model uses
`embeddings.server:` or its endpoint; `pha doctor` prints the resulting keys,
their capacity and the lock dir. A machine that really holds two models at once
(pre-loaded, auto-evict off) can declare the capacity instead of pretending:

```yaml
servers:
  mac-studio: {slots: 2}
```

`pha search` never takes the lock: while a job is using the embedding server it
answers with keyword results and a `note` rather than loading the embed model
and evicting the job's model — pass `--force` to embed anyway, or point
`embeddings.base_url` at a separate server. **Read-only commands keep working
while a job runs**: `status`, `search`, `page`, `cite`, `config` and `pending`
open the database read-only (no schema work on connect), so a long scan cannot
refuse them.

Ready-to-duplicate palaeographer samples also ship as **builtins** (names start
with `_`, so they are never loaded until you copy one):
`_sample.printed-books.md` (generic 19th–20th-century printed books) and
`_sample.printed-critical-edition.md` (modern printed critical editions —
Latin/Portuguese/Spanish: running head, apparatus, footnote blocks). Both are
content-only: copy, rename, pair with a model in `pha.yaml`.

> [!NOTE]
> **A palaeographer doesn't have to be an LLM — local OCR/parse engines.** A
> model interface with an `engine` replaces the vision call with a **local**
> OCR/parse tool (not an LLM, no endpoint/api key). Supported engines:

| Engine | Model file fields | Tool needed |
|--------|-------------------|-------------|
| `tesseract` | `engine: tesseract`, `tesseract_lang` (e.g. `por`/`lat`/`por+lat`), optional `tesseract_psm` | `tesseract` + language data (`brew install tesseract tesseract-lang`) |
| `liteparse` | `engine: liteparse`, `liteparse_lang` (e.g. `por`/`fra`), optional `liteparse_dpi`; plus `liteparse_ocr` (`fresh`/`embedded`/`prefer-embedded`) and `liteparse_format` (`text`/`markdown`/`json`) | `lit` CLI — install the **Python** package `pip install liteparse` (recommended; works on Windows). `npm i -g @llamaindex/liteparse` is the alternative but often fails on Windows — see below |

> [!TIP]
> **Installing the engines** (on the machine that runs pha). Probe first with
> `pha doctor` (`--engine liteparse` requires a specific engine; `--json` for
> machine-readable output; MCP: `pha_doctor()`) — it checks the binaries pha
> spawns and flags e.g. a wrong `lit`; its OK verdict requires the binary's own
> `--version` probe to succeed, so a binary that resolves but cannot run is
> reported broken rather than usable. Why a tool can work in your Terminal
> yet be reported missing: pha is often launched from a GUI / agent / cron
> context whose PATH is minimal, unlike your interactive shell. pha therefore
> resolves each engine binary as (1) its own PATH, (2) the dirs in the
> `PHA_ENGINE_PATH` env var, (3) the PATH your login shell would provide
> (queried once via `$SHELL -lic`, cached; `PHA_NO_LOGIN_PATH=1` disables),
> (4) the interpreter's own bin dir — so any normal install (brew, pyenv,
> nvm, pipx, `uv tool`, npm `-g`, pip into pha's own venv) is found
> automatically, and only genuinely unusual locations need `PHA_ENGINE_PATH`.
> On **Windows** there is no login-shell step, and the remaining dirs are probed
> for the `PATHEXT` names as well (`tesseract.exe`, not `tesseract`), so
> `PHA_ENGINE_PATH` and the interpreter's bin dir work there too.
> Tesseract comes from the package managers (see the table above). For the `lit`
> CLI, **install the Python package** — `pip install liteparse` (or
> `pipx install liteparse` / `uv tool install liteparse`): it is the recommended
> route and it works on Windows. The Node route
> (`npm i -g @llamaindex/liteparse`) is the alternative, but it **frequently
> fails on Windows** (and can leave a different `lit` on PATH); if it fails, do
> not give up — install the Python package instead. The `lit` CLI is the SAME
> either way — install one, not both. `command -v lit` hitting is not proof —
> `lit` is a common name (e.g. LLVM's test runner); `lit --version` must print a
> LiteParse version. LiteParse bundles its own Tesseract, so it needs no
> separate tesseract install; for a non-English `liteparse_lang`, make that
> language's `.traineddata` reachable (offline: point `TESSDATA_PREFIX` at the
> folder containing them).

> [!NOTE]
> An OCR engine has no `base_url`/`model` — set `engine` and the engine's
> settings instead. Select it per document/collection exactly like any other
> model:
>
> ```yaml
> # dropbox/collections/COLX/pha.yaml
> palaeographer:
>   rules: ocr
>   model: tesseract     # or: liteparse, or a vision-model id
> ```
>
> The engine's per-page text becomes the raw transcript; the editor (if
> configured) still normalizes it and adds the Notes, and the document is
> indexed as usual. OCR is a complement to vision models — great on
> printed/typeset text, weaker on dense handwriting. Engines are a pluggable
> registry (`model_client.PAGE_ENGINES`): to support another local tool, add a
> `run_*` helper there, an entry in the dict, and the engine's settings on the
> Model/Palaeographer.
>
> LiteParse-specific behaviour, set on the model file:
> - `liteparse_ocr: fresh` (default) feeds each **rendered page raster**, so
>   LiteParse must OCR it — right for historical scans whose PDF may carry an
>   old, low-quality embedded text layer. `liteparse_ocr: embedded` instead
>   parses the **original source PDF page** (`--target-pages`), using the
>   PDF's embedded/native text layer where present (faster/cleaner on typed
>   PDFs; may surface the archive's old layer). Non-PDF sources are always
>   `fresh`.
> - `liteparse_ocr: prefer-embedded` decides **per page**: pha reads the page's
>   embedded text with pymupdf (no OCR, no subprocess) and reuses it — parsing
>   the source PDF — only when it passes a quality gate; otherwise the page is
>   OCR'd from the raster exactly as with `fresh`. That covers a mixed
>   collection: born-digital or well-OCR'd pages are never re-OCR'd, while a
>   scan carrying a junk text layer is. The gate asks for enough text
>   (`liteparse_embedded_min_chars`, default 200 non-whitespace characters),
>   mostly letters, and tokens that look like words (`liteparse_embedded_min_quality`,
>   default 0.60 — the ratio floor for letter-share and word-likeness; the
>   word test is Latin-script only, so CJK/Greek/Cyrillic pages are not
>   penalised). It is conservative: anything doubtful falls back to OCR, i.e.
>   to the pre-`prefer-embedded` behaviour. Ready to use as
>   `models/_sample.liteparse.embedded.md`.
> - `liteparse_format: text` (default) stores layout-preserved plain text as
>   the transcript; `markdown` stores structured markdown; `json` stores
>   LiteParse's text + per-item bounding boxes/confidence — a spatial dump a
>   later model/encoder stage can reason over, at the cost of the raw page not
>   being clean prose.
>
> Ready-to-duplicate samples ship in the project's `models/` folder (also
> seeded on first run; names starting with `_` are never loaded):
> `_sample.tesseract.md`, `_sample.liteparse.md`, the language presets
> `_sample.liteparse.fra.md` / `_sample.liteparse.spa.md`, the embedded-layer
> variant `_sample.liteparse.embedded.md`; plus the local LM Studio interfaces
> `_sample.local-qwen3-vl.md` and `_sample.local-gemma4.md`. Copy one to
> `models/<id>.md`, edit, and select it via `pha.yaml`.
>
> **Pairing them with a palaeographer.** An OCR engine ignores the palaeographer
> prompt (there is no prompt), so one content file serves both engines — copy
> `palaeographers/_sample.ocr.md` to `palaeographers/ocr.md` (or twice, as
> `ocr-tesseract.md`/`ocr-liteparse.md`, for distinct ids), then choose the
> engine per collection:
>
> ```yaml
> # dropbox/collections/COLX/pha.yaml
> palaeographer:
>   rules: ocr                # palaeographers/ocr.md (content-only; same for both)
>   model: tesseract          # engine + tesseract_lang/psm live in models/tesseract.md
>
> # another collection, same rules file, LiteParse instead:
> # palaeographer: {rules: ocr, model: liteparse}
> ```
>
> The engine + all its settings live in the **model** file; the palaeographer
> file only names the reading pass (its description shows in `pha palaeographer`
> and in library headers).

- `vision.palaeographer` / `vision.model` in `config.yaml` select the active
  rules + model; `pha scan --palaeographer ID` overrides the rules for one run;
  the MCP `pha_scan_now` uses the configured defaults.
- **Per-document / per-collection selection**: a **`pha.yaml` sidecar** next to
  the document or at a collection root (nearest-wins per key up the directory
  chain) pairs the rules with the model:

  ```yaml
  # dropbox/collections/COLX/pha.yaml
  palaeographer:
    rules: portuguese-secretary
    model: minimax-m3       # required — which model these rules run on
  ```

  The legacy plain-text `palaeographer` file (`.txt`/`.md` variants, one id)
  still works as a fallback. Changing a `palaeographer`/`pha.yaml` re-extracts
  the affected document(s) with the new palaeographer; output goes to a
  sibling `transcription-<palaeographer>/` folder. `pha palaeographer [file]`
  shows how a document resolves.
- The body of the file is the palaeographer's **base prompt**, and it is the
  **format authority**: it defines the output structure — the transcription,
  then a short `## Notes` block holding **reading notes only** (language,
  script, difficult words). Named entities and content summaries are the
  editor's and encoder's job, not the palaeographer's.
- The base prompt is always sent **first**, before the document/collection
  prompt. The document/collection prompt only adds specific aspects (fields
  to prioritise, transcription style such as modernizing spelling) and cannot
  change the output structure.
- **Palaeographer prompts must not contain text-modification rules.** The
  palaeographer's job is faithful transcription — reproduce exactly what is
  visible, keep the original spelling, mark `[illegible]`/`[?]`. Any
  transformation of the text (abbreviation expansion, modernizing spelling,
  translating, normalising names) belongs in the **editor** prompt, which
  runs on the transcribed text as a separate pass. Keeping modification
  rules out of the palaeographer avoids double-expansion and keeps the
  transcription layer a faithful record of the source.
- **Palaeographer Notes are READING NOTES only** — Language, Script, and
  difficult words. The palaeographer does NOT produce named-entity lists or
  content summaries; those belong to the editor (entities/notes) and encoder
  (structured records) passes.
- `api_key` supports `${ENV_VAR}` and `${ENV_VAR:-default}` expansion, so keys
  never need to be committed. Resolution order: real environment → a
  gitignored `.env` file → the **macOS Keychain** (service `pha`) → empty.
  Store a key safely with `pha key --set VARNAME` (reads the value from stdin,
  writes to the OS secret store, or `.env` if it is unavailable);
  `pha key` shows where each referenced variable resolves. Local servers
  (LM Studio, Ollama) need no key.
- Every document records which palaeographer extracted it (shown by
  `pha status`, in search results, and in the library markdown header).
  Editing a palaeographer file re-extracts the documents that use it.

## Editors (transforming transcriptions)

A **palaeographer reads** the page; an **editor transforms** the result. An
editor is a **different model** (own endpoint/model/api key — local or remote)
that applies an editing prompt to each page's transcription text: modernize
spelling, translate, normalize names, … The faithful transcription is never
destroyed — the edited version is a derivative.

Each editor is **one file** in the `editors/` directory (same convention as
palaeographers: content-only rules, no model). To add one, duplicate
`editors/_sample.md`, rename, edit, save. A ready-to-duplicate builtin also
ships as `editors/_sample.generic.md` — a general-purpose editor that expands
abbreviations, extracts named entities into `## Notes`, and preserves
non-Latin scripts:

```markdown
# editors/modern-portuguese.md   (content rules)
---
description: Convert to modern Portuguese orthography, expand abbreviations
temperature: 0.0
max_tokens: 4096
timeout_s: 300
---

You are a scholarly editor of historical Portuguese texts. Convert the
transcription to MODERN Portuguese orthography …
```

Select an editor per document/collection with a **`pha.yaml` sidecar** (same
nearest-wins chain as palaeographers):

```yaml
# dropbox/collections/letters-from-missons/pha.yaml
editor:
  rules: modern-portuguese
  model: amalia-text       # required — which model these rules run on
```

The legacy `editor` file (one id) still works as a fallback.

- `pha edit` runs the editor pass over every document that has an editor and
  re-indexes; `pha edit --path collections/COLX` re-edits just one collection
  (or document folder), and `pha edit --path <doc> --page N` re-edits a single
  page. `--editor X --model Y` adds a **per-page override** — that page is
  re-edited with another editor/model, recorded and pinned (see "Re-editing ONE
  page with a better editor" below). A document re-edits when its editor rules
  file (`editors/<id>.md`), its editor MODEL file (`models/<id>.md`), or the
  paired editor model id changed since the last edit. `pha editor [file]` shows
  resolution.
- **The null editor**: the special editor id `null` (or `passthrough`) keeps
  the transcription verbatim — `pha edit` copies each page's text as the
  "edited" version without a model call. Select it with an `editor` file
  containing `null` so a document without a real editor still flows through
  the same pipeline (`edited-null/` folder, both-variant indexing, explicit
  provenance). If no editor is configured at all, the encoder and indexer
  fall back to the raw transcription per page.
- Edited output lands in `library/.../edited-<editor>/page-NNN.md`, next to the
  faithful `transcription-<pal>/` pages.
- **Search indexes both variants** (`raw` and `edited`) — results are tagged
  with the variant, so you can find passages whether you search the faithful
  or the modernized text. A page re-edits when its transcription or the
  editor's file changes.

## Encoders (structured records from the text)

An **encoder** is a text model (own endpoint/model/api key — local or remote)
that turns a document's transcription into **structured records**, e.g. the
metadata of each letter in a correspondence volume. Unlike the palaeographer
(one page at a time), the encoder reads the document as **one concatenated
text** with `--- page N ---` markers, so a record whose parts span several
pages (a letter header on one page, its body on the next) is seen whole:

- when the concatenated text fits the model's context window (`max_input_chars`)
  it is sent in **one call**; larger documents are **chunked with overlap**
  (`batch_pages`, `overlap_pages`) and duplicate records are collapsed;
- the prompt asks the model to cite the **page each record starts on**
  (LangExtract-style source grounding), stored per record and shown in the
  records file.

Encoders live **next to their sources** so they travel with the documents:
one file per *structure type* in the collection's `encoders/` folder (content
rules only; add `batch_pages`, `extraction_passes`, and `pages` — the page
range this encoder handles — in the front matter; `context_tokens` lives on
the model). That folder is a **library, not a default**: nothing in it runs
until a `pha.yaml` `encoders:` list NAMES it (or a `<stem>.encoder.md` sits
beside the document). Encoders are structure-specific — a catalogue of people,
a serial of letters — and are scoped to one work's pagination, so they are
deliberately **not inherited** by sibling works. The model is paired in the
`pha.yaml` `encoders:` list:

```
dropbox/collections/pfister-notices/encoders/
  table.md            →  chronological table (front matter, pages 1-15)
  table.prompt.md     →  table detection rules
  table.langextract.md→  table schema + examples
  biographies.md      →  the person notices (whole document)
  biographies.prompt.md
  biographies.langextract.md
```

A document with several structural sections defines one encoder per section;
`pha encode` runs them **in page order** (`pages:` front matter, whole-doc
encoders last). `pages:` uses **PDF page numbers** — the position in the PDF,
NOT the number printed on the page (e.g. Pfister's chronological table is
printed i–xv but occupies PDF pages 1-15).

- `pha encode` runs every encoder found next to a document; `pha encoder
  [file]` shows resolution. Add `--path <dropbox-relative>` (a document or a
  collection) or `--doc <id>` to run ONE target instead of the whole archive,
  and `--dry-run` to list the documents and encoders that would run without a
  model call or a write. Page-level trials of an encoder stay in `pha test
  <target> --pages N` / `--page N`, which writes only under `.pha-test/`.
- **`pha encode --page N` repairs an entry the bulk pass missed.** It runs ONE
  encoder over ONE page with **no entry detection** (detection is what missed
  it), stores the record(s) and **pins** them, so a later bulk `pha encode` /
  `--reprocess` keeps them and drops a re-derived duplicate instead of adding a
  second copy. A page the model finds nothing on stores and pins **nothing**
  (the pin certifies an extraction that happened). Flags: `--encoder <rules>`
  (default: the encoder whose `pages:` range covers N), `--model <id>` (one run),
  `--dry-run` (the plan, no model call), `--no-pin`, `--unpin` (release, keep the
  record), `--replace` (supersede the same `number` already stored on another
  page — the running head repeats, so this can happen). The stored record is
  grounded to the page you named (a model echoing the running head's printed
  page is corrected). New records are keyword-searchable immediately; run
  `pha reindex --source records` to embed them for semantic search. Page mode
  takes the encoder's model-server lock, so `--wait`/`--no-wait` apply.
- **`pha encoder --new` creates an encoder interactively** — a wizard that asks
  a non-technical user plain-language questions (what the material is, a sample
  passage, which things matter and what to record about each), uses the chosen
  model to propose classes/attributes and draft the example, VERIFIES every
  extracted value appears verbatim in the sample (grounding), and stores the
  encoder files in the collection's `encoders/` folder — without the user
  knowing the file format. The same interview is available as a chat prompt in
  `prompts/encoder-helper.md` for use in any chat model.
- The encoder prefers the **edited** text (per page) when an editor is
  configured, falling back to the raw transcription.
- **Multi-class records**: the model outputs LangExtract-flat JSON items —
  each item is `{"<class>": "<exact text>", "<class>_attributes": {…}}`, one
  per class (e.g. `person` AND `letter` in the same array). Each item becomes
  one record with `kind` = class, so a run produces e.g. a persons index plus
  the letter list, with letters referencing people via `from`/`to`. The
  records file groups by kind.
- Records are stored in SQLite and written to
  `library/<dir>/<slug>/records-<encoder>.json`, with the exact input
  concatenated text beside it as `concatenated-<encoder>.md` for inspection.
  They are indexed for keyword search (`records_fts`) and, after
  `pha reindex --source records`, for semantic search (`record_embeddings`).
  `pha search --source records` finds them, `--source all` (the default)
  searches pages and records together, and `--mode hybrid` fuses the record
  keyword + semantic arms. Narrow the set with `--encoder <id>` or
  `--record-kind <kind>` (e.g. `letter`, `person`), and filter exact record
  fields with `--field name=value` (repeatable), e.g. `--field from=Xavier
  --field place=Malaca`. With `--source records` or `all`, the query may be
  omitted when at least one field is given, so `pha search --source records
  --field place=Malaca` lists every record with that exact field value. Add
  `--ignore-case` to match `--field` values without case (ASCII `NOCASE`, so
  `coimbra` matches `Coimbra`). A record's starting page is resolved from
  `page_start` first, then `page`/`start_page`/`source_page`, and exposed as
  `page_no` in search hits. To browse records without a text query, use
  `pha records [--doc N] [--encoder ID] [--kind K] [--field NAME=VALUE]
  [--limit/--offset] [--json]`; `pha status` reports the record totals and each
  document's record count. `pha page --json` carries the records that START on
  that page as `encoded`, and `pha export` regenerates the
  `records-<encoder>.json` files from the DB (the repair path for a lost
  library folder). A record spanning several pages is listed only on its start
  page.
- `pages:` may be a literal range, or a per-document structure register:
  put `<stem>.structure.json` beside the source with a `pages` object, and
  set the encoder to `pages: "@structure:documents"` (or another named
  group). The register is resolved per document at encode time and must
  match the ingested `source_sha256`; a missing/invalid register or group
  refuses the encode and points at the collection's structure prescan. The
  register actually used is copied beside the records as `structure.json`.
- Re-encodes when the encoder file, its `encoder.prompt.md`, the structure
  register, or the source transcription (raw or edited) changes since the
  records were created.
- **Long-document techniques** (inspired by
  [LangExtract](https://github.com/google/langextract)):
  - the whole document is one **concatenated text** (records spanning pages
    are seen whole); single call when it fits `max_input_chars`, otherwise
    overlapping chunks;
  - **page grounding**: every record carries the page it starts on;
  - `extraction_passes > 1` re-runs extraction independently and merges
    **first-pass-wins** (recall boost against stochastic misses);
  - prompts demand **exact text** from the input (no paraphrasing) so records
    stay verifiable against the source;
  - **few-shot `## Examples`** in the encoder file teach the model the exact
    classes/attributes/shapes with grounded Q/A pairs.

## Stage filters (deterministic text shaping around a model)

A **filter** is a small, deterministic program that shapes the value flowing
between pipeline stages — before the model or after it. It is for mechanical,
source-specific work that a prompt should not be asked to do: stripping an OCR
page marker, collapsing justified-print spacing, turning margin line-numbers
into `[l. N]`, re-joining a word split across a line break, or materialising
files from the records.

```
palaeographer:  page image -> [model/engine] -> (post filters) -> raw text
editor:         raw text -> (pre filters) -> [model] -> (post filters) -> edited
encoder:        text -> (pre filters) -> [model] -> records -> (post filters)
```

| hook | value in | typical use |
|---|---|---|
| `palaeographer.post` | one page's raw text | OCR cleanup, separator strip, margin line-numbers |
| `editor.pre` | one page's raw transcription | shape the text before the editor model |
| `editor.post` | one page's edited text | clean the model's output before storing |
| `encoder.pre` | whole-document text (`--- page N ---`) | normalise the concatenated input |
| `encoder.post` | the parsed records | artifacts (markdown), record enrichment |

**Where filters live.** One archive-level directory, `<archive>/filters/<id>/`,
holding `filter.py` (a `run(value, ctx)` function) and an optional
`filter.md` manifest (accepted/returned kind, `params:` defaults, `timeout_s`,
declared `inputs:`). `filters/_sample/` is the template; `pha filters` lists
what an archive has. Python filters run **in-process** — they are the archive
owner's code, with the same trust level as a prompt file, and a per-page
interpreter start would cost minutes on a real volume. A manifest `command:`
runs any other executable instead, with the same JSON envelope on disk:

```json
{"kind": "text", "value": "…", "context": { … }}
```

**Adopting one** is a `pha.yaml` edit, per document or collection:

```yaml
palaeographer:
  rules: ocr
  model: liteparse
  post: [strip-ocr-page-separator]
editor:
  rules: latin-to-english
  model: deepseek-v4-flash
  pre: [line-numbers, {name: collapse-whitespace, params: {keep_blank_lines: false}}]
  post: [join-hyphenated-words]
encoders:
  - rules: documents
    model: deepseek-v4-flash
    post:
      - {name: markdown-from-records, params: {out_dir: segments-documents}}
```

The reference filters that ship with pha (copy into `filters/` to adopt):
`strip-ocr-page-separator`, `collapse-whitespace`, `footnote-marker-residue`,
`line-numbers`, `join-hyphenated-words` (all text) and
`markdown-from-records` (an **artifact** filter: `returns: none` — it writes
one Markdown file per record under the document's library folder and leaves the
records untouched).

**Failure is safe.** A filter that raises, exits non-zero or times out fails
that unit: nothing partially filtered is stored, the page/edit records the
error, and the model call is skipped.

**Editing a filter re-runs its stage.** Each page/edit/records run stores the
chain that produced it (each filter's name, params and content hash) in a
`filters` column; the next pass compares that to the chain configured *now* and
re-extracts / re-edits / re-encodes when it differs — an edited `filter.py`,
changed params, or a filter added or removed. No `--reprocess` needed, exactly
like editing a rules or model file. It is also visible where you read the text:
library pages carry `filters: <name>:<sha>:<params>` in their front matter and
the records file gains a `"filters"` block. A page you corrected by hand has
the field cleared (the text is yours, not the filter's).

Artifact filters are stamped under `library/<slug>/.filter-stamps/`, so they
re-run only when their own files, their declared `inputs:`, or the **edited
pages** change — a historian's correction re-materialises the artifact without
re-running the model.

Authoring and trying one out:

```bash
pha filters                      # list the archive's filters (--json for machines)
pha filters --json
pha filter line-numbers < page.txt          # run one filter over text
pha filter markdown-from-records --hook encoder.post --doc 22 --input records.json
```

Filters are arbitrary code the archive owner supplies: there is **no sandbox**.
A file a filter reads without declaring under `inputs:` is not watched, so its
output can go stale silently. Full contract and design:
[`FILTERS_PLAN.md`](FILTERS_PLAN.md).

## Testing a configuration (`pha test`)

`pha test` runs the WHOLE pipeline — transcription, editing and encoding — on a
small **sample** of a document's pages so you can sanity-check (and fine-tune) a
configuration before committing to a full `pha scan` / `pha edit` / `pha
encode`. It is deliberately **isolated**: it renders only the sampled pages and
writes everything to a scratch directory
`<archive_dir>/.pha-test/<doc>-<timestamp>/` (page images, per-page
transcriptions/edits, records, and a readable `report.md` + machine-readable
`report.json`). It NEVER touches the archive DB, library or renders folders.

```
pha test [target] [--pages N] [--random] [--seed S] [--show]
                 [--palaeographer ID] [--editor ID] [--encoder ID]
                 [--model ID] [--prompt FILE] [--temperature T] [--max-tokens N]
pha test TARGET --page N       # exactly page N — the no-write preview of `scan --page N`
pha test --list             # list saved test reports
pha test --clean [target]   # delete test report scratch dirs (--dry-run to preview)
```

- `target` is a document or collection path under the dropbox (required unless
  using `--show`/`--list`/`--clean`).
- `--pages N` samples N pages (default 3); `--random` picks them at random and
  `--seed S` makes that reproducible.
- It resolves the SAME way a real run does — the `pha.yaml` sidecar
  (palaeographer/editor/encoder + models), the prompt chain, and the collection
  encoders — and prints what it resolved, the per-page result lengths, and any
  per-page errors.
- The `--palaeographer/--editor/--encoder/--model/--prompt/--temperature/
  --max-tokens` flags override the resolved config for that run, so you can
  tune a prompt or model, re-run, and diff the outputs. Every stage's effective
  prompt is written to the scratch dir (`prompt-transcription.md`,
  `prompt-edit.md`, `prompt-encode-<name>.md`).
- Alongside those, `prompts-sent/` holds the **exact text handed to the model**,
  written verbatim and undecorated: `transcription-p<NNN>.md`, `edit-p<NNN>.md`
  and `encode-<name>.md`. The two sets differ on purpose — the `prompt-*.md`
  files document the *effective* prompt and where it came from, while these are
  what the model actually received, including the `Document: … / Page: n of m`
  header and (for the editor) the transcription being edited. Use them to
  explain or reproduce an output; a reading is not reproducible without them.
  An `engine` palaeographer (tesseract/liteparse) sends no prompt, so it gets
  no `transcription-p<NNN>.md`.
- `pha test --show [target]` re-prints the most recent test report without
  running the models again.
- Each run leaves a scratch dir under `<archive_dir>/.pha-test/`. `pha test
  --list` shows them; `pha test --clean` deletes them (all, or those matching
  an optional target substring); `pha test --clean [target] --dry-run` previews
  without deleting.

Because it runs the pipeline for real, it takes the model-server locks of every
server it will use (`pha scan`/`pha edit`/`pha reindex` take the same ones —
"one model per model-server", see below).

## CLI reference

```
pha help [topic]              # orientation + pointers to the docs (readme|pipeline|mcp|historians|agents|multi-computer|harness|view)
pha whatsnew [VERSION] [--since VERSION] [--all] [--json]
                              # packaged release notes for this or another version
pha scan [--watch] [--debounce N] [--prompt FILE] [--palaeographer ID] [--path COLLECTION] [--reprocess]
pha scan --path DOC --page N [--palaeographer ID] [--model ID] [--dry-run] [--no-pin]
pha scan --path DOC [--page N] --unpin      # release the pin, keep the text
pha search [QUERY] [--mode hybrid|keyword|semantic] [--source pages|records|notes|all] [--encoder ID] [--record-kind KIND] [--collection COLX] [--field NAME=VALUE] [--ignore-case] [--limit N] [--json]
                                #   --source all (default) = pages + records + notes. A note hit is
                                #   kind:"note" (no document_id/page_no): the note is your own earlier
                                #   conclusion, marked as memory, never mixed in as evidence
pha notes [list|index [NAME…]|show NAME] [--force] [--json]
                                #   the notes/ folder as searchable memory: list what is indexed,
                                #   (re)index everything changed or just the named notes, print one
                                #   note. `pha search` also syncs notes on every query
pha page DOC PAGE [--edited]    # print the FULL text of one page (doc = id or filename substring)
                                #   --edited reads the edited/translated variant; when there is
                                #   none it names the pass that produces it (`pha edit --path …`);
                                #   --json also carries `encoded`: the encoder records that
                                #   START on the page (parsed `data`, [] when none)
pha records [--doc N] [--encoder ID] [--kind K] [--collection COLX] [--field NAME=VALUE] [--ignore-case] [--limit N] [--offset N] [--json]
                                #   browse encoder output without a search query: filter by
                                #   document, encoder, record kind or an exact JSON field;
                                #   --offset pages through a large set. No model call and no
                                #   search index needed — reads the records table directly
pha cite DOC PAGE [--edited] [--editor ID|--palaeographer ID] [--json]
                                # print a durable citation: the stable slug + the exact FILLED
                                #   variant (never an empty/waiting stub). Exits non-zero when
                                #   nothing is filled, and lists the candidates when several are
pha serve [--host H] [--port 8765] [--quiet]
                                # read-only HTTP endpoint with stable URLs that resolve the
                                #   current render per request (a re-scan never changes the URL);
                                #   also serves encoder records as JSON: /records.json and
                                #   /doc/<slug>/records.json[?page=N]
pha open DOC PAGE [--edited]    # open that page's library .md in the OS-default editor
pha open FILE.md                # …or any archive .md/.yaml (notes, definitions, pha.yaml)
pha open --source DOC|PATH      # …or the document's ORIGINAL: its PDF, single image, or
                                #   directory of page images — the OS opens a PDF in its
                                #   viewer and a folder in the file manager. This is the
                                #   CLI behind the PHA view's "open" buttons
pha pending [--doc N] [--json]  # library page files edited by a human but not imported yet
pha config [--doc DOC] [--json] [--write]
                                # show the pha.yaml in scope for a document (its path, whether it
                                #   is inherited, resolved stages/encoders); --write generates one
                                #   from the legacy configuration, but only when none is in scope
pha info [--json]               # archive paths + versions, without walking the library
pha version [--short|--json]    # which pha is this, and where it is installed (also
                                #   `pha --version`); works before an archive is configured,
                                #   reads no DB — the answer when two installs both
                                #   provide a `pha` and only one is the one you run
pha status [--json]            # archive summary; --json is the PHA view's source for what
                               #   is not scanned yet and what is parked in the inbox
pha export [--doc N] [--path collections/COLX]
                                # rewrite the library page files AND records-*.json from
                                #   the database (no re-extraction, no model call);
                                #   --doc/--path scope it to one document or one collection
                                #   — the repair for a library folder that was deleted or
                                #   is missing. Existing records files are overwritten in
                                #   place; files with no rows in the DB are left alone
pha reindex [--doc N] [--page P] [--path collections/COLX] [--source pages|records|notes|all] [--force]
                          # re-embed; INCREMENTAL by default — only chunks whose text
                          #   changed (or whose vector came from another embed model) are
                          #   embedded, so a one-page correction no longer re-embeds the
                          #   whole volume; --force re-embeds every chunk;
                          #   --doc N [--page P] scopes it to one document / one page,
                          #   leaving the other pages' chunks and vectors untouched;
                          #   takes the single-model lock, and a document
                          #   whose embed fails is left untouched + reported (exit 3)
pha filters [--json]      # list the archive's stage filters (filters/<id>/)
pha filter ID [--input FILE] [--hook H] [--params K=V] [--ctx K=V] [--doc N] [--json]
                          # run ONE stage filter over text (authoring/testing)
pha review [--doc N] [--all] [--unset [--page N]]
                          # import human corrections from library .md files into the DB
                          #   only files CHANGED since pha last wrote them are imported;
                          #   --all imports+stamps every file (deliberate blanket review);
                          #   --unset clears the reviewed stamp instead (undo a review)
pha edit [--reprocess] [--path collections/COLX] [--page N]
                          # --page N re-edits one page with the document's editor;
                          #   --editor X --model Y override that page (pinned);
                          #   --dry-run prints the plan, --unpin releases a pin
pha rm ID|NAME [--purge | --keep-files] [--all] [--force] [--dry-run] [--json]
                          # remove document(s) by id or filename substring. Default:
                          #   MOVE the dropbox file(s) AND the library folder into
                          #   bin/<stamp>/ and clear the index (reversible with
                          #   `pha bin restore`); --purge deletes the files for good;
                          #   --keep-files clears only the index (a later scan
                          #   re-adds the document). A substring matching several
                          #   documents is refused without --all; --dry-run previews
pha bin [list] [--json]   # list what has been removed to bin/
pha bin restore BATCH [--doc N] [--force] [--dry-run] [--json]
                          # move binned files back to their original locations
                          #   (then run the printed `pha scan --path ...` to rebuild
                          #   the index; the DB row is not resurrected)
pha bin purge BATCH [--doc N] [--dry-run] [--json]
                          # delete a bin batch for good
pha mv ID|NAME DEST [--force] [--carry-config] [--dry-run] [--json]
                          # move ONE already-processed document to another dropbox
                          #   directory IN PLACE (same id, pages/chunks/edits/records
                          #   and renders survive). A plain shell `mv` would make the
                          #   next scan treat the file as new and re-extract it.
                          #   REFUSED if the destination would process it differently;
                          #   --carry-config pins the current route beside the document,
                          #   --force accepts the changed route
pha prune [--dry-run]     # delete orphaned render image caches (no registered document)
pha prune --library-variants [--dry-run] [--doc N]
                          # delete a bare `edited-<rules>` folder whose pages all
                          #   survive elsewhere (the DB, or its `@<model>` sibling;
                          #   `*waiting*` stubs count as no page at all);
                          #   a folder holding a different reading is reported, not deleted
pha render [--path collections/COLX] [--doc N] [--dry-run]
                          # render the page images MISSING from the cache, from the
                          #   source (a hand-over carries no renders; `fetch` does this)
pha prompts [file]
pha palaeographer [file]
pha editor [file]
pha encoder [file] [--new]
pha encode [--path P | --doc ID] [--reprocess] [--dry-run]
pha encode --doc N --page P [--encoder X] [--model Y] [--replace]
           [--no-pin | --unpin] [--dry-run]
                          # repair ONE page: no entry detection, the record(s)
                          #   pinned so a bulk encode keeps them
pha test [target] [--pages N] [--random] [--seed S] [--show]
                                    # run transcription+editing+encoding on a sample of pages
                                    #   (safe: writes to a scratch dir; never touches the archive;
                                    #    --show re-prints, --list lists, --clean deletes test run dirs)
pha init-archive [PATH]      # create a new self-contained archive directory
pha set archive-dir [PATH]   # set the archive data root (per-user when there
                                    #   is no project config.yaml, else project config.yaml)
pha set archive-dir --user [PATH]    # force the per-user settings (~/.config/pha/config.yaml)
pha set archive-dir --project [PATH] # force/create this project's config.yaml
pha set archive-dir PATH     # with a default set, registers PATH as an alternative
pha list archive-dir [--json] # show the active archive + registered alternatives
pha use archive-dir PATH     # make a registered archive the active per-user default
pha rm archive-dir PATH      # remove one entry from the registry (files are kept)
pha archive-dir              # alias for `pha set archive-dir`
pha set dropbox [PATH]       # DEPRECATED: set only the documents folder
pha upload document PATH [--name N] [--replace] [--merge]
pha upload collection PATH [--name N] [--replace] [--merge]
pha mcp [--transport stdio|sse] [--port 8010]
pha bundle TARGET... [--out DIR] [--force] [--move]  # export collections/docs as a portable bundle
                                                     #   (--move: delete them from THIS archive too)
pha unbundle BUNDLE [--force]                # import a bundle into THIS archive (no re-scan/edit)
pha handoff out TARGET... [--out DIR] [--worker NAME] [--force] [--force-inbox] [--send PEER]
                                             # lend docs to a second machine (they stay HERE)
                                             #   TARGET: a dropbox path, or inbox/<rel>
                                             #   (moved into the dropbox first)
                                             #   --send: also taildrop it (no ssh keys)
pha handoff recv [--wait] [--loop] [--from PATH]  # receive a hand-out over the tailnet
pha handoff peers [--json]                   # tailnet devices that can receive one
pha handoff worker --send-to PEER [--once] [--install|--uninstall|--status]
                           # unattended: receive, work and return hand-overs
                           #   (--install = user LaunchAgent, macOS, no admin)
pha handoff in DIR                           # (worker) import a hand-out and leave it resumable
pha handoff work DIR [--pages N[,M]] [--resume] [--dry-run]
                          # (worker) scan -> edit -> encode the lent docs;
                          #   --pages names pages; --resume works only what is missing
pha handoff back DIR [--out DIR] [--dry-run] [--send PEER] # (worker) build the return payload
pha handoff fetch DIR [--dry-run] [--index]  # (owner) merge the returned work into the same doc
                          #   (--index also embeds; default: apply + print `pha reindex`)
pha handoff status [--json] | cancel ID      # what is out, and how to take it back
pha update [--check] [--yes]  # update pha and the PHA view plugin
pha view install|status       # install/inspect the PHA view plugin in DSH profiles
```

### Stable page addresses (`pha cite`, `pha serve`)

A document's id, its dated library folder and its `renders/<sha256>/` directory
all change when it is re-processed, so none of them can be linked to durably.
The **slug** is the stable identity: it derives mechanically from the
dropbox-relative path (drop a leading `collections/`, drop the extension,
lowercase, non-alphanumerics to `-`), so it survives a re-scan and changes only
on rename/move.

```bash
pha page 47 51 --json          # → slug/rel_path/sha256/render/variants/encoded + page_count/prev/next/urls
pha cite 47 51 --edited        # → slug + the exact filled variant + the viewer URL
pha serve                      # → http://127.0.0.1:8765/doc/<slug>/p051
```

`pha cite` refuses to cite an empty variant: where a page has both a `*waiting*`
stub and a filled reading it names the filled one, and when several filled
variants exist it lists them and asks for `--editor` / `--palaeographer` instead
of guessing. `pha serve` is read-only (the DB is opened read-only, no route
writes), binds to loopback by default and warns on `--host 0.0.0.0`; it resolves
`slug → current sha256` per request, so a re-scan is visible without a restart
and without changing any URL a consumer embedded. The JSON/`--json` and MCP
payloads carry the same fields, so an external tool never has to re-derive the
render path or the `edited-<editor>[@model]` grammar.

**Paging a document.** A citation links to the HTML **page viewer**: the render
stays on the left, and the right side is tabbed — **Raw**, **Edited** and
**Records** (the record cards for every record that STARTS on the page) — plus
prev/next/first/last, a position (`p. 51 of 618`) and a jump box — so a footnote is somewhere you can keep reading, instead of a dead-end
image. The text comes from the same DB rows as `pha page` and the MCP tools;
waiting/empty edited stubs are never shown as readings. Plain links and a GET
form, so it works with JavaScript off; the arrow keys work when it is on.

| route | what it returns |
|---|---|
| `/doc/<slug>/p<NNN>` | the page **viewer**: image on the left; **Raw / Edited / Records** tabs on the right (the tab is `?view=raw|edited|records`), plus prev/next/first/last and a jump box |
| `/doc/<slug>/` | the document **overview**: page count, variants, page ranges, "start reading" |
| `/doc/<slug>/go?page=N` | the jump-box target (redirects to the viewer) |
| `/doc/<slug>/p<NNN>?view=N` | the same viewer on a chosen tab: `raw` (default), `edited`, or `records` (all records that START on the page) |
| `/doc/<slug>/p<NNN>.jpg` | the raw render (unchanged — inline embeds use this) |
| `/doc/<slug>/meta.json` | metadata + `viewer_url` / `overview_url` / `records_url` / `page_records_url` / `pages` |
| `/records.json` | every encoder record in the archive as JSON (`?encoder=`/`?kind=`/`?collection=`/`?field=`/`?ignore_case=`/`?limit=`/`?offset=`/`?page=`) |
| `/doc/<slug>/records.json` | one document's encoder records as JSON; `?page=N` narrows to the records that START on page N |

The records endpoints are JSON-only (the HTML viewer stays a page reader): each
row carries the stable `slug`/`rel_path`/`filename`/`page_no` identity and a
`viewer_url`, never an absolute filesystem path; `total`/`limit`/`offset` make
paging possible and `degraded` says when the read came from the immutable
fallback (no live WAL, so an empty list may be stale). They are read-only and
model-free, so they work on an archive whose record index was never rebuilt.

The server's host and port live in `config.yaml` (`serve: {host, port}`, default
`127.0.0.1:8765`), and `pha cite` / `pha page --json` quote that base URL, so a
citation and the server agree on where the viewer is.

### Bibliographic references (sidecars)

A page citation names the page; a **bibliographic reference** names the *work*
the page belongs to — author, title, volume, place, publisher, date, repository,
shelfmark. A document gets one by gaining a sidecar beside it:

```
dropbox/collections/COLX/vol04.pdf     →  vol04.dc.json      (JSON — you edit this)
                                       →  vol04.mods.xml      (MODS 3.8 — machines write this)
```

For a directory-of-images document the sidecar lives *inside* the folder
(`vol04/vol04.dc.json`), so it travels with it.

**The rule is deliberately dumb: the sidecar exists, or it does not.** There is
no inheritance from a parent directory and no default. That is the opposite of
`pha.yaml` (where inheriting the collection's palaeographer is correct), and on
purpose — an inherited *bibliographic* default produces a confident wrong
citation, which is worse than no citation. A document without a sidecar keeps
exactly the citation pha always printed.

```bash
pha bib                              # coverage: which documents have a reference
pha bib <doc>                        # one document's reference, field by field
pha bib --check                      # broken / empty / duplicated sidecars (exit 1)
pha bib <doc> --to-json --write      # convert a MODS import into editable JSON
pha cite <doc> <page>                # the reference + the exact variant cited
```

```text
$ pha cite 22 437 --edited
Rego, António da Silva. Documentação para a história das missões do padroado
português do Oriente: India. vol. 4 (1548-1550). (Lisboa: AGÊNCIA GERAL DAS
COLÓNIAS, 1950). — doc 22, p. 437 (edited: modern-portuguese@deepseek-v4-flash)
```

The archive's own locator (`— doc N, p. P (variant)`) is always kept, so a
citation still says which reading it rests on. With no sidecar the output is
unchanged.

**Three formats, three jobs.** JSON is the structured form a person edits. MODS
is the machine interchange format (what Zotero exports), so a library import
never has to be hand-edited as XML. **BibTeX is the one an agent can draft from
the scan itself** — reading a title page or colophon — with no Zotero, and a
human can still correct it afterwards. All three parse into one record and
render through one formatter, so `pha cite`, `pha page --json`, the library
front matter, `pha serve` and the MCP tools cannot disagree. Key spelling is
forgiving (`part_number` = `partNumber` = `dcterms:partNumber`; BibTeX reads
`record_origin` or `recordOrigin`), so a qualified Dublin Core JSON-LD record
from another tool parses unchanged and `pha bib --to-json --qualified` emits
one. If more than one file exists the **JSON wins** (it is the one a human
maintains, so an edit to it must not be overridden by a stale import) and
`pha cite` warns — never silently.

**References are marked, not trusted.** Bibliographic data is exactly what a
model confabulates, so `recordInfo/recordOrigin` (MODS), `record_origin` (JSON)
or `record_origin` (BibTeX) records where the reference came from. A
**model-drafted** reference (`agent-drafted-unverified`) is badged
`[unverified reference]` in every citation unless a human confirms it. A merely
**imported** one — `fetched-from-zotero-unverified`, or a `.bib` with no
provenance field — is the owner's own library data, so a footnote stays clean
while `pha bib` still reports it as not yet reviewed: the two are deliberately
different judgements. An agent may draft a reference when asked, but must mark
it and must not invent a shelfmark or an imprint.

**From Zotero.** Zotero's local API exports MODS directly:

```bash
curl "http://localhost:23119/api/users/0/items/<KEY>?format=mods" -o doc.mods.xml
```

Strip the `<note>` elements before saving — Zotero's export embeds every
annotation and highlight, which is both a leak and 86% of the bytes — and add a
`recordInfo` with the document id, the Zotero key and
`fetched-from-zotero-unverified`. Then convert once, and edit the result:

```bash
pha bib --to-json --write          # every reference -> <stem>.dc.json
pha bib <doc> --to-bibtex          # or a BibTeX entry (and --write to save it)
```

`pha bundle` carries the sidecar with the document; `pha bundle --move` deletes
it too.

### Self-update

`pha update` compares the installed version against the GitHub default branch
(`joaquimrcarvalho/personal-historical-archive@main`) and, if a newer version
is available, offers to install it:

- `pha update --check` only compares and reports (no install).
- `pha update` (or `--yes`) applies the update. If pha was installed as an
  **editable install from a git checkout** (the recommended `uv tool install
  --editable .` layout) the checkout is fast-forwarded with `git pull
  --ff-only` and the new version is active immediately; otherwise it is
  reinstalled from the repository.
- after updating pha, `pha update` runs `pha view install` to install or refresh
  the bundled `dsh-pha` plugin in every DeepSeek Harness profile that uses it.
  A running DSH host loads the plugin at startup, so restart DSH to activate it
  (`pha view status` reports what each profile has).
- **release policy:** any `dsh-pha/` change bumps pha's patch version, so
  `pha update` notices it too. `scripts/bump_release.py patch` updates the three
  version files together; `scripts/check_release_bump.py <base>` keeps CI honest.
  Full runbook and bootstrap notes: [RELEASING.md](RELEASING.md).

> [!NOTE]
> **Archive agent docs refresh automatically.** An archive created with
> `pha init-archive` carries its own `README.md` + `AGENTS.md`. Each `pha`
> run refreshes them in your archive to the current templates, so after a pha
> update the agent-facing docs pick up new guidance without you doing anything.
> It only rewrites a doc when that doc is still exactly what pha wrote (a
> pristine generated file): if you have edited an archive's `README.md` or
> `AGENTS.md`, pha leaves your version alone. The project checkout's own docs
> are never touched.

The **first `pha` run of each day** also performs a lightweight, best-effort
check and prints a one-line notice when an update is pending. This never
blocks or fails a command and can be turned off in `config.yaml`:

```yaml
update:
  enabled: false      # disable the daily startup check
  interval_h: 24      # how often it runs
  timeout: 5          # seconds allowed for the GitHub check
  repo: joaquimrcarvalho/personal-historical-archive
  branch: main
```

or per-invocation with the `PHA_NO_UPDATE_CHECK=1` environment variable.

## Configuration (`config.yaml`)

- `paths.archive_dir` — the single self-contained **data root** (see Data
  layout). Default `.` (the project dir). `pha set archive-dir` writes it here,
  so the location is a tracked, reviewable line; an explicit
  `PHA_ARCHIVE_DIR` in the environment overrides it for one run, which is how
  to keep a machine-specific path out of the committed file. Precedence:
  environment > a legacy `PHA_ARCHIVE_DIR` line in `.env` > this key > the
  **per-user settings** (`~/.config/pha/config.yaml`,
  `%APPDATA%\pha\config.yaml` on Windows; `PHA_CONFIG_DIR` overrides the
  location, and `pha set archive-dir --user`/`--global` writes it) > `.`;
  `pha set archive-dir` also removes the legacy `.env` line, which is what
  makes this key effective. The per-user layer sits below a real project
  `config.yaml` and exists for a machine with **no project around pha** — an
  installed pha started by an MCP/agent wrapper from an arbitrary cwd (often
  `/`), where a project config would not be found at all. When no scope flag is
  given, an existing project `config.yaml` is updated; otherwise the pointer
  goes to the per-user settings, which is what an installed pha/DSH needs.
  `--project` forces (and creates, if needed) the project file.
  The per-user file also carries `paths.archives`, a list of known alternative
  roots. Plain `pha set archive-dir PATH` activates when no default exists and
  otherwise registers the path as an alternative; `pha use archive-dir PATH`
  switches the active/default pointer, `pha list archive-dir` shows the
  registry, and `pha rm archive-dir PATH` unregisters an alternative. Removing
  the active entry needs `--force` or another active choice first; registry
  commands never delete archive files.
- `vision.*` — model server + vision model for extraction
- `embeddings.*` — model server + embedding model; `batch_size` caps how many
  chunks go in each `/embeddings` request (some endpoints reject an input over
  a fixed max, e.g. 200 vectors); `context_tokens`/`max_chars` bound how much
  text fits the model's window (auto-discovered from the server when it reports
  one). **The embedding model is a per-machine
  setting**: which server and model exist on this computer differs between
  machines, so a `embeddings:` block in the **per-user settings**
  (`~/.config/pha/config.yaml`, `%APPDATA%\pha\config.yaml` on Windows) is
  merged key by key over this file. Change it there with `pha set embeddings`
  rather than editing this tracked file; see *Changing the embedding model*.
- `extraction.*` — render dpi, image cap, chunk size/overlap, concurrency
- `search.*` — default mode and result count
- `update.*` — self-update behaviour (see *Self-update* above)

**Changing the embedding model.** On a checkout, this file is tracked by git,
so editing it dirties the repository (and `pha update` pulls with `--ff-only`);
on a wheel install there is no `config.yaml` at all, so pha falls back to the
default compiled into it. Both are the wrong place for a machine-specific
choice, so the per-user settings carry it:

```sh
pha set embeddings                                  # what is effective, and from where
pha set embeddings --model nomic-embed-text \
  --base-url http://127.0.0.1:11434/v1              # Ollama on THIS machine
pha set embeddings --unset                          # back to config.yaml / the default
```

`--base-url`, `--server`, `--backend`, `--batch-size`, `--timeout-s` and the
window controls `--context-tokens`/`--max-chars` work the same way.
`pha doctor` prints the effective model and its source under
*embedding model (semantic search)*. Editing the `embeddings:` block in this
file still works and remains the archive-wide default; a per-user block wins
over it key by key. Changing the model needs `pha reindex` (see below); changing
only the endpoint or batch size does not (use `pha reindex --force` if the
server itself changed).

**The input window is discovered, not assumed.** `/embeddings` reports nothing
when it truncates an over-long input: it cuts it silently and returns a vector
for the beginning. pha therefore asks the server for the configured model's
context (LM Studio's `GET /api/v0/models`, Ollama's `POST /api/show`), falls
back to `embeddings.context_tokens: 2048` when the endpoint does not say, and
sizes every input against it. Discovery can only *shrink* the budget, so
switching to a smaller-window model cannot re-introduce truncation.
`embeddings.max_chars` is an optional hard cap for token-dense scripts (CJK is
~1–2 characters per token, not 4). Notes are embedded **chunk by chunk**, so a
20 kB note no longer gets a vector covering only its first few thousand
characters; page chunks, note chunks and records all use the same budget.

**Switching backends** (e.g. Ollama instead of LM Studio) is a config change:

```yaml
vision:
  base_url: http://127.0.0.1:11434/v1
  model: qwen2.5vl:7b
embeddings:
  base_url: http://127.0.0.1:11434/v1
  model: nomic-embed-text
```

For a single machine, prefer `pha set embeddings --base-url … --model …` over
editing the tracked block above.

After switching the embedding model run `pha reindex` — the stored vectors name
the model that produced them, so a changed model re-embeds every chunk
automatically (no `--force` needed).

**A half-migrated index is reported, not silently searched.** Semantic search
scores only the vectors of the configured model (comparing two models' vectors
is meaningless — with two quantizations of the same model it does not even
error, it just ranks the other one's chunks out). Until `pha reindex` finishes,
`pha status` prints the split (`N embedded with another model`) and each search
returns a `note` naming the model and the command that fixes it. The record
vectors behave the same way (`pha reindex --source records`).

**Re-indexing is incremental.** `pha reindex` re-embeds only the chunks whose
text changed since they were last indexed, plus any whose stored vector came
from a different embed model; every other chunk keeps its stored vector. So
correcting one page of a 900-page volume embeds that page, not the volume —
`pha reindex --doc N --page P` does it for one page of one document, `pha
reindex --doc N` for one document, and `pha scan`/`pha edit` re-index what they
changed themselves (a single-page edit costs a single-page re-embed). Use
`--force` when you want the old behaviour: re-embed every chunk even though its
text is unchanged (e.g. after changing an embedding server's settings rather
than the model name).

**Failure behaviour (why a reindex cannot break a working index).**
`pha reindex` loads the local embed model, so it takes the same single-model
lock as `pha scan`/`pha edit`: if another local-model job is running it refuses
and exits rather than competing for the endpoint (that contention is what
times out `embed()`).

Re-indexing a document replaces its chunks, so pha embeds the new chunks
**before** touching the stored ones. If the embed fails:

- a document that **already has vectors** is left completely untouched — its
  chunks and vectors survive, it is listed as failed (stderr) and `pha
  reindex` exits **3**, so a background/scripted run can tell it apart from a
  successful one. Re-run when the model is back; nothing needs repairing.
- a document with **no vectors yet** (a fresh ingest while the endpoint is
  down) is indexed text-only with a warning, so `pha scan` keeps working with
  zero configuration.

To audit, compare per-document chunk and embedded counts — a document with
`embedded = 0` is searchable by keyword only:

```sql
SELECT c.document_id, COUNT(*) chunks, SUM(c.embedding IS NOT NULL) embedded
FROM chunks c GROUP BY c.document_id HAVING embedded = 0;
```

## Data layout

Everything the archive owns lives under ONE `archive_dir` (default: the
project dir), so the archive is self-contained and copyable as a unit:

```
archive_dir/
  dropbox/documents/        ← individual documents (+ .prompt.md sidecars)
  dropbox/collections/COLX/ ← collections of sources (+ prompt.md, pha.yaml)
  models/                   ← model-interface definitions (default.md seeded with qwen)
  palaeographers/           ← transcription rules (default.md, reference a model)
  editors/                  ← editing rules (default.md, reference a model)
  encoders/                 ← default encoder (default.md) + _sample.md template
  library/                  ← generated per-page markdown (mirrors dropbox)
    collections/letters-from-missons/
      <doc>_<YYYY-MM-DD>/            ← readable folder per document version
        transcription-qwen-local/   ← one folder per palaeographer
          502V.md                   ← one file per page, named after the source
                                    ←   scan (dir-of-images) or page-NNN.md (PDF)
  notes/                    ← your own notes about the sources — the archive's
                              ←   memory, indexed into archive.db and found by
                              ←   `pha search` (see notes/README.md)
  renders/<sha>/            ← cached page JPEGs fed to the VLM
  bin/<stamp>/              <- reversible removals (`pha rm`): dropbox/ + library/
                              copies plus a manifest.json for `pha bin restore`
  archive.db                ← documents / pages / chunks / notes + FTS5 + embeddings
```

### Notes are the archive's memory

`notes/` is where a research session's *conclusions* live: an identification
("Zumbae = Sumba"), a rejected hypothesis, a draft narrative. Unlike everything
else in the archive, a note is not a reading of a source — it is what you
worked out *from* the sources, and it is the one artifact whose value grows
with every session.

So pha indexes the notes beside the pages: `pha search "Timor"` (the default
`--source all`) returns page hits **and** note hits, and a note hit is marked
`kind: "note"` with its `title` and file `path` — never a `document_id` or a
`page_no`, because a note is not a page. `--source notes` searches the notes
alone ("what have I already concluded about this?"), `--source pages` excludes
them.

- **Freshness is automatic.** Every `pha search` — whatever it searches —
  checks the notes folder first and indexes what was added, changed or deleted
  (a note written a minute ago is already findable), so the index cannot go
  stale just because a query only read pages. It writes only when something
  actually changed. `pha scan --watch` also watches `notes/` and indexes a save
  as it happens. An agent that has just written a note can say so explicitly:
  `pha notes index <name>` indexes that one note; `pha notes index` alone
  indexes every changed note, and `pha reindex --source notes` (or `all`) adds
  their embeddings.
- **They are never documents.** No `documents` row, no synthetic page, no
  export, no bundle: `pha status` shows them on their own line and
  `pha list`/`pha export`/`pha scan` never touch them.
- **A note is a conclusion, not evidence.** Search hands you the note's own
  text, and the agent skill `pha-search-context` tells an agent to *offer* the
  notes to you ("the archive also has notes on this — should I read them?")
  and to keep their claims separate from what the source says.

The PROJECT dir (code, versioned) holds only `src/`, `config.yaml`,
`prompts/default_prompt.md`, `prompts/encoder-helper.md`,
`prompts/model-helper.md`, `schema/`, and the builtin `_sample*.md` templates
(the how-to-create `_sample.md` for each stage, plus the ready-to-duplicate
models/palaeographers/editors listed in the sections above). A fresh archive
(`pha init-archive`) is seeded with those samples AND with `default.md`
model/palaeographer/editor/encoder pointing at `qwen/qwen3-vl-8b` (LM Studio),
so it works with zero configuration; refine by adding sidecar `pha.yaml` files
next to documents or collections. Existing installs with the old bundled
layout keep working and can be migrated with `pha migrate-config`.

Per-page files are written **incrementally** while a document is being
extracted, so output is visible immediately (no need to wait for completion).
`pha export` regenerates per-page files from the database without
re-extracting — `pha export --doc N` or `--path collections/COLX` limits it to
one document or collection, which is what you want when repairing a single
document (a blanket export rewrites every library file and would overwrite an
un-imported human correction before `pha review` imported it). Running a
different palaeographer over the same document adds
a sibling `transcription-<palaeographer>/` folder for side-by-side
comparison.

**Library folder naming**: each document version lives in a folder named
`<stem>_<YYYY-MM-DD>` (e.g. `1567-Coimbra_2026-08-22`) — the readable
creation date of that version. When a document's content changes, pha creates
a NEW document row (with a new date), so versions never collide and the old
folder stays on disk. Pages of a directory-of-images document are named after
their source scan (`502V.md`); PDF pages use `page-NNN.md`.

**That name is stored on the document row**, not recomputed: pha writes it
(`documents.library_slug`) when the document is first created and uses the
stored name from then on. It used to be rendered from `created_at` in the
machine's LOCAL timezone on every call, so a machine that changed timezone
looked for — and wrote — a folder under a different date than the one on disk:
one document ended up in two folders, and a filter reading its pages saw none,
wrote no output and still reported success. A document written by an older pha
has no stored name yet; the first time pha writes its library it joins the
folder that already holds the transcription and remembers it.

If a `done` document has **no** library folder at all (a cleanup outside pha,
or a folder written under a date this machine no longer computes), pha now says
so — in `pha status` (as `⚠ library folder missing`, with the command to fix it)
and in `pha doctor` — instead of looking finished. Repair with
`pha export --doc N` (no model is re-run: the text is in the database).

A variant folder may carry a **model suffix** — `edited-<editor>@<model>` — so
the same stage run with a different model keeps both readings side by side. The
bare `edited-<editor>` and `edited-<editor>@<model>` names are **one variant**:
the bare name only means the model was unknown when that folder was written, so
pha lists and resolves only the model-qualified one and never cites or serves
the bare alias. An older pha could write both (`pha cite --edited` then refused
to choose between a reading and itself); the leftover bare folder is harmless —
delete it by hand if you like, and any re-run/`pha export` writes the qualified
name only.

### Reviewing and correcting transcriptions

The library files are meant to be READ and CORRECTED by a historian. Each
document has **two page variants**, and correcting them behaves differently:

- `transcription-<pal>/…` — the palaeographer's ORIGINAL reading (the raw text
  the editor starts from). Correcting this fixes a misreading **at the source**;
  the editor must then re-run to pick up your correction.
- `edited-<editor>/…` — the editor's transformed text (modernized/translated).
  Correcting this fixes the final output and protects it as-is.

**You corrected the TRANSCRIPTION (the original palaeographer reading):**

1. Edit `library/.../transcription-<pal>/502V.md` (keep the YAML front matter;
   change the body).
2. `pha status` shows how many pages have un-imported corrections
   (timestamp-based: a file whose mtime is newer than when pha last wrote it
   is pending).
3. `pha review [--doc N]` imports the corrected text into the database and
   stamps the page **reviewed** — `pha scan` will never re-read that page,
   even with `--reprocess`.
4. `pha edit` **re-runs the editor for just that page**, now from your
   corrected transcription (it detects the raw text changed); other pages are
   untouched.
5. `pha reindex --doc N` so search uses the corrected text and the new edited
   text (only the chunks that changed are re-embedded).

**You corrected the EDITED text (the editor's final output):**

1. Edit `library/.../edited-<editor>/502V.md` (keep the front matter).
2. `pha status`, then `pha review [--doc N]` — the corrected text is imported
   and the edit is stamped **reviewed**, so neither `pha scan` nor `pha edit`
   will ever overwrite it.
3. `pha reindex --doc N`.

Reviewed pages show `reviewed: true` in their front matter.

**Review scope and undoing a review.** `pha review` imports and stamps **only
the files you actually changed** since pha last wrote them — the same set
`pha status` reports. It never touches the rest of the library. (An earlier
version stamped every file it walked, which froze the whole archive against
`pha scan`/`pha edit` — even `--reprocess`.) Two escape hatches:

- `pha review --all` — the deliberate blanket import: reads and stamps every
  library page file, changed or not. Use it when you want the whole library
  declared "human-checked"; it is off by default for exactly that reason.
- `pha review --unset [--doc N [--page P]]` — lifts the **reviewed**
  protection (undo). The text is kept; the pages simply become eligible for
  `pha scan`/`pha edit` again. Scope it to one document, or one page of one
  document, to undo a mistaken review without disturbing the rest.

**Never review while a pass is writing.** A `pha scan`/`pha edit`/`pha reindex`
rewrites library page files as it works, so a file read mid-pass used to look
like a human correction (measured: 435 pages imported when 4 were real).
`pha review` now **refuses** while such a job holds its model-server lock, or
while a document is still `processing` — nothing is imported or stamped; wait
for the pass to finish, or pass `--force` deliberately. `pha review --unset` is
not gated, because releasing a stamp is safe during a pass. A file also counts
as *pending* only when its **body** differs from the stored text, so touching a
page file without changing it is no longer treated as a correction.

Because a `reviewed` page outranks `--reprocess`, `--unset` is the way to
re-run a stage over text a human already touched, and it is also what you
need before applying a new palaeographer/editor (or the planned stage
filters) to an already-reviewed document.

### Re-reading ONE page with a better model (`pha scan --page`)

A document read cheaply end to end can have a few pages a stronger model reads
better. Re-reading the whole volume for one page is wasteful, so name the page:

```bash
pha scan --path collections/COLX/vol04.pdf --page 337 \
         --palaeographer printed-critical-edition --model minimax-m3 --dry-run
```

`--dry-run` prints what would happen — the reading it would replace, whether the
page is pinned, whether it will be refused — and calls no model. Drop it to run:

- only page 337 is rendered and transcribed, with `--palaeographer`/`--model`
  **authoritative for that run** (both halves resolve independently: `--model`
  alone keeps the document's rules, `--palaeographer` alone keeps its model, and
  pairing a VLM prompt with a local OCR engine is warned about);
- the page records the pair that read it (`pages.palaeographer` /
  `palaeographer_model`, and `palaeographer:`/`model:`/`pinned: true` in its
  library front matter);
- it is **pinned**, so a later bulk `pha scan` (or `--reprocess`, or a changed
  collection config) keeps that reading instead of overwriting it;
- the editor re-runs for that page and the indexer re-embeds it (incrementally),
  so search sees the new text immediately;
- every other page, and the document's own configured pair, are untouched.

Notes:

- `--page` may be repeated or comma-separated (`--page 12,337`), and it needs a
  target that resolves to exactly one document (combine with `--path`).
- **A human correction always wins.** If the page's transcription is `reviewed`,
  the command refuses and names it; release it with
  `pha review --unset --doc N --page P` first. A human-corrected *edit* is kept
  and reported.
- Naming the page **is** the intent, so `--page N` re-reads a pinned page and
  re-pins it (reporting the previous pair). To let a bulk pass take the page
  back: `pha scan --unpin --path <doc> --page N` (the text is kept).
  `--no-pin` records provenance without pinning.
- `pha test <doc> --page N --palaeographer X --model Y` previews the same
  override to `.pha-test/` without touching the DB or `library/`.
- After the rescan, `pha status` shows the document as mixed provenance
  (`N pinned`), and `pha page <doc> N --json` reports the page's pair.

### Re-editing ONE page with a better editor (`pha edit --page`)

The same idea for the EDIT stage: a page whose translation came out badly can be
re-edited with another editor and/or model without re-editing the volume.

```bash
pha edit --path collections/COLX/vol04.pdf --page 337 \
         --editor latin-to-english-ocr --model deepseek-v4-flash --dry-run
```

`--page` is repeatable or comma-separated (`--page 12,337`). `--dry-run` prints
the reading it would replace and calls no model. Drop it to run:

- only page 337 is re-edited, with `--editor`/`--model` **authoritative for that
  run** (the halves resolve independently: `--model` alone keeps the document's
  editor, `--editor` alone keeps its model);
- the page records the pair that produced it (`page_edits.editor_model`, and
  `editor:`/`model:`/`pinned: true` in its library front matter). It stays in
  the **document's** `edited-<editor>@<model>` folder — the page file is
  authoritative for its own pair, exactly as a per-page re-read does for the
  transcription;
- it is **pinned**, so a later bulk `pha edit` (or `--reprocess`) keeps that
  reading instead of overwriting it;
- the indexer re-embeds just that page, so search sees the new text immediately;
- the document's configured editor (`documents.editor`), every other page and
  the rest of the collection are untouched.

Notes:

- `--editor`/`--model` **need `--page N`** (a whole-document pass is what the
  `pha.yaml` config is for) and `--path` must resolve to exactly one document.
- **A human correction always wins.** If the page's served edit is `reviewed`,
  the command refuses and names it; release it with
  `pha review --unset --doc N --page P`.
- Naming the page with the *configured* editor (`pha edit --path <doc> --page N`,
  no override) is how you put the document's editor back on one page: it
  re-edits and releases that page's override pin.
- `pha edit --unpin --path <doc> [--page N]` releases the protection without
  changing the text; `--no-pin` records provenance without pinning.
- `pha test <doc> --page N --editor X --model Y` previews the same override to
  `.pha-test/` without touching the DB or `library/`.
- `pha status` reports `N pinned page edit(s)`; `pha page <doc> N --edited
  --json` reports the page's editor pair, and `pha cite` labels the citation
  with the pair the text actually came from.

### Moving / sharing collections between archives (`pha bundle` / `pha unbundle`)

Scanned-and-edited collections can move to ANOTHER archive (a second archive
on the same machine, or a colleague's machine) **without re-running the
palaeographer or editor**. Export from the source archive, import into the
target:

```bash
# on the source archive (A):
pha bundle pfister-letters -o ~/pfister-letters.pha-bundle   # a collection
pha bundle collections/COLX documents/foo.pdf                # or any mix of paths
# transfer the bundle directory (a shared folder / USB / zip)

# on the target archive (B):
pha unbundle ~/pfister-letters.pha-bundle
```

**Move instead of copy**: add `--move` to `pha bundle` to delete the bundled
documents from the source archive once the bundle is fully written (DB rows,
library folders and the copied dropbox files — the bundle is your backup):

```bash
pha bundle pfister-letters --move -o ~/pfister-letters.pha-bundle
pha unbundle ~/pfister-letters.pha-bundle      # on B
```

Files without an archive record are never deleted by `--move` (they were not
bundled); when moving a single document, shared collection files (the
collection's `palaeographer`/`editor` selection files, `encoders/`) are left
in place for sibling documents.

What `pha bundle` packs: the source documents (+ selection files and
collection-local encoders), the finished `library/` transcriptions/edits/
records, the page renders, and the palaeographer/editor/encoder definition
files the collection used. What `pha unbundle` does in B:

- copies the files into B's `dropbox/` (never overwriting existing files
  unless `--force`),
- creates new database rows with **new ids** — B's existing documents are
  untouched (no id collisions, safe to import into a populated archive),
- imports pages, editor outputs, encoder records and the **reviewed** stamps,
  so `pha scan` / `pha edit` / `pha encode` skip these documents instead of
  re-running them,
- installs the model definitions B is missing (B's own definitions are never
  overwritten) and pins the recorded palaeographer/editor via selection
  files, so B resolves the same models as A,
- indexes the text for search (embeddings are best-effort: without an
  embedding endpoint it degrades to keyword search, like `pha reindex`).

Caveats:

- Only documents that were already scanned in A are bundled (`pha scan`
  first if a file has no archive record).
- A document already present in B (same path) is skipped unless `--force`
  (which replaces it). A file whose content differs from the bundle is never
  clobbered without `--force`.
- Re-importing the same bundle is idempotent (already-present documents are
  skipped).
- The `library/` files in B are regenerated from the imported rows, so their
  front matter carries B's `document_id`s and paths.

### Lending a document out to a second machine (`pha handoff`)

`pha bundle` **copies** documents to another archive and gives them **new ids**
— that is what you want for sharing or archiving. `pha handoff` is the other
shape: the document stays where it lives, and a second machine (a big GPU box,
a colleague's laptop, a machine that *can* reach the model server) does the slow
transcription/editing. The work comes back and is merged into the **same
document**, so there is no duplicate and no new id. Use it when the archive
machine cannot reach the models but the document must not be duplicated.

**Every command runs on the machine that owns the archive it touches.** The two
machines never log in to each other: no ssh, no shared keys, no remote paths, no
open port, no daemon. `pha handoff out` writes a **payload directory** and the
trip between the machines is a file copy — a shared folder, a USB stick or a zip
— which is the whole of it. If both machines are on one Tailscale tailnet, pha
will do that copy for you over Taildrop (`--send` / `pha handoff recv`), which
is a convenience, not a requirement.

It is the same three-stage pipeline on both sides — nothing is skipped, it is
just run somewhere else:

```bash
# on the archive that OWNS the document (A):
pha handoff out collections/DI --worker mac-studio -o ~/x/DI.pha-handoff
# transfer the payload directory (a shared folder / USB / zip, or `--send` + `recv` below — no ssh)

# on the WORKING machine (B):
pha handoff in ~/x/DI.pha-handoff      # import it here, left resumable
pha handoff work ~/x/DI.pha-handoff    # scan -> edit -> encode (thin wrapper over the three)
pha handoff back ~/x/DI.pha-handoff    # write the return payload (…-back)
# transfer the *-back directory back to A

# back on A:
pha handoff fetch ~/x/DI.pha-handoff-back   # merge the work into the same document
```

The document does **not** have to have been scanned here first. Handing it out
**registers** it (identity, resolved stages and real page count; no render and
no transcription) — the registration is what the lease is looked up through, so
a local `pha scan` sees it as out, and the worker does the whole job. A target
under `inbox/` is relocated into the dropbox first (`inbox/collections/DI/x.pdf`
→ `dropbox/collections/DI/x.pdf`): only the entries you name, and it refuses to
overwrite a file already there unless `--force-inbox`.

Renders are **not** carried in either direction (the worker re-renders to
extract, and shipping images cross-machine would dwarf the payload). Since a
document handed out before its first scan has no images here, `handoff fetch`
rebuilds any that are missing with the sidecar's settings — the same thing
`pha render [--path … | --doc N]` does on demand. Renders are a derived cache,
so byte-identity across machines is deliberately not required.

#### Moving the payload without ssh keys (`--send` / `pha handoff recv`)

The payload is a directory, and moving a directory between two machines is
normally where the technical cost lands (ssh keys, addresses, remote paths —
twice per hand-over). If both machines are on the **same Tailscale tailnet**,
pha moves it for you with **Taildrop**, which needs no keys, opens no port and
installs nothing:

```bash
# on A (the owner):
pha handoff peers                          # who can receive: name, address, online
pha handoff out collections/DI --send mac-studio

# on B (the worker) — no path to type:
pha handoff recv                           # unpack it and print the next command
pha handoff in <archive>/.pha/handoffs/incoming/DI-20260926   # the path it printed

# …work, then the return trip:
pha handoff back ~/x/DI.pha-handoff --send macbook
# on A:
pha handoff recv && pha handoff fetch <the path it printed>
```

- `--send <peer>` takes a **name substring or an IP** (`mac-studio`,
  `100.68.155.125`); an ambiguous name lists the candidates and stops, and an
  offline machine is refused up front (Taildrop is a direct transfer with no
  server-side queue, so the peer must be awake — which the hand-over design
  already assumes at both ends).
- `pha handoff recv` moves files out of the Tailscale inbox, unpacks them into
  `<archive>/.pha/handoffs/incoming/<id>/`, and **tells you the command to run**;
  it never merges on its own. Re-running it is safe — an already-unpacked
  hand-over is not staged twice. It also finds an archive the macOS app dropped
  in `~/Downloads` (`--no-downloads` turns that off), and `--from PATH` stages a
  file you copied yourself.
- `--wait` blocks until one arrives; `--loop` turns the always-on machine into a
  **drop box** (`pha handoff recv --loop`), receiving each hand-over as it is
  sent. Nothing is installed: stop it with Ctrl-C.
- The archive you receive is a **transport envelope only** — the payload format
  is unchanged, and a member that would escape the staging directory (an
  absolute path, `..`, a symlink) is refused, because a tar from the network is
  untrusted even on a tailnet.
- **Security is the tailnet.** Taildrop is peer-to-peer over WireGuard between
  devices already authenticated to the same tailnet; pha adds no auth of its own
  and exposes no port. Any device on your tailnet can send to you — restrict
  that with tailnet ACLs if you want it tighter.
- Without Tailscale, nothing changes: a shared folder, a USB stick or a zip plus
  the plain directory commands (`pha handoff in DIR`, `pha handoff fetch DIR`)
  still work — and that is the only path there is between two machines that
  cannot see each other at all.

#### Nobody at the keyboard: `pha handoff worker`

Moving the payload without ssh still leaves the *trigger* — someone has to run
`handoff in` / `work` / `back` on the working machine. When that machine is the
always-on box with nobody at it, let pha do the whole job:

```bash
# on the WORKING machine (the Mac mini), once:
pha handoff worker --send-to macbook-air --install    # user LaunchAgent, no admin
pha handoff worker --status                           # installed? running?

# from then on, the owner's side is just:
pha handoff out collections/DI --send mac-mini
# …and the finished result turns up by itself:
pha handoff recv && pha handoff fetch <the path it printed>
```

The worker watches the Tailscale inbox and, for each hand-over that arrives,
runs `in` → `work --resume` → `back` and Taildrops the result back. It is a
genuine convenience wrapper over exactly the commands above: it drives them as
subprocesses, so each stage still reports its own outcome.

- **It waits for you.** Taildrop refuses an offline peer, and a closed MacBook is
  the normal case — so while the owner is unreachable the worker retries every
  `--poll-s` (default 60) and sends when the lid opens. A **misspelled or
  ambiguous peer is not retried forever**: no amount of waiting fixes it, so the
  worker says so and leaves the packed result on disk.
- `--once` drains what is waiting and exits (cron-style); `--max-retries N`
  bounds the wait; without `--install` it just runs in the foreground.
- `--install` writes `~/Library/LaunchAgents/com.personal-historical-archive.
  handoff-worker.plist` (macOS; **no administrator password**, nothing outside
  your home folder and the archive's `.pha/`). It uses the PATH-proof
  `<python> -m personal_historical_archive` form, so it works from a login
  context with a minimal PATH. `--dry-run` prints exactly what would change;
  `--uninstall` stops and removes it. Logs:
  `<archive>/.pha/handoff-worker.log`.
- It **cannot wake a sleeping model server** — LM Studio must be running on the
  working machine, and a stage that finds no model fails loudly in the log
  rather than hanging silently.
- `pha handoff recv --loop` remains the "watch and tell me" mode (it stages and
  prints); `worker` is the "just do it" mode.

`work` is a convenience wrapper: it runs `pha scan --path …`, `pha edit --path …`
and `pha encode --path …` in order, printing each stage's own result. It can
run the whole worker job as ONE command:

```bash
pha handoff work ~/x/DI.pha-handoff --pages 12,337 --resume
```

- `--pages N[,M]` names the pages to work (repeatable or comma-separated).
- `--resume` works **only what is still missing**: it is planned from the
  worker's own database, so an interrupted page list continues exactly where
  it stopped and a document that is already complete is not touched at all.
  There is no progress file to keep in sync, and pages a human has corrected
  on the worker are reported as kept, never re-read. Without `--resume`, a
  named page is a deliberate re-do.
- `--dry-run` prints the exact commands and runs nothing.

Run the stages yourself (with `--reprocess`, `--editor`, whatever the job
needs) when you want finer control — nothing about `pha handoff` requires
`work`.

What travels:

- **A → B**: the source document(s), the pages A already finished, the renders,
  and the model definitions in use. Papers not yet extracted in A are sent as
  the document itself, not as placeholder text, so B resumes exactly the pages
  that are outstanding.
- **B → A**: only the finished work (page text, edits, encoder records) — never
  the source bytes or renders, which A already has. Bibliographic sidecars
  travel too (harmless; they are small and presence-only).

Identity is by content, not by id: a hand-off matches documents on `sha256` plus
the dropbox-relative path, because the two machines have independent databases
and ids mean nothing across them.

**The document is leased while it is out.** `pha scan`, `pha edit`, `pha
encode` and `pha reindex` skip a leased document (naming the hand-off and its
age) so the two machines cannot both transcribe it; `pha status` lists what is
out under "out on hand-over". `pha reindex` matters here: re-embedding while the
worker holds the document is how you get vectors for a document that is about to
change underneath you. To deliberately work on a leased document anyway, pass
`--include-leased`. The lease ends at `pha handoff fetch` (applied) or `pha
handoff cancel <id>` (abandoned — the document becomes usable here again, and
any returned payload for it is refused afterwards).

**Conflicts keep your local reading.** If a page (or an edited page) was
corrected *here* after the hand-out and the worker also produced text for it,
the local version is kept and reported as a conflict — the reviewer's correction
is never silently overwritten by a machine. A page a human corrected *on the
worker* arrives still marked `reviewed` (with their timestamp), so it counts as
a reviewer's correction here too; ordinary machine output comes back unmarked,
exactly as if it had been produced locally. A document processed under a
different palaeographer/editor than A now uses is reported as `stale` so you can
re-run the pass rather than trust it.

Leases live in `<archive>/.pha/handoffs/<id>.json` — machine-local, gitignored,
never archive content. `pha handoff status --json` gives the machine-readable
form, and the read-only MCP tool `pha_handoff_status()` returns the same for a
remote agent.

**Applying a result does not wait for the embedding server.** `pha handoff
fetch` merges the returned rows, rewrites the library files and rebuilds any
missing page images — none of which touches a model — so it takes **no lock**
by default and can never be refused because a scan is running. It prints the
exact follow-up (`pha reindex --doc N …`) and reports `index_doc_ids` for
agents; pass `--index` to embed in the same command, which does take the lock
(and honours `--wait`).

**The worker does not embed hand-over material.** When B imports a hand-out it
records the document set as *received* (same file, `state: "in"`), and `pha scan`
/ `pha edit` there **skip the index** for those documents — the index the worker
built would never reach A (the return payload carries text and provenance, not
vectors), so building it would repeat the same hours of embedding on both
machines (measured: 2,676 pages embedded twice). `pha status` shows such a
document as `index deferred — received for hand-over` instead of
`0 chunks — NOT INDEXED`, and `pha handoff back` reports how many documents it
returned without chunks so the omission is explicit. A received document is *not*
a lease: the worker still scans, edits and encodes it, and `A`'s `fetch` (or a
later `pha reindex --doc N`) builds the chunks. Two escape hatches if you do want
chunks on B: `pha scan --index` / `pha edit --index` for one run, or
`pha handoff cancel <id>` to release the marker permanently.

## Notes on quality & performance

- Extraction is page-by-page; on an M2/24 GB, `qwen3-vl-8b` takes roughly
  10–60 s per page depending on density. `extraction.concurrency` can be
  raised to 2 on 24 GB, but 1 is the safe default.
- Resumable: pages already extracted are skipped on rescan; failed pages are
  retried. Prompt changes or `--reprocess` force re-extraction.
- The VLM output is stored verbatim per page; the default prompt asks for
  `[illegible]` markers and a structured `## Notes` block — tune
  `prompts/default_prompt.md` to your manuscript tradition.
- Semantic search needs an embedding model served at `embeddings.base_url`;
  if it is unreachable, hybrid search degrades to keyword-only (a note is
  returned).

## Alternatives considered (why not X)

| option | fit | gap for this workflow |
| --- | --- | --- |
| [Paperless-ngx](https://github.com/paperless-ngx/paperless-ngx) + AI forks ([paperless-gpt](https://github.com/icereed/paperless-gpt), [Paperless-AIssist](https://nyxtron.github.io/paperless-aissist/)) | turnkey DMS: consumption folder, OCR, tagging, web UI, REST | Docker/Postgres stack; vision extraction targets *metadata* (type, date, sender), not arbitrary per-file content prompts; heavier to run and extend |
| [Docling](https://pypi.org/project/docling/) (IBM) | excellent PDF→structured-text parsing, VLM table/OCR support | a parsing library, not a drop-folder→index→MCP system; no per-file prompt workflow |
| [MinerU](https://github.com/opendatalab/MinerU) + mineru-mcp | strong layout/OCR parsing, MCP wrapper | optimized for printed documents/layout; per-file custom prompts not the model |
| [olmOCR / local-llm-pdf-ocr](https://github.com/ahnafnafee/local-llm-pdf-ocr) | PDF→text with VLMs, web UI | OCR-oriented; no index/search/MCP; no per-file prompts |
| [local-rag](https://github.com/aihaysteve/local-rag) / [mcp-rag](https://github.com/JMRussas/mcp-rag) | sqlite/embeddings RAG + MCP, close to the search half | no VLM document ingestion or per-file prompts |
| [local-mmcp](https://github.com/rorojiao/local-mmcp) | multimodal MCP toolkit for Apple Silicon (oMLX VLM + MinerU + ASR) | general-purpose toolkit, not a manuscript workflow |
