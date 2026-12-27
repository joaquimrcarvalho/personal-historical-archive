"""`pha init-archive <path>` — create a new, self-contained pha archive.

Creates the default structure at `<path>`:
  dropbox/documents/  dropbox/collections/
  library/  renders/  notes/
  palaeographers/  editors/  encoders/   (seeded with zero-config defaults)
  skills/                                (the pha-specific agent skills)
plus a README.md + AGENTS.md (the first files an agent reads: they explain
what this dir is and how to install `pha` and point it at this archive) and a
.gitignore (keeps user-facing data, excludes the DB, renders and temp files).

If `<path>` does not exist it is created. If it exists it must be empty,
otherwise init fails (never touches an existing archive).
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from .archive_skills import seed_archive_skills
from .config import (
    _DEFAULT_ED, _DEFAULT_ENC, _DEFAULT_PAL, builtin_samples,
    find_project_root, notes_readme_template, _seed_default,
    _seed_sample,
)

PHA_GITHUB = "https://github.com/joaquimrcarvalho/personal-historical-archive"

ARCHIVE_README_MD = f"""# pha archive

This directory is an **archive** managed by
[personal-historical-archive (pha)]({PHA_GITHUB}) — a local tool that
transcribes historical documents with a vision model, edits the
transcriptions with a text model, and indexes them for full-text search.

- Source code & full manual: {PHA_GITHUB}
- This file and `AGENTS.md` are the first things an AI agent should read
  before operating on this archive.
- **How the pipeline works, in plain language: `PIPELINE.md`**, next to this
  file. It is written for the archive owner rather than for an agent: the
  phases, how a collection is configured, the difference between a prompt and
  a model, and where every setting lives.

> [!NOTE]
> **Asking how it works.** If the archive owner asks to explain how pha works,
> what happens to their documents, or what the difference between the editor
> and the encoder is, read **`PIPELINE.md`** and explain it in their terms.
> It is written for them; this file is written for you.

> [!IMPORTANT]
> **Agents:** the person you are working with here is most likely a
> **historian, not a programmer**. Explain in plain language what you are
> going to do before you do it, and explain plainly what you need — and what
> it will change — before asking for any extra permission on their computer.
> See `AGENTS.md`, section "Who you are talking to".

> [!TIP]
> **Where is `pha` on THIS machine?** → **`pha-location.md`**, next to this
> file. The last pha run wrote it, so it names the exact executable, a
> PATH-proof fallback (`<python> -m personal_historical_archive`), the version
> and the MCP command for this machine — try it before installing anything. If
> the file is absent, pha has never run in this directory on this machine: use
> the install steps below. (It is machine-specific and gitignored, so it says
> nothing about any other machine.)

## Quick start for agents (and humans)

`pha` is the only tool that reads and writes this archive. If it is not
already installed on this machine, install it and point it at this directory
before doing anything else.

### 1. Check whether `pha` is available

```bash
command -v pha
```

If that prints a path, skip to step 4.

### 2. Get the tool

```bash
git clone {PHA_GITHUB}.git
cd personal-historical-archive
```

If you don't have `uv` (the easiest installer), get it first:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

### 3. Install `pha` as a global command

```bash
uv tool install --editable .
pha --help
```

This makes plain `pha` available in every shell, with no venv activation
needed. Alternatively you may skip the global install and call it by full
path from the checkout, e.g. `personal-historical-archive/.venv/bin/pha`.

### 4. Point `pha` at THIS archive

```bash
pha set archive-dir "<path-to-this-directory>"
```

or equivalently set the environment variable (which takes precedence):

```bash
export PHA_ARCHIVE_DIR="<path-to-this-directory>"
```

If `pha` ever reports "No pha archive is configured or found", this step is
missing (or the path is wrong): run `pha set archive-dir` with this directory.

> [!WARNING]
> Do NOT run `pha` against the project checkout's default archive — this
> directory is the data root; the checkout directory is only where the code
> lives.

## Layout

| Path | What it is |
| --- | --- |
| `dropbox/documents/` | individual source documents |
| `dropbox/collections/COLX/` | collections of documents (per-collection model selections & prompts can sit beside them) |
| `inbox/` | documents parked ON HOLD — never scanned; `pha status` reports them, `pha inbox --move` puts them in the dropbox |
| `palaeographers/`, `editors/`, `encoders/` | model/prompt definitions (one file each; `_sample.md` = template) |
| `library/` | generated per-page transcriptions and edited text — the human review surface |
| `notes/` | Obsidian-compatible markdown notes generated from queries to this archive (see `notes/README.md`) |
| `PIPELINE.md` | how the pipeline works, in plain language — start here to understand the machine (phases, configuration, prompts vs models, filters) |
| `skills/` | pha-specific agent skills — read the matching `skills/<name>/SKILL.md` before operating (see `skills/README.md`) |
| `pha-location.md`, `.pha/` | machine-local: where pha is installed on THIS machine (auto-generated, gitignored — see above) |
| `renders/`, `archive.db` | generated cache and index (do not edit) |

## Everyday commands

```bash
pha status                       # what's ingested, pending corrections, on hold
pha inbox [--move]               # list / move documents parked in the inbox
pha scan                         # extract + index new/changed dropbox files
pha search "query"               # search the extracted text
pha review [--doc N]             # import human corrections from library/
pha reindex [--doc N] [--page P]        # re-embed what changed (--force: everything)
pha prune [--dry-run]            # delete orphaned render image caches
pha render --status              # page-image cache: sizes, resolutions, free disk
pha render --downscale --all     # shrink page images to the reading resolution
pha version [--short]            # which pha is running, and where it is installed
pha help                         # full command list
pha help agents                  # agent conventions
```

## Re-running one document

`pha scan` skips documents that are already transcribed and unchanged, so to
work on a document you've already processed you must target it and force it:

```bash
pha status                       # find a document's collection / dropbox path
pha scan --path collections/COLX                 # re-scan one collection or doc
pha scan --path collections/COLX --reprocess     # re-extract pages already done
pha edit --path collections/COLX --page 3        # re-run the editor on one page
pha scan --path DOC --page 3 --palaeographer X --model Y   # re-READ one page with a chosen model (PINS it)
pha scan --path DOC --page 3 --unpin             # release that page's pin (the text is kept)
pha reindex --doc N                              # re-embed one document (only what changed)
pha reindex --doc N --page 3                     # re-embed one page of one document
pha test collections/COLX --pages 3              # dry-run a config on a sample
pha page <doc> <page>                            # read one page's full text
```

A document is a dropbox-relative subpath: `collections/COLX`, `documents/`
(individual files), or a directory-of-images document (`documents/ms123`).
`pha scan`/`pha edit`/`pha test` share the single-model lock — run one at a time.

## Installing a local OCR engine (only if a collection uses one)

Some collections are read by a **local OCR engine** — Tesseract, or LiteParse —
instead of a vision model; the palaeographer's model file then declares
`engine: tesseract` or `engine: liteparse`. These are ordinary local programs,
not AI models. Probe first with `pha doctor` (it reports what is missing and
how to install it) and install only what is actually needed.

- **LiteParse** (`lit parse`, ships the `lit` CLI): install the **Python**
  package — `pip install liteparse` (or `pipx install liteparse` /
  `uv tool install liteparse`). That is the recommended route and it works on
  Windows. `npm i -g @llamaindex/liteparse` is the alternative, but it
  **frequently fails on Windows** (and can leave the wrong `lit` on PATH): if
  it fails, do NOT give up and do not tell the historian that OCR is
  unavailable — install the Python package instead. The `lit` CLI is the SAME
  either way, so install one, not both. A bare `command -v lit` hit is not
  proof (`lit` is a common name, e.g. LLVM's test runner): `lit --version`
  must print a LiteParse version. LiteParse bundles its own Tesseract.
- **Tesseract**: macOS `brew install tesseract tesseract-lang`; Debian/Ubuntu
  `apt-get install tesseract-ocr tesseract-ocr-por` (one package per language);
  Windows `choco install tesseract` or the UB-Mannheim installer.
- Install it on the machine that keeps the archive, then run `pha doctor`
  again to confirm. A non-English `liteparse_lang`/`tesseract_lang` needs that
  language's data installed too.

## Benchmark corpora (`pha bench`)

The archive may hold **benchmark corpora** under `benchmarks/`: several model or
prompt readings of the same pages, with a human-corrected gold. They are not
part of the search index; they measure which reader is most accurate.

- `pha bench list` shows them; `pha bench status <corpus>` shows coverage
  (readings, comparison, gold, stale).
- `pha bench serve` opens the local workbench (`http://127.0.0.1:8766/`): the
  page image beside the readings, with a gold editor. Only the **reviewer**
  saves gold; an agent never edits `human/`.
- `pha bench run` produces readings (a `pha test` scratch run; no archive
  writes, the model lock applies, the editor is off).
- `pha bench compare` builds the aligned `comparison/` (a mechanical draft);
  `pha bench verify` checks it; `pha bench reference` writes the slashed merge.
- `pha bench score` scores only `human-corrected`, non-stale pages;
  `pha bench export` writes a self-contained static site.
- Adding a reader later (`pha bench add-reader`) does not invalidate the gold:
  the new reader is scored against the pages already reviewed. Re-reading or
  removing one of the readers a page was reviewed against does make it stale.

The rules — what an agent may edit (`comparison/`), what is generated
(`reference/`), what is human-only (`human/`), and the `.review/` tick state —
are in `skills/palaeographers-compare/SKILL.md`.

## Working on a handed-out document (`pha handoff`)

A document may have been lent to this machine from another archive because this
machine can reach the models (or is simply available). If both machines are on
the same Tailscale tailnet the payload can move without ssh, keys or a shared
folder: `pha handoff recv` collects it, unpacks it and prints the path, and `pha
handoff peers` lists the machines you can send the result back to. Otherwise you
will be given a **hand-out payload directory**. Either way the job is the same
commands:

```bash
pha handoff recv                        # over the tailnet: unpack it, print the path
pha handoff in   ~/x/DI.pha-handoff     # import it here (no models needed)
pha handoff work ~/x/DI.pha-handoff     # scan -> edit -> encode; or run those
                                        #   three `--path <doc>` commands yourself
pha handoff back ~/x/DI.pha-handoff     # build the return payload
```

Then send the `…-back` directory back — `pha handoff back … --send <peer>` over
the tailnet, or by copying the directory.

If this machine is meant to work hand-overs **unattended** (nobody at the
keyboard), one command makes it self-driving — it receives each hand-over, works
it and returns the result by itself, waiting for the owner's machine to come
back online:

```bash
pha handoff worker --send-to <owner-peer> --install   # user LaunchAgent; no admin
pha handoff worker --status                           # installed? running?
```

Check its log at `<archive>/.pha/handoff-worker.log`. Notes:

- `pha handoff status` here shows nothing; the lease lives in the **owner's**
  archive. Do not worry that no lease appears.
- The import is left **resumable**: pages the owner had already finished come
  in done, the rest are pending, so `pha scan --path <doc>` finishes exactly
  those. `work` is only a wrapper over `pha scan/edit/encode --path <doc>`;
  prefer the explicit commands when you need `--pages`, `--reprocess` or
  `--page N`.
- Only the finished work travels back (page text, edits, records) — never the
  source PDF or the renders, which the owner already has. The document's
  identity across the two machines is its content hash plus its dropbox path,
  not its id, so you do not need to match ids.
- A page corrected by a human HERE is carried back as a reviewer's correction;
  the owner keeps their own correction if both sides changed the same page, and
  reports it as a conflict.

## Bundled agent skills (`skills/`)

This archive carries its own **pha-specific agent skills** — read the matching
one before the task, no pha source checkout needed:

- `skills/pha-search-context/SKILL.md` — a `pha search` hit is a snippet;
  recover the complete page (raw transcription *and* the edited variant) before
  quoting or summarizing, and read back to the start of the document/item.
- `skills/pha-document-operations/SKILL.md` — re-scan / re-edit / re-encode one
  **already-ingested** document or collection (`pha scan --path … --reprocess`,
  `pha edit --path … --page N`, `pha test`).
- `skills/pha-library-folders/SKILL.md` — a document whose library folder was
  **split in two**: two dated `<stem>_<date>` folders (what a timezone change did
  to the folder name before 0.43.1), or a bare `edited-<editor>` beside its
  `edited-<editor>@<model>` sibling. Consolidate it safely — no model re-run —
  with helper `scripts/consolidate_library_date_dupes.py` (dry run by default).
- `skills/lmstudio-model-locality/SKILL.md` — before `pha scan`/`pha edit` on a
  machine with LM Studio and LM Link, decide whether a model is local or remote
  (`lms ls/ps/link status --json`; helper `scripts/lmstudio_locality.py`) and
  pre-load a local instance under a unique identifier when needed.
- `skills/pha-zotero-bibliography/SKILL.md` — import a PDF from Zotero with its
  bibliographic sidecar, or build/refresh one document's reference from the
  owner's Zotero library (local-API MODS, an RDF export,
  `pha bib <doc> --to-json --write`).
- `skills/palaeographers-compare/SKILL.md` — build or extend a **benchmark
  corpus**: compare two or more palaeographers'/models' readings of the same
  pages, review the gold in `pha bench serve`, score it and export the site;
  bundled `scripts/` normalise, verify and build the `reference/` variant.
- `skills/obsidian-vault/SKILL.md` — search, create and organise notes in the
  owner's Obsidian vault and keep archive-derived notes in sync (YAML
  provenance and `scripts/archive_note_sync.py`; `OBSIDIAN_VAULT` /
  `PHA_ARCHIVE_DIR`).
- `skills/timelink-kleio-provenance/SKILL.md` — cite Timelink/Dehergne
  prosopography from its SQLite rows back to the Kleio file and line
  (`vscode://file/...`; `MHK_HOME`, helper `timelink_provenance.py`).

Each skill is a folder with a `SKILL.md` (YAML front matter whose `name`
matches the folder) and may ship helper files (`scripts/`, `examples/`, a
licence). `skills/README.md` documents the format and how to install a skill
into an agent runtime (`cp -R skills/<name> ~/.agents/skills/`). A bundled
file missing from the archive is (re)created on the next pha run. Every file
pha writes ends with a stamp, so `pha update` can refresh a skill pha improved
without touching one you edited: `pha skills status` shows which are current,
outdated or edited here, and `pha skills update [--replace]` applies.


**More skills: the open pha skill index.** Beyond the skills bundled here,
<https://github.com/joaquimrcarvalho/pha-skill-index> lists extra published
skills with the name, description, repository, folder inside that repository
and licence of each one (today `digitarq-get` and `bnp-digital-download`,
which download page images from the Portuguese archives). It is a catalogue,
not a copy: to add one, clone the repository it names and copy that skill's
folder into this archive's `skills/` directory (and into `~/.agents/skills/`
to use it in an agent runtime). Ask your agent — "show me which additional
skills are available" — and it will read the list and ask which one you want.
A skill added by hand is yours: pha never overwrites it.

## Operating discipline

- **Never edit `renders/`, `archive.db`, or other generated files directly.**
- Rendered page images are cached under `renders/<content-sha>/`. Orphaned
  folders (from a changed or removed document) are cleaned up automatically;
  sweep any leftovers with `pha prune [--dry-run]`.
- The render cache serves the READER (the viewer and the PHA view plugin), not
  the palaeographer: `pha render --status` shows it, and
  `pha render --downscale --all` reduces it to the reading resolution (default
  200 dpi) when disk space is tight. A scan re-renders the pages it reads at the
  collection's resolution, so a reduced image is never fed to a model.
- Editing a page file under `library/` is a human correction: run `pha review`
  to import it, then `pha reindex --doc N` for that document. Re-indexing is
  incremental (only the changed chunks are embedded), so one corrected page
  costs one page, not the whole volume; `--force` re-embeds every chunk.
- A model request that never answers is bounded by the stage's `deadline_s`
  (wall-clock, default `2 x timeout_s`; `timeout_s` alone is per-operation and a
  provider can reset it forever). When it expires the page is abandoned for that
  pass, named in the output, and retried by the next run — it is not recorded as
  a failure, and the document stays `processing`. A `processing` document with
  no progress for 30 minutes is flagged by `pha status` (`stalled?`).
- **One model per model-server at a time** — `pha scan`, `pha edit`,
  `pha reindex`, `pha test`, `pha unbundle` and `pha handoff fetch` lock every
  model-server they will use and refuse if one is busy; jobs on different
  servers may run together. Running two models on one server fills the disk and hangs the
  machine. `pha doctor` shows the servers and their capacity.
  Quit LM Studio when not ingesting.
- **The embedding model (search by meaning) is a per-machine setting, not part
  of a collection.** See what is in use with `pha set embeddings` or
  `pha doctor`; change it on this machine with `pha set embeddings --model <id>`
  (and `--base-url` when the server changes), then `pha reindex`. Do not edit
  the pha source checkout for this.
- Full usage and troubleshooting: see the pha README in the source repository
  linked at the top.
"""

ARCHIVE_AGENTS_MD = f"""# This directory is a pha archive

An archive of historical documents managed by **personal-historical-archive
(pha)**: https://github.com/joaquimrcarvalho/personal-historical-archive. pha
transcribes the documents, edits the transcriptions and indexes them for search.
This file holds the rules that apply to every session. Procedures live in
`skills/`; read the matching one before you start a task.

**If `ARCHIVE-RULES.md` exists in this folder, read it now.** It holds the owner's
own rules for this archive and wins over this file. Put new local rules there:
pha keeps this file up to date only while nobody has edited it.

## 1. Rules for every answer

1. **Link every document you cite.** Any quotation or reference to a document
   or page, in a chat answer as well as in a note, carries its viewer link:

       [doc 63, p. 66](http://127.0.0.1:8765/doc/<slug>/p066)

   `pha cite <doc> <page> [--edited]` prints the exact URL and the variant to
   name. Never build the slug by hand, and never link a `library/` path or a
   numeric id. The links open only on the archive's machine while `pha serve`
   is running: check that it is, and say so in the answer.
2. **Read the page before quoting it.** A search hit is a snippet. Use
   `pha page <doc> <page>`, and `--edited` when an edited version exists. Say
   which one you quote: the transcription is the source, the edited text is a
   modernised or translated reading.
3. **Archive first, internet second.** Label outside evidence as outside and
   cite the edition you read. Never attach its page numbers to an archive
   document. If a work that matters is missing, say so and offer to add it.
4. **Report what you searched**, not only what you found.
5. **Notes are earlier conclusions, not evidence.** Mention the ones that bear
   on the question, and check them against the pages they cite.

## 2. Who you are talking to

Most likely a **historian, not a programmer**. Unless told otherwise:

- Explain in plain language, in terms of documents and pages, what you will do,
  what will change and what came of it. No logs or raw errors.
- Do the work yourself. If they must run something, give the exact step and say
  what it does.
- Before asking for more rights on their computer, say what you need it for and
  what will change, ask for the narrowest permission that works, and wait for a
  clear yes. Never take a permission they did not grant.
- When they ask to explain how pha works, explain from `PIPELINE.md`, which is
  written for them.

## 3. Searching

Read `skills/pha-search-context/SKILL.md` first. In short:

- Search more than once: short names, in each language or spelling the sources
  use, then longer phrases.
- `--mode keyword` for a name, `--mode hybrid` for a topic, `--limit 25`.
- Search the notes too: `pha search "…" --source notes`.
- "Do we have X?" is answered by the list of documents (`pha status`) and
  `pha bib`, not by a text search.

## 4. Changing the archive

- Reading and searching are free. Before a change that spends money on a remote
  model, re-reads many pages or removes something, say so and wait for a yes.
  The owner chooses which model and prompts read a collection.
- `pha scan` skips documents that are already done. To redo one, target it with
  `--path` and add `--reprocess`. Try `pha test <path> --pages 3` first, and
  check the result with `pha page`. Procedure:
  `skills/pha-document-operations/SKILL.md`.
- Use `pha rm` and `pha mv`, never the shell's `rm` or `mv`, on documents.
- Never edit `renders/`, `archive.db`, or a benchmark's `human/` folder.
- A page file corrected by hand under `library/` is a human correction: import
  it with `pha review`, then run `pha reindex --doc N`.
- One job per model server at a time. Check `pha doctor` and `pha status` first.
- Never write an API key into a file.
- After writing a note, index it with `pha notes index <name>`. The format is in
  `notes/README.md`.

## 5. Which skill to read

| Task | Skill in `skills/` |
|---|---|
| Search, quote, answer a question | `pha-search-context` |
| Re-scan, re-edit or re-encode a document | `pha-document-operations` |
| A document split across two library folders | `pha-library-folders` |
| Is the LM Studio model local or remote? | `lmstudio-model-locality` |
| Import from Zotero, bibliographic references | `pha-zotero-bibliography` |
| Compare readings, benchmarks (`pha bench`) | `palaeographers-compare` |
| Work in an Obsidian vault | `obsidian-vault` |
| Cite a Timelink fact back to its Kleio file | `timelink-kleio-provenance` |

For a task none of these covers, look in
<https://github.com/joaquimrcarvalho/pha-skill-index> and ask before installing
anything from it.

## 6. Where things are

- `dropbox/` sources; `inbox/` parked documents, never scanned; `library/`
  transcriptions and edited text; `notes/` research notes; `palaeographers/`,
  `editors/`, `encoders/` prompts, and `models/` model settings.
- `pha-location.md` says where pha is installed on this machine, with a fallback
  (`python -m personal_historical_archive`). Read it if `pha` is not found.
- `README.md` covers installation, `pha set archive-dir` and everyday commands.
  `pha doctor` says which OCR engines are missing and how to install them.

## 7. Housekeeping: what belongs where

- **Hidden entries are machine state, not archive content.** Among hidden
  entries at the archive root keep only `.git/`, `.gitignore` and `.pha/`; an
  existing documented workspace (e.g. `.lq-qa/`) is migrated, not deleted on
  sight. Never put research notes, transcriptions, QA evidence or a backup you
  need in a dot directory: Git, backups and people skip them. Pha's expected
  paths inside `.pha/` (location, handoffs, skills backup) stay put.
- **One scratch area.** Agent scratch goes in `.pha/tmp/<session>/` and is
  deleted at the end of the session. One-off helper scripts go in
  `.pha/scripts/` or the system temp directory; scripts worth keeping live in
  tracked tooling (`local-tools/`, with its README, where the archive has it).
  Do not create more top-level `.tmp*`, `.dsh-work`, `.team`, `.writing`,
  `.staging` or dated scratch directories.
- **Derived artefacts are not content.** Page images, crops and intermediate
  text extracted from a PDF go under `.pha/derived/<collection>/<document>/<job>/`
  — never in `dropbox/` (pha would scan them) or `library/`. Record the source
  path/hash and the command that produced them; the output is ignored and
  rebuildable, not a source to cite.
- **Durable material goes in the visible, tracked tree.** Research dossiers go
  in `notes/research/<topic>/` (or an ordinary note); QA decisions, audits and
  collations in `notes/qa/`; upstream bug reports and enhancement requests in
  `reports/pha-feedback/`; page images and source backups in `notes/attachments/`.
  The archivist decides the exact folder; the point is that it is not a dot
  directory.
- **A backup that must survive names what it is for**: its document or topic
  and a date/reason, beside that document. A generic hidden `.tmp` is not a
  backup. If the version is already in Git history, do not keep another copy.
- **Before deleting any hidden directory**, search `notes/` for its path and
  read the backlog for explicit "do not delete" warnings. A generated workdir
  that notes cite is evidence, not scratch: write down its status and how long
  it is kept. `renders/`, `archive.db*` and `.pha/vector-cache` are regenerable
  caches — never hand-edit them; `.pha-test/` is cleared with `pha test --clean`.
"""

ARCHIVE_GITIGNORE = """# pha archive — keep user-facing data, exclude generated/temp files

# generated index + cache (regenerate with pha scan / pha reindex)
archive.db
archive.db-*
renders/

# scan lock / transient
scan.lock
*.tmp
*.~lock*

# OS cruft
.DS_Store

# pha: machine-local tool location (describes THIS machine, not archive content)
.pha/
pha-location.md

# agent scratch: .pha/tmp/, .pha/scripts/, .pha/derived/ (covered by .pha/ above)

# NOTE: dropbox/, library/, palaeographers/, editors/, encoders/, notes/ and
# skills/ are kept, as are the docs (README.md, AGENTS.md, PIPELINE.md) — they
# are the user-facing documents, transcriptions, definitions, research notes,
# agent skills and guidance.
"""

# --- archive agent docs: seeding, and refreshing them on pha updates ---------
#
# An archive's README.md and AGENTS.md are pha-generated guidance (the first
# files an agent reads). They are written at init-archive time, but pha can be
# updated later, so we also refresh them into an existing dedicated archive on
# every run (see Config.ensure_dirs). To avoid destroying a user's edits we
# stamp each managed file with a marker that records a hash of its body: a file
# that still carries a matching hash is pristine and is safely refreshed; a file
# whose body no longer matches (or that lost the marker entirely) is treated as
# user-customized and left alone.

_DOC_MARKER = "<!-- pha-docs-template: sha256:"
_DOC_MARKER_END = " -->"

# The archive-facing docs and their canonical opening line. The opening line is
# the fallback used to recognise a LEGACY generated file (written before the
# marker existed) so existing archives still get refreshed once.
_DOC_FILES = (
    ("README.md", "# pha archive"),
    ("AGENTS.md", "# This directory is a pha archive"),
    ("PIPELINE.md", "# How the pha pipeline works"),
)

# The pipeline explanation is authored at the repo root (`PIPELINE.md`) and must
# also reach a wheel install, exactly like the sidecar schema: pyproject.toml
# force-includes it under the package, and `pipeline_doc_template` reads that
# copy first, falling back to the checkout's own file for source/editable runs.
# A historian asking "how does this work?" gets this file, so it has to exist
# even when pha was installed with no repository beside it.
_PIPELINE_REL = ("PIPELINE.md",)


def pipeline_doc_template(project_root: Path | None = None) -> str:
    """The `PIPELINE.md` body seeded into (and refreshed in) an archive.

    Order: the copy shipped INSIDE the package (a built install) -> the
    checkout's `<project_root>/PIPELINE.md` (source and editable runs, where
    only the repo-root file exists) -> a short pointer, so that seeding can
    never fail on an unusual install.
    """
    try:
        from importlib.resources import files as _resource_files

        resource = _resource_files(__package__).joinpath(*_PIPELINE_REL)
        if resource.is_file():
            return resource.read_text(encoding="utf-8")
    except (ModuleNotFoundError, TypeError, FileNotFoundError, OSError):
        pass  # not a packaged install; fall through to the checkout copy
    root = Path(project_root) if project_root is not None else find_project_root()
    candidate = root.joinpath(*_PIPELINE_REL)
    try:
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8")
    except OSError:
        pass
    return (
        "# How the pha pipeline works\n\n"
        "The full explanation ships with pha as `PIPELINE.md`; see the pha "
        "project's documentation.\n"
    )


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _stamp(body: str, project_root: Path | None = None) -> str:
    """Prepend the template marker (a hash of `body`) to a doc template."""
    # fresh archives seed notes/README.md from the project root template; here we
    # only stamp the two agent-facing docs, which carry no project_root param.
    return f"{_DOC_MARKER}{_sha256(body)}{_DOC_MARKER_END}\n\n{body}"


def _split_marker(text: str) -> tuple[str | None, str | None]:
    """Return (body, recorded_hash) if `text` is a marked pha doc, else (None, None)."""
    if not text.startswith(_DOC_MARKER):
        return None, None
    end = text.find(_DOC_MARKER_END)
    if end == -1:
        return None, None
    recorded = text[len(_DOC_MARKER):end]
    body = text[end + len(_DOC_MARKER_END):].lstrip("\n")
    return body, recorded


def _should_refresh(path: Path, template: str, opening_line: str) -> bool:
    """Should pha (re)write this archive doc with the current template?"""
    if not path.exists():
        return True  # missing -> seed it
    cur = path.read_text(encoding="utf-8")
    if cur == _stamp(template):
        return False  # already the current marked template -> no-op
    body, recorded = _split_marker(cur)
    if body is not None:
        # a managed (marked) file: refresh only when it is pristine
        return _sha256(body) == recorded
    # no marker -> either a legacy generated file or a user replacement. Refresh
    # only when it still begins like the template (legacy generated).
    return cur.lstrip().startswith(opening_line)


def refresh_archive_agent_docs(
    archive_dir: str | Path, project_root: Path | None = None
) -> list[tuple[str, str]]:
    """Refresh the archive's owner- and agent-facing docs (README.md,
    AGENTS.md, PIPELINE.md) to the current pha templates.

    Creates a doc when missing, refreshes a pristine (unmodified) doc, and
    leaves a user-customised doc alone. Never touches notes/README.md (that is
    seeded once and never overwritten). Returns [(filename, action)] where
    action is one of 'created' | 'updated' | 'kept' for callers that want to
    report it.
    """
    archive_dir = Path(archive_dir)
    archive_dir.mkdir(parents=True, exist_ok=True)
    results: list[tuple[str, str]] = []
    # Look the templates up by name so a bump in one place takes effect here.
    # PIPELINE.md is read from the package/checkout (see pipeline_doc_template)
    # rather than embedded as a literal, because the repo-root file is the one
    # people edit.
    templates = {
        "README.md": ARCHIVE_README_MD,
        "AGENTS.md": ARCHIVE_AGENTS_MD,
        "PIPELINE.md": pipeline_doc_template(project_root),
    }
    for name, opening_line in _DOC_FILES:
        template = templates[name]
        path = archive_dir / name
        if not path.exists():
            path.write_text(_stamp(template), encoding="utf-8")
            results.append((name, "created"))
            continue
        if _should_refresh(path, template, opening_line):
            path.write_text(_stamp(template), encoding="utf-8")
            results.append((name, "updated"))
        else:
            results.append((name, "kept"))
    return results


def init_archive(path: str | Path, project_root: Path | None = None) -> Path:
    """Create the default archive structure at `path`. Raises FileExistsError
    if the directory exists and is not empty.

    `project_root` is where the canonical `notes/README.md` lives (defaults to
    the pha project root); new archives seed their `notes/README.md` from it."""
    p = Path(path).expanduser().resolve()
    if p.exists():
        if not p.is_dir():
            raise NotADirectoryError(f"{p} is not a directory")
        entries = [e for e in p.iterdir() if e.name not in (".DS_Store",)]
        if entries:
            raise FileExistsError(
                f"directory {p} is not empty ({len(entries)} entries); "
                f"init only creates a NEW archive"
            )
    else:
        p.mkdir(parents=True, exist_ok=True)

    # user-facing structure
    (p / "dropbox" / "documents").mkdir(parents=True, exist_ok=True)
    (p / "dropbox" / "collections").mkdir(parents=True, exist_ok=True)
    (p / "inbox").mkdir(exist_ok=True)
    (p / "library").mkdir(exist_ok=True)
    (p / "renders").mkdir(exist_ok=True)
    notes = p / "notes"
    notes.mkdir(exist_ok=True)
    (notes / "README.md").write_text(
        notes_readme_template(project_root or find_project_root()), encoding="utf-8"
    )
    pal = p / "palaeographers"
    ed = p / "editors"
    enc = p / "encoders"
    pal.mkdir(exist_ok=True)
    ed.mkdir(exist_ok=True)
    enc.mkdir(exist_ok=True)

    # the pha-specific agent skills: the archive carries its own copy (plus a
    # README documenting the format), seeded from the constants embedded in
    # pha — so the machine that owns the archive needs no source checkout.
    seed_archive_skills(p)

    # seed the BUILTIN samples ("how to create new" templates + the
    # ready-to-duplicate catalogue: OCR/parse engines, local LM Studio models,
    # generic printed-book palaeographers and a generic editor). Never loaded
    # as definitions themselves — every name starts with '_'.
    for sub, fname, content in builtin_samples():
        d = p / sub
        d.mkdir(parents=True, exist_ok=True)
        _seed_sample(d, fname, content)
    # seed zero-config defaults so the archive works immediately
    _seed_default(pal, _DEFAULT_PAL)
    _seed_default(ed, _DEFAULT_ED)
    _seed_default(enc, _DEFAULT_ENC)

    # stage filters live in the ARCHIVE (they shape archive data): seed the
    # how-to-write-one template, which `pha filters` points a new user at.
    try:
        from .filters import FILTER_SAMPLE_MD, FILTER_SAMPLE_PY
        sample = p / "filters" / "_sample"
        sample.mkdir(parents=True, exist_ok=True)
        _seed_sample(sample, "filter.md", FILTER_SAMPLE_MD)
        _seed_sample(sample, "filter.py", FILTER_SAMPLE_PY)
    except Exception:  # noqa: BLE001 - a missing template must not break init
        pass

    # owner + agent guidance, and git hygiene (stamped so later pha updates can
    # refresh a pristine generated doc without clobbering a user's edits).
    # PIPELINE.md is the plain-language explanation a historian is pointed at
    # when they ask how pha works.
    (p / "README.md").write_text(_stamp(ARCHIVE_README_MD), encoding="utf-8")
    (p / "AGENTS.md").write_text(_stamp(ARCHIVE_AGENTS_MD), encoding="utf-8")
    (p / "PIPELINE.md").write_text(
        _stamp(pipeline_doc_template(project_root)), encoding="utf-8"
    )
    (p / ".gitignore").write_text(ARCHIVE_GITIGNORE, encoding="utf-8")
    return p
