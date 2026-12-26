# AGENTS.md — conventions for agents working in this repo

This file is the **always-loaded contract**: the rules that must not be got
wrong, and a map of where everything else is written down. It is deliberately
short — the detail lives in topic documents that are read *when the task needs
them*.

**Read the pointer that matches the task before you act:**

| If the task is… | Read |
|---|---|
| anything that changes data | this file, first |
| running/altering the pipeline, per-page re-runs, human review | `OPERATING.md` |
| how pha is built, config layers, schema, library layout, engines | `ARCHITECTURE.md` |
| two machines, bundles, hand-over | `MULTI_COMPUTER.md` |
| commands, configuration, quickstart | `README.md` |
| explaining pha to the archive owner | `PIPELINE.md` |
| a release or version bump | `RELEASING.md` |
| running a benchmark, reviewing its gold, scoring or exporting a corpus | `BENCHMARK_TOOL_PLAN.md` (design) and `pha bench --help` |
| filters / bibliography / web UI designs | `FILTERS_PLAN.md`, `BIBLIOGRAPHY_PLAN.md`, `WEB_INTERFACE_PLAN.md` |
| proving which LM Studio model is local vs remote, or that a moved model store still works | `OPERATING.md` §4 (checkout tool `scripts/lmstudio_smoke.py`) |

## Commits, pull requests and GitHub comments

- **Everything an agent writes on GitHub carries a signature line**, as its
  last line: agent-made commits, pull-request descriptions, PR review comments
  and issue comments. Verbatim, with the model actually running the session in
  place of `<model>` (at the time of writing: `DeepSeek V4-1017`):

  `Generated with Personal Historical Archive (https://github.com/joaquimrcarvalho/personal-historical-archive) by <model>, on behalf of Joaquim Carvalho`

  This signature replaces the older bare `Model:` trailer — it names the model
  that did the work and states that the work was done **on Joaquim's behalf**
  (the commit or pull request is the agent's, not his).
- Commits, pull requests and comments made by the human do NOT carry the
  signature — it is manual only (there is no hook).
- **Version bumps are manual and user-driven, but the release unit is the
  whole repository.** The version lives in three places that must stay in
  sync: `pyproject.toml`, `src/personal_historical_archive/__init__.py`, and
  `dsh-pha/package.json`. Bump all three together with
  `python scripts/bump_release.py patch` (or `minor` / `major`). Any change to
  the Python tool or the shipped `dsh-pha` payload must bump the release:
  `pha update` watches remote `__version__`, so an unbumped push never reaches
  installed machines. Repo-only docs/tests do not need a bump unless they must
  reach installed machines. `python scripts/check_release_bump.py origin/main`
  is the CI guard for plugin-only changes. When the human says **"push"** they
  mean push without a bump; **"push and update version"** (or "bump the
  version") means bump first (semver: patch for fixes, minor for features),
  then commit and push. When asked to just "push", advise whether a bump is
  warranted and let the human decide. Full runbook: [RELEASING.md](RELEASING.md).
- Verify with `git log -1 --format='%B'`.

Note: `README.md`, `PIPELINE.md`, `MULTI_COMPUTER.md`, `MCP_CLIENTS.md`,
`HISTORIANS_README.md`, `AGENTS.md`, `HARNESS_INTRODUCTION.md` and
`DSH_PLUGIN.md` are force-included into the wheel (see `pyproject.toml`), so
editing one of them can be a change that reaches installed machines. The
archive's own `AGENTS.md`/`README.md`/`PIPELINE.md` are **generated** from
templates in `src/personal_historical_archive/archive_init.py`, not copied from
these files — the two are independent.

## What pha is

**personal-historical-archive (pha)** — a local archive of historical documents.
CLI `pha`, Python package `personal_historical_archive`
(`src/personal_historical_archive/`). Working branch `main`.

Pipeline: dropbox → palaeographer per-page transcription → optional editor
transform → optional encoder (page-grounded records) → SQLite (FTS5 +
embeddings, raw and edited variants both indexed) → hybrid search + FastMCP
(`pha_*` tools).

`archive_dir` is the **self-contained data root** — `dropbox/`, `models/`,
`palaeographers/`, `editors/`, `encoders/`, `notes/`, `skills/`, `library/`,
`renders/`, `archive.db`, plus the machine-local `pha-location.md` + `.pha/`.
The project dir holds only code, `prompts/`, `schema/` and the `_sample.md`
templates.

The MCP server (`pha mcp`) speaks **stdio** to a local client and **SSE on port
8010** — never 8000, which other local MCP servers and dev servers hold, where
`pha mcp` dies at startup with `address already in use`. `<archive>/pha-location.md`
and `.pha/location.json` record the exact command for *this* machine: use it
verbatim when relaunching a server that died, rather than reconstructing paths.

**`pha bench`** extends this to **benchmark corpora**: several model/prompt
readings of the same pages, aligned entry by entry, reviewed into a human gold,
scored and exported as a static site. Design: `BENCHMARK_TOOL_PLAN.md`; data:
`<archive>/benchmarks/`.

Resolving which archive is in use, and the precedence of environment / legacy
`.env` / project `config.yaml` / per-user settings / default, is documented in
`ARCHITECTURE.md` §1. `pha info` reports the source that won and a
`configured` boolean — `configured: false` means the project-root default, which
is **not** a usable archive. `pha info` creates nothing and never prompts, so it
is the safe discovery probe.

## The rules you must not get wrong

1. **One model per model-server at a time.** `pha scan`, `pha edit`,
   `pha reindex`, `pha test`, `pha unbundle`, `pha handoff fetch` and
   `pha encode --page N` each lock every model-server they will talk to and
   **refuse** (naming the holder) if one is busy. Two jobs may run concurrently
   only if their servers are disjoint.
   Never start an edit/reindex against a server a scan is using — that is what
   fills the disk and costs a document its vectors. Check `pha doctor` and
   `pha_extraction_status` before starting a pass. Full mechanism:
   `ARCHITECTURE.md` §4.
2. **Use `pha rm` / `pha mv`, never a shell `rm` or `mv`.** A shell `mv` makes
   the next scan treat the file as new and re-extract every page; a shell `rm`
   loses the library folder and index. Both commands refuse a `processing`
   document. Details: `OPERATING.md` §4.
3. **A `reviewed` page outranks `--reprocess`.** `pha review --unset` is the
   only way to re-run a stage over human-touched text — required before applying
   a new palaeographer/editor/filter to those pages. The review round-trip is in
   `OPERATING.md` §5.
4. **Probe before installing or re-running.** A missing engine reported by pha is
   really absent (install it, do not retry); an OCR scan needs no LM Studio.
   `ARCHITECTURE.md` §4 lists the resolution order and the install commands.
5. **Never write a resolved API key into a file** — keep `${ENV}` placeholders.
6. **Palaeographer prompts are transcription-only.** They reproduce the page
   faithfully and must not expand abbreviations, modernize, translate or
   normalise names; that belongs in the editor prompt. `ARCHITECTURE.md` §3.

## Benchmark corpora (`pha bench`)

A benchmark corpus holds several readings of the same pages — different models,
different prompts, or both — plus a human-corrected gold. Corpora live under
`<archive>/benchmarks/`; `bench.yaml` declares the reader order, which is the
`1..N` numbering of every comparison and reference file. Design and status:
`BENCHMARK_TOOL_PLAN.md`.

- **Readings** are produced by `pha bench run` — a `pha test` scratch run: no
  archive writes, the model-server lock applies, the editor is off, and every
  reader must name its model. Existing corpora may already have readings;
  `pha bench status <corpus>` is the safe first look.
- **`comparison/` is the aligned edition and agents may edit it.**
  **`reference/` is generated** (regenerate it, never hand-edit). **`human/` is
  the human gold and an agent never edits it** — not to correct, reformat or
  regenerate. Gold is per page (`status`, `reviewed_by`, `readings_hash`); a
  changed reading makes the page **stale**, and stale pages are excluded from
  scoring.
- **`.review/<page>.json` is the reviewer's tick state**, not gold: read it, do
  not treat it as validation.
- **Scoring** (`pha bench score`) uses only `human-corrected`, non-stale pages;
  `n_pages`, partial coverage and the token-level names metric are stated in
  the artefact. `pha bench export` writes a self-contained static site and
  publishes nothing by itself.
- **Adding a reader does not invalidate the gold.** The gold's `readings_hash`
  covers the readers recorded in that page's own front matter, so a page
  reviewed against three readers stays valid when a fourth is added (and is
  scored against it); re-reading or removing one of the recorded readers does
  make it stale. `pha bench add-reader` inserts the new column into row-numbered
  comparisons; hand-aligned pages are skipped unless `--force-lines`, whose line
  mapping must be checked entry by entry.
- The reviewer works in `pha bench serve` (loopback, image beside the readings);
  it writes only `comparison/`, `reference/`, `human/` and `.review/`.

## Stage configuration, in one screen

A collection selects its stages with a **`pha.yaml` sidecar** next to the
documents (nearest-wins per key up the directory chain). Each stage pairs `rules`
with its `model` — **both required** — plus optional `pre:`/`post:` filters and
per-collection `render` settings:

```yaml
palaeographer:
  rules: jesuit-cat1
  model: minimax-m3
editor:                     # or `editor: null` for no editor
  rules: modernise
  model: minimax-m2-5
encoders:
  - rules: table
    model: minimax-m2-5
render: {max_image_px: 3000, jpeg_quality: 88, reading_dpi: 200}
```

An `encoders/` folder is a **library, not a default**: only the ids the
`encoders:` list names run (or a `<stem>.encoder.md` beside the document).
Encoders are structure-specific and scoped to one work's pagination, so they are
never inherited by sibling works — `encoders: []` is the explicit "none".

`render.reading_dpi` (default 200) is the resolution the page images are
reduced to once they no longer have to be read by a model — the always-local
reading copy shown by `pha serve` and the PHA view plugin. A scan re-renders the
pages it reads at `render_dpi`; `pha render --status` sizes the cache and
`pha render --downscale --all` reduces it (see `OPERATING.md` §4).

Model interfaces live in `models/<id>.md`; prompts/rules live in
`palaeographers/`, `editors/`, `encoders/` and carry **no** model. To add one:
duplicate `_sample.md`, rename, edit — the file stem is the id. A change is
picked up by staleness-by-mtime on the next matching pass, so re-run `pha scan` /
`pha edit` / `pha encode` afterwards. Full layering, the builtin `_sample*`
catalogue, and the null editor: `ARCHITECTURE.md` §2–3. How to inspect or change
what a collection is set to: `OPERATING.md` §2–3.

**The embedding model is not a stage** and does not come from `models/`: it is
`embeddings.model` in `config.yaml`, overridable per machine with
`pha set embeddings --model <id>` (per-user settings, wins over `config.yaml`;
`pha doctor` prints the effective model, its source and its input window, which
pha asks the server for). Notes are embedded chunk by chunk, bounded by that
window — never embedded whole. Changing the model needs `pha reindex`.

**A record can be repaired one page at a time.** `pha encode --doc N --page P`
runs one encoder over that page with **no entry detection** (detection is what
can miss a document) and pins the record(s); a later bulk `pha encode` keeps a
pinned record and drops a re-derived duplicate instead of doubling it. A page
that yields no record pins nothing. It takes the encoder's model-server lock;
`--unpin` releases, `--replace` supersedes the same `number` on another page.

## Working in an archive (not this repo)

An agent may be running **from an archive directory**, where the person is almost
always a historian, not a programmer. The communication and permission rules —
plain language, explain before asking for any extra right, never take a
permission that was not granted — are in **`OPERATING.md` §1**, together with the
skills that ship with an archive and the pointer to `PIPELINE.md` for
"explain how this works" questions. Read that section before the first
user-facing answer in an archive.

Before answering a question about an archive or working on it, open
`<archive>/AGENTS.md`, and `ARCHIVE-RULES.md` beside it if there is one.
`pha info` prints the archive's path. They are not loaded automatically
from this checkout.

The archive carries its own generated `AGENTS.md`/`README.md` and its own
`skills/` folder, so an agent working only from the archive directory does not
need this checkout.

## Full usage

`README.md` is the manual. `pha help <readme|pipeline|mcp|historians|agents|multi-computer|harness|view>`
prints the right document and names which copy it found.
