"""The `skills/` folder inside a pha archive.

An archive carries its own **pha-specific agent skills**: short instruction
files that fix the mistakes agents make while operating an archive (a search
hit is a snippet, not a document; an already-ingested document needs a
targeted, forced re-run). They live in the archive itself — a sibling of
`dropbox/`, `library/` and `notes/` — so an agent handed only the archive
directory finds them without the pha source checkout and without network.

Layout (the `~/.agents/skills/` convention agent runtimes use):

    <archive>/skills/README.md          what these are, and the format
    <archive>/skills/<name>/SKILL.md    one skill, YAML front matter + body
    <archive>/skills/<name>/...         helper files the skill ships

The skill files are **embedded in this package** (like `builtin_samples()`),
not read from the source tree: the machine that owns the archive may have pha
installed with no access to the pha repository — which is exactly the situation
these skills exist for. The repo's `skills/<name>/` files are the authored
copies; `tests/test_archive_skills.py` asserts the embedded files match them
byte for byte, so the two cannot drift.

Seeding creates what is missing and stamps what still matches the bundle,
**without replacing outdated text** — a plain command never rewrites the
owner's folder behind their back. Updating is explicit: `pha skills update`
(or `pha update`, which runs it after installing) refreshes the files whose
stamp still matches what pha wrote, and REPORTS the ones the owner edited
instead of touching them. `--replace` is the opt-in that takes pha's version of
an edited file, after backing the local copy up under `.pha/skills-backup/`.

This module deliberately imports nothing from the package, so both
`archive_init.init_archive` and `Config.ensure_dirs` can use it without an
import cycle through `config`.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

_SKILL_DOCUMENT_OPERATIONS = r'''---
name: pha-document-operations
description: Re-run the pha pipeline on one existing document or collection in personal-historical-archive (pha) — re-scan (re-extract), re-edit, or re-encode it — without inspecting the pha source code. Use when the user asks to "rescan", "re-process", "re-run", "re-edit", "re-encode", "scan this document/collection again", or to change how an already-ingested document is processed. Teaches how to find the document's dropbox path, how to force a re-run (pha scan skips unchanged documents unless --reprocess), and how to verify the result.
---

# pha Document Operations

## Before you start: talk to a historian

You are working inside an archive, so the person asking is most likely a
**historian, not a programmer**. Say what you are about to re-run, and why, in
plain language and in terms of their documents — and report the result the same
way. If the job needs anything beyond the archive (installing software, a
password, files elsewhere on the machine), explain in simple words what you
need, what it is for and what will change; ask for the smallest permission that
does the job, and wait for a clear yes.

The pipeline is: dropbox → palaeographer (per-page transcription) → optional
editor → optional encoder → index. Once a document is ingested, **`pha scan`
will not touch it again** unless something changed — an already-transcribed
document whose source is unchanged is reported as `unchanged` and skipped.
So "re-scan this document" is *not* a no-op request you can satisfy with a
plain `pha scan`; you must **target the document** and **force** the pass.

This skill tells you how to find the target, force the re-run, and verify it,
in three capability profiles.

## Determine your profile first

- **Profile C — CLI + files** (you are on the archive machine, or can read
  the `library/` folder). This is the common case: an agent working from the
  archive directory. Commands are `pha …`.
- **Profile D — dsh-pha Harness plugin** (agent on a machine with pha + the
  bundled `dsh-pha` plugin). Tools are `pha_status`, `pha_documents`,
  `pha_document`, `pha_page`, `pha_search`, `pha_archive` and the background
  job tools `pha_job_start` / `pha_job_status` / `pha_job_kill`.
- **Profile M — FastMCP server** (remote agent connected over MCP). Tools are
  `pha_list_documents`, `pha_get_document`, `pha_get_page`,
  `pha_collection_config`, `pha_extraction_status`, `pha_scan_now`,
  `pha_upload`. **Note the limitation:** `pha_scan_now()` scans the *whole*
  dropbox — it accepts no `path`/`reprocess`, so it cannot target one
  document. For a targeted re-run, use Profile C on the archive machine, or
  the dsh-pha `pha_job_start` tool (Profile D).

## The core rule: stale ≠ broken

`pha scan`/`pha edit` decide to (re)process a document by **staleness**, not
by what you want:

- A document re-EXTRACTS when its source changed (mtime/hash), when the
  resolved palaeographer (rules or model) differs from the one recorded, or
  when its prompt/editor changed — **or** when you pass `--reprocess`.
- A document re-EDITS when the editor's rules file or model changed, or the
  paired editor id differs, **or** with `--reprocess`.

So to force a re-run of a document that is otherwise unchanged, pass
`--reprocess`. Without it, expect `unchanged` / `skipped`.

## Workflow

### 1. Find the target's dropbox path

`pha scan --path` and `pha edit --path` take a **dropbox-relative subpath**,
not a document id. A document is one of:

- a collection directory — `collections/COLX`
- a directory-of-images document — `documents/ms123` (each image = one page)
- a single file — `documents/myfile.pdf`

Find it with `pha status` (the collection tree) or, in Profile D, `pha_status`
/ `pha_documents`. In Profile M, `pha_list_documents` returns `collection`
per document so you can build the relative path.

### 2. Force the re-run you were asked for

**Re-extract the transcription (re-scan):**

- C: `pha scan --path collections/COLX --reprocess`
- D: `pha_job_start({ action: 'scan', path: 'collections/COLX', reprocess: true })` then poll `pha_job_status`
- M: cannot target one document — see the limitation note above.

**Re-run the editor pass only:**

- C: `pha edit --path collections/COLX --reprocess`
- C: one page of one document: `pha edit --path collections/COLX --page 3`
- D: `pha_job_start({ action: 'edit', path: 'collections/COLX', reprocess: true })`

**Re-run the encoder:**

- C: `pha encode` (re-runs encoders on documents that have them);
  `pha encode --path collections/COLX` or `--doc <id>` to target ONE
  document/collection; add `--reprocess` to force, and `--dry-run` to list the
  encoders that would run without a model call or a write.
- D: `pha_job_start({ action: 'encode', path: 'collections/COLX', reprocess: true })`
  (or `doc: '<id>'`); there is no dry-run in the job tool.
- one page (repair an entry the bulk **detection** missed): C `pha encode --doc
  <id> --page 3 [--encoder <rules>]` — no detection, the record(s) pinned so a
  later bulk encode keeps them; `--dry-run` plans, `--unpin` releases,
  `--replace` supersedes the same number already stored on another page. D:
  `pha_job_start({ action: 'encode', doc: '<id>', page: 3 })`. A page the model
  finds nothing on pins nothing. New records are keyword-searchable at once;
  `pha reindex --source records --doc <id>` embeds them for semantic search.

**Dry-run a configuration before a full pass** (never touches the DB/library/
renders — writes to `<archive>/.pha-test/`):

- C: `pha test collections/COLX --pages 3` (add `--random` / `--seed`)

**Re-read ONE page with a stronger model** — a bad page must not cost the whole
volume. This is a MODEL re-read (the machine path); use `pha review` for a
human correction.

- C: `pha scan --path collections/COLX/vol04.pdf --page 337 \
       --palaeographer <rules> --model <model>` (add `--dry-run` first: it
  prints the plan and calls no model). Only that page is rendered and
  transcribed, its provenance is recorded, and it is **pinned** so a later bulk
  scan keeps it. The editor and indexer then run for that page automatically —
  do **not** follow with `pha edit`/`pha reindex`.
- C: preview without touching the DB: `pha test <doc> --page 337 --palaeographer <rules> --model <model>`
- C: release the pin (text kept): `pha scan --path <doc> --page 337 --unpin`
- D: `pha_job_start({ action: 'scan', path: '<doc>', page: 337, palaeographer: '<rules>', model: '<model>' })`
- Needs `--path` naming ONE document. A page a human corrected (`reviewed`) is
  refused — release it with `pha review --unset --doc N --page 337` first,
  never by hand-editing around it.

If you only need to find out what a document currently resolves to (which
palaeographer / editor / prompt / encoders), inspect, don't re-run:

- C: `pha palaeographer collections/COLX`, `pha editor collections/COLX`,
  `pha prompts collections/COLX`, `pha encoder [file]`
- D/M: `pha_collection_config('collections/COLX')` (one object with the
  resolved `palaeographer`, `editor`, `prompt` and their `source`).

### 3. Respect the model-server lock

A job holds a lock on **every model-server it will use** (`pha scan`,
`pha edit`, `pha test`, `pha reindex`, `pha unbundle`, `pha handoff fetch`): a
server that loads models just in time keeps one resident, and loading two there
swaps/page-out and fills the disk. Jobs whose servers are disjoint may run
together. Never
start one while another is using the same server — check `pha status` /
`pha_extraction_status` first, and if a pass is running, wait (or, in Profile
D, poll `pha_job_status`). `pha doctor` lists the servers and their capacity.

A job can be skipped **and still exit 0**: `pha test` and `pha edit` take the
same lock as a running `pha scan`, and a blocked test prints "another job is
using a model" and exits without doing anything. Check for a running pass
yourself (`pgrep -fl pha`) rather than trusting the exit code, and never edit a
collection's `pha.yaml` while a scan of that collection is in flight — a
changed editor name writes a second `edited-…` variant and splits the volume.

`pha status`'s "no progress for Nh — stalled?" flag is **unreliable**: it has
been both a false positive (page files were being written the whole time) and
a true one (nothing written for hours). Verify by counting the page files
under `library/…/edited-*/` and looking at their modification times. Note
that `ps` is blocked in the agent sandbox — an empty `ps` result is a denied
command, not proof that a process exited; use `pgrep -fl pha`.

### 4. Verify the result

- `pha status` (D: `pha_status`, M: `pha_extraction_status`) confirms the
  document is now re-processed.
- Read a page's actual text to confirm the new reading:
  - C: `pha page <doc-substring-or-id> <page>` (add `--edited` for the
    edited variant)
  - D: `pha_page(document_id, page_no)`; M: `pha_get_page(document_id, page_no)`
- If the document was a human-corrected page (`reviewed: true` in the library
  file), note that `pha scan` never re-reads it — change the palaeographer or
  use `pha reindex` / `pha edit` as appropriate.

## Quick reference

| Need | C (CLI + files) | D (dsh-pha plugin) | M (FastMCP) |
| --- | --- | --- | --- |
| Find target path | `pha status` | `pha_status` / `pha_documents` | `pha_list_documents` |
| Re-scan one doc | `pha scan --path <p> --reprocess` | `pha_job_start scan path=… reprocess=true` | not supported (whole-dropbox only) |
| Re-edit one doc | `pha edit --path <p> --reprocess` | `pha_job_start edit path=… reprocess=true` | not supported |
| Re-edit one page | `pha edit --path <p> --page 3` | `pha_job_start edit path=… page=3` | not supported |
| Re-read one page (a chosen model) | `pha scan --path <p> --page 3 --palaeographer X --model Y` | `pha_job_start scan path=… page=3 palaeographer=X model=Y` | preview only: `pha test <p> --page 3` |
| Re-encode | `pha encode [--path P|--doc ID] [--reprocess] [--dry-run]` | `pha_job_start encode path=… reprocess=true` | not supported |
| Re-encode one page (a missed entry) | `pha encode --doc <id> --page 3 [--encoder X]` | `pha_job_start encode doc=<id> page=3` | not supported |
| Dry-run config | `pha test <path> --pages 3` | — | — |
| Inspect config | `pha editor/palaeographer/prompts <file>` | `pha_collection_config(<path>)` | `pha_collection_config(<path>)` |
| Verify | `pha status`, `pha page` | `pha_status`, `pha_page` | `pha_extraction_status`, `pha_get_page` |
| Get a page's text | `pha page <doc> <page> [--edited]` | `pha_page(id, page)` | `pha_get_page(id, page)` |
| Handed out to another machine | `pha handoff status` / `pha handoff fetch` | — | `pha_handoff_status()` |

## If the document is leased (out on hand-over)

A re-run that reports **nothing to do** for a document that clearly needs work
may not be a staleness problem: the document can be **leased** to a second
machine (`pha handoff`). `pha scan` / `pha edit` / `pha encode` / `pha reindex`
deliberately skip a leased document, printing the hand-off id and its age.

- Confirm with `pha status` (an "out on hand-over" section) or `pha handoff
  status [--json]`, and check `pha_handoff_status()` over MCP.
- When the second machine's work comes back, apply it with `pha handoff fetch
  <result-dir>` — not with a re-run. A page corrected here afterwards is kept
  and reported as a conflict.
- Release an abandoned loan with `pha handoff cancel <id>`; the document
  becomes usable here again, and any late result for it is then refused.
- Only override deliberately: `--include-leased` makes a scan/edit/encode/
  reindex touch a leased document anyway, which is how two machines end up
  transcribing the same pages.

On the **other** machine (the one that received the payload) nothing is leased:
`pha handoff in <payload>` imports the document and leaves it resumable, then a
plain `pha scan`/`edit`/`encode --path <doc>` finishes it and `pha handoff back`
writes the return payload.

## When not to use this skill

- Uploading a brand-new document (no re-run needed) — use `pha upload` /
  `pha_upload`, then `pha scan`.
- Moving collections between archives — use `pha bundle` / `pha unbundle`
  (no re-scan on the target).
- Simply searching or reading — that is `pha-search-context`.
- Work purely on config (which editor/encoder a collection should use) without
  re-running any pass — the AGENTS.md conventions cover that.

## Checklist

- [ ] Profile determined (C / D / M).
- [ ] Target dropbox-relative path found via `pha status` (or the equivalent).
- [ ] Re-run **forced** with `--reprocess` (or `reprocess: true`) — a plain
      `pha scan` skips an unchanged document as `unchanged`.
- [ ] Single-model lock checked: no other `pha scan`/`edit`/`test` running.
- [ ] Result verified with `pha status` and `pha page` (or the MCP/dsh
      equivalents).
- [ ] If asked to change how a doc is processed (palaeographer/editor/
      encoder), config inspected first, *then* the matching pass re-run.
'''

_SKILL_SEARCH_CONTEXT = '''---
name: pha-search-context
description: Answer from personal-historical-archive (pha) search results — the archive's memory. Use whenever a question concerns the archive's subject matter ("what do we know about X", "why is it so", "do we have X"), and always before searching the internet — the archive is searched first and the web is only a supplement. Use also when an agent has run `pha search` or the `pha_search` tool and must answer from the hits, or when the user asks for the full transcription / edited version behind a snippet. Search more than once (the same name is spelled differently in each collection) and report coverage, not just hits; check the notes first (note hits, `kind` `"note"` — earlier conclusions, not evidence) and offer to read them; answer "do we have X" from the catalogue (`pha status`), never from a full-text hit. Then number the results; before quoting or answering from a page hit, retrieve the complete text of that page (raw transcription and the edited variant when one exists); and when a hit is a page of a multi-page document that appears to have started on an earlier page, pull the earlier pages (back to the document/record start) so the answer has real context, never a bare snippet.
---

# pha Search Context

## Before you start: talk to a historian

You are working inside an archive, so the person asking is most likely a
**historian, not a programmer**. Present what you found in plain language, say
which reading you are quoting (the faithful transcription or the edited text),
and skip the jargon. If a step needs anything beyond the archive — installing
software, a password, files elsewhere on the machine — explain in simple words
what you need and what it will change before asking for it.

pha search covers two different kinds of thing, and confusing them is the
worst mistake an agent can make here:

- **pages** — snippets of the *sources*: a hit points at `(document_id,
  page_no)` plus a `variant` (`raw` transcription or `edited`).
- **notes** — the *researcher's own conclusions* about those sources: an
  identification worked out last month, a rejected hypothesis, a draft
  narrative. A note hit has `kind: "note"`, a `note` name, a `title` and a
  `path`; it is **memory, not evidence**.

The notes matter because they are the cumulative part of the archive: a
question asked today should profit from the answer worked out in March. So a
search is never "just" a page lookup — before answering, check what the
archive already concluded, and say so. But a note can be outdated, partial or
wrong, so never present one as a source.

Agents repeatedly make three mistakes:

0. Answering "what do I have about X" without noticing that the archive
   already contains a note about X — and so re-deriving a conclusion that was
   settled months ago, or contradicting it silently.

1. Answering from the snippet alone, when the passage is mid-document and its
   meaning depends on text from earlier pages (a letter, a register entry, a
   catalogue row begun on a previous folio).
2. Not offering / fetching the full page or full document the hit comes from,
   in the user's preferred variant (faithful transcription vs the
   edited/modernised/translated text).

This skill fixes all of them: **check the notes first, search more than
once, present page hits numbered, then always recover full context before
answering.**

## The archive before the internet

A question about the archive's subject is an **archive question first**. The
order is fixed, and it is not a preference:

1. `notes/` — what the archive already concluded (step 0 below).
2. the pages, records and catalogues — what the sources actually say.
3. the internet — only for what the archive does not hold.

Searching the web first is how an agent ends up citing an online edition of a
book that is sitting in `dropbox/collections/`, and then tells a historian
about their own archive. Published reference works, source editions and
multi-volume corpora are often already here. **Check the holdings before
reaching outside:** `pha status` lists every document with its collection,
`pha bib` reports reference coverage, and `dropbox/collections/` is the shelf
list.

- **Say which is which.** An archive claim cites `(document #12, p. 34, raw
  transcription)`; an external one cites the edition and a URL. Never fold
  both into one undifferentiated list of "sources".
- **An external edition is not the archive's page.** Page numbers, spelling
  and sometimes the text differ between printings; cite the copy you actually
  read, and do not attach an external page number to an archive document.
- **A work that matters and is missing is an acquisition, not a permanent
  exception.** Say the archive lacks it, use the external copy, and offer to
  add it (the Zotero route, or drop the PDF into the dropbox) so the next
  question does not start from the internet again.
- **Never let an external source silently outrank the archive.** If web
  evidence and an archive page disagree, report both and say which is which;
  the archive page is the evidence, the web is context.

## The two capability profiles

The recovery commands differ depending on where the agent runs. Determine your
profile first:

- **Profile M (MCP tools only)** — remote agent connected to the FastMCP
  server. Recovery is done with `pha_get_page(document_id, page_no)` (all
  variants of one page, optional image) and
  `pha_get_document(document_id, max_chars)` (whole raw document, truncated to
  `max_chars` chars, default cap 20000). Browse with `pha_list_documents`.
- **Profile C (CLI + files)** — agent on the archive machine, or one that can
  read the library folder. `pha page DOC PAGE` / `pha page DOC PAGE --edited`
  prints full page text; `pha search --json` shows structured hits; the
  per-page files live under `library/…/<stem>_<date>/`.

An agent that can see the filesystem should still prefer the CLI/MCP for
metadata, but either profile must follow the same numbered-results + context
recovery workflow below.

## Searching well: the coverage loop

One query is not a search. A historical archive holds millions of words in
several languages, and the same person, place or book is spelled differently
in each collection: a Latin form, the vernacular form, an abbreviation, a
hyphenation. A single modern phrase returns a handful of chunks from whatever
volume happens to match it — and *that* is what "partial results" looks like
from the reading side.

Before answering a question **about** the archive, rather than looking up one
known page, work the loop:

1. **Short names first — in each language the sources use — then longer
   phrases.** Start with the modern name, surname alone, the form the sources
   actually use (Latin, old spelling, the abbreviation) and the vernacular
   form; these short queries have found more than long Latin phrases. Then add
   a phrase you would expect to find **on the page**, not in a modern summary.
   A distinctive phrase from the expected passage finds it where a single
   modern keyword buries it.
2. **Both modes.** `pha search "…" --mode keyword` returns only pages that
   contain the words — the right tool for a name, a date, a short quotation.
   `--mode hybrid` adds semantic matches and finds a topic the archive
   discusses in other words. Run the name query in keyword *and* the topic
   query in hybrid; they answer different questions.
3. **Widen the limit.** The default ten hits is a page of results, not the
   corpus. Ask for 15–25 (`--limit 25`) before concluding that a collection
   has nothing.
4. **Sweep the collections.** A person or a place is usually spread across
   several collections — catalogues, letters, reference works, academic
   studies. After the first pass, re-run the best query with
   `--collection collections/<name>` over the collections that could hold the
   answer; the top collection in one query is not the only one.
5. **Ask the notes separately.** `pha search "…" --source notes` finds earlier
   conclusions even when their wording matches no page.
6. **Report the coverage, not just the hits.** Say what you searched and what
   you did not: "pages, records and notes for X, across three collections;
   found in A and B, nothing in C". Then "the archive does not have it" means
   *searched and absent* — a finding — and not *the query missed*.

Run the search from the shell when the archive is on this machine:
`pha search "…" --mode … --source … --limit … --collection …`. In some agent
runtimes the `pha_search` tool is keyword-only and capped at 5–20 hits with no
way to widen it; if that is what you have, say so and use the CLI instead.

### Fanning out: one agent per collection

A sweep across the archive's ~35 collections is parallel work if the runtime can
spawn agents. Split **by collection** (one agent per collection, or one per
group of small ones), or **by name variant** when a single spelling needs to go
everywhere; do not give two agents the same collection.

- The **lead** fixes the variant list (modern name, surname alone, inverted
  order, Latin form, old spelling, role + place), warms the vector cache with
  one search before the fan-out, then merges and deduplicates the answers by
  `(document_id, page_no)` and writes the coverage report. It keeps the note
  search for itself: `--collection` excludes notes.
- **Each agent** runs the variants in keyword mode and one hybrid pass inside
  its collection (`--limit 25`), reads the top hits **fully** (`pha page DOC P`),
  and returns a compact table, not prose: `collection | query | doc | page |
  quote (≤2 lines) | verdict (direct / context / noise)`, plus how many hits the
  query reported and whether any score was tied. Equal scores are a tie — read
  the whole group.
- **Read-only**: a fan-out only searches and reads. No agent writes, reindexes
  or rescans.
- If a hybrid result's `note` says the semantic arm was skipped (a model job
  holds the embed server), pass it on to the lead — that agent searched with
  keyword only.

Do not fan out for a pointed lookup: one query in one collection is faster than
spawning agents for it. Fan out when a sweep over several collections would
otherwise bury one context in hits.

### "Why" questions: the synthesis works, and the sources' vocabulary

A question of the form "why did this happen?" is rarely answered by the primary
document that raises it. The explanation lives in the **synthesis works** — the
province's history, the reference histories, the editorial introductions — which
an archive usually keeps as a collection of their own
(`collections/reference-works/…`). Before concluding that the archive has
nothing:

- **sweep the reference works explicitly**, not the whole archive:
  `pha search "…" --collection collections/reference-works --limit 25`;
- **search in the words the sources use**, not the modern label. For foreigners
  in Portugal a 16th-century page says `estrangeiros`, `os países do Norte`,
  `de Castela`, `província` — while `alemães` or `flamengos` appears, at best,
  in a footnote; an exact-word search then ranks by the footnote;
- **treat equal scores as a tie.** Five hits at the same score are five
  equally plausible pages in no useful order: read them, or narrow the query,
  rather than reporting the first as the best.

### "Do we have X?" is a catalogue question

A full-text search answers *"where is X mentioned?"*, never *"do we own X?"*.
An archive can cite a work a hundred times and not hold it. To answer
ownership:

- check the catalogue, not the text: `pha status` (every document with its
  collection), `pha bib` (reference coverage), or the `dropbox/collections/`
  folder list;
- a search hit that *names* the work is a **citation**, not a holding — say
  "the archive cites it; it does not appear to hold it";
- a note in `notes/` may record the work even when the PDF is absent; say
  where you looked, and never turn "not found by search" into "the archive
  does not have it".

## Workflow

### 0. Check the archive's memory: the notes

Before (and after) looking at pages, find out what the archive already
concluded about the question. This is the step that turns a search into a
conversation with the researcher instead of a re-derivation of their past work.

- A normal `pha search "…"` already includes the notes: `--source all` (the
  default) searches pages + encoder records + `notes/`. Note hits are
  marked `kind: "note"` in `--json` (MCP: `pha_search(..., source="notes")`).
- If the search was run with `--source pages` or `--source records`, or the
  user's question is conceptual ("what do I have about Timor and Sunda?",
  "did I ever look into X?"), run a notes-only search as well:

  ```
  pha search "<the question's key terms>" --source notes
  ```

- **When there are note hits, say so and ask before using them.** Present them
  first, as their own list, and put the question to the user:

  ```
  The archive also has notes on this:
    1. "zumbae-tchamp-pa-identification" — Zumbae (Tchamp-pa) = Sumba
    2. "taprobana" — Taprobana = Ceylon?
  Would you like me to read them too, or answer from the sources alone?
  ```

  Do not bury the offer in a footnote, and do not silently incorporate a
  note's conclusion into an answer the user asked for from the documents.
- **Rank what you offer.** A hit score in `pha search` reflects both *the
  query's words appearing in the note* and *meaning-only similarity*. Notes
  whose text actually contains the query's terms are the strong candidates;
  anything considerably lower scored matched only by meaning and may be
  loosely related — offer the top two or three and say which are loose, rather
  than presenting five unrelated notes as "the answer".
- If the user says yes (or the question is clearly "what have I got on X",
  where their own earlier conclusions are the point), read the note in full:
  - M: the note hit's `text` is the whole note (20000-char cap, `text_truncated`
    when it bites) — read `path` for the rest.
  - C: `pha notes show <name>`, or read `notes/<name>.md`.
- **A note is a prior conclusion, not evidence.** Report it as such ("in a note
  from 2026 you concluded that Zumbae = Sumba, on the strength of Schütte …
  p. 1089"), keep its page citations separate from your own, and when the
  answer matters, verify the claim against the page it cites. A note may be
  wrong, may predate a better reading, or may record a hypothesis you should
  re-test — never present it as if the source said it.
- If there are no note hits, do not invent an "I also checked the notes" line;
  just answer from the sources.

### 0b. After writing a note, index it

When the work of a session produces a note in `<archive>/notes/` (an
identification, a rejected hypothesis, a synthesis of several hits), **index it
before you rely on it or finish**:

```
pha notes index <name>          # the file stem, e.g. zumbae-tchamp-pa-identification
```

Why this is required and not automatic-only:

- `pha search` does sync changed notes before querying — every search, not just
  one that reads notes — so the next question in this session finds the note.
  But a note written at 11:00 and asked about at 15:00 in another tool (an
  editor reading the DB directly, `pha serve`, a second machine) is invisible
  until something triggers the index. Indexing at write time closes that gap.
- The remaining model-side gap is embeddings: a note is indexed **text-only**
  when the embedding server is busy (a running scan) or unreachable, and its
  vectors are filled by the next search that can reach the server, or by
  `pha reindex --source notes`. If the user is about to rely on *meaning*
  rather than wording, say so or run the reindex.
- `pha notes index` with no name indexes every changed note; with one or more
  names it indexes only those. `README.md`, `_`-prefixed files and subfolders
  are not notes and are never indexed — if you wrote one of those by mistake,
  the search will not find it.

State the indexing in the reply when you write a note ("indexed
`<name>` for search"), so the user knows the memory is current.

### 1. Run the search and present hits numbered

After `pha search "…"` (or `pha_search`), list every hit as

```
N. [variant] <filename> [collection] p.<page_no> — document #<id>
   snippet: "…"
```

- Keep the numbering visible: the user refers to results by number.
- A page indexed under both variants may appear as two hits. Where they are
  adjacent, present them as one entry with both variants and explain: *"this
  page is indexed both as the raw transcription and the edited version"*.
  When they are not adjacent, still dedupe by `(document_id, page_no)` in your
  presentation and mention the twin variant exists.
- If a hit's snippet is genuinely enough to answer a factual question exactly
  (a name, a date, a short list item), say the answer comes from the snippet
  and offer the page for verification — do not silently answer from the
  snippet when the user asked about the document.
- Present the **page** hits as their own numbered list, separate from the note
  hits of step 0: the user must be able to tell "what the source says" from
  "what I concluded about it". The two lists are numbered independently, and
  every later reference says which list it means.

### 2. Offer / retrieve the full text behind each hit

Before using *any* hit in an answer, retrieve the **complete page** it came
from, and offer the full document when the hit is one of several pages of the
same item.

- Full page, raw transcription (faithful reading):
  - M: `pha_get_page(<document_id>, <page_no>)` → field `transcribed`.
  - C: `pha page <doc> <page>` or `pha page <doc> <page> --json`.
- Edited variant, when it exists (the page went through the editor — modernised
  spelling and/or translation, named entities refined):
  - M: `pha_get_page(…)` → the `edited` dict (`{editor: text}`); the page has
    an edited version if that dict is non-empty. `encoded` records, when
    present, are structured extracts of the page that START on it (a record
    spanning several pages appears on its start page) — useful for list/record
    questions.
  - C: `pha page <doc> <page> --edited` (errors with a clear message if the
    document has no editor configured or the page was never edited). Checking
    whether an edited version exists: the document has an editor if
    `pha editor <doc>` prints one, or if a `library/…/edited-*/` folder exists
    for its date folder.
- Full document:
  - M: `pha_get_document(<document_id>, max_chars=…)`. It returns raw
    transcription only, page by page (`## Page N`), so raise `max_chars` for
    long documents; if it returns a truncation marker, re-ask with a larger
    cap or fetch pages selectively. If the user wants the whole document in
    edited form, retrieve page by page via `pha_get_page` (`edited` field) —
    there is no single whole-document edited call.
  - C: read the whole library document folder (`transcription-*/` pages) or run
    `pha page <doc> <page>` for each page; `pha page DOC 1` … through the page
    count. `pha export` / document concatenation exists in the library as the
    encoder input (e.g. `concatenated-*.md`) when present.

State clearly which variant you are quoting: raw transcription is the faithful
record of the source; the edited text is a modernised/translated reading — do
not present edited wording as if it were the original.

### 3. Check whether the hit page needs earlier pages

A page of a multi-page document is usually **not** self-contained. Before
answering, decide whether the hit sits mid-document and pull context:

- Look at the document as a whole first (M: `pha_get_document`, C: first page /
  folder listing). Ask:
  - Is this one continuous text (a treatise, a long letter, a diary)? Then a
    hit on page 37 may depend on anything before it — offer / fetch the whole
    document.
  - Is it a *collection of separate items* (letters, catalogue entries, register
    rows)? Then find **which item** the hit belongs to and read that item from
    its own start, not necessarily from page 1.
- Signals that a page continues text started earlier:
  - The page text begins mid-sentence, with a lowercase continuation, or with a
    connector such as *e*, *que*, *—*, *dito*, *o qual*, *…así que*, *«…»*,
    rather than with a heading, rubric, or clear new-item start.
  - The page begins with a word or phrase that refers back (anaphora, resumed
    argument), or an item clearly began on a previous folio (e.g. a letter
    whose first page is earlier, a catalogue person whose row starts on the
    previous page).
  - The snippet itself is a fragment that only makes sense with what precedes.
- **If the page appears to be part of a document/item started earlier, read the
  preceding pages** back to the start of the document or of the item (M: loop
  `pha_get_page` for page_no-1, page_no-2, … until a clean start; C: `pha page`
  the earlier pages / read the earlier library files, e.g. `502V.md` before
  `503.md` in the same folder). Also scan *forward* a page or two to where the
  passage ends if the snippet stops mid-thought.
- Mention the context pull in your reply: *"this hit is on p. 37; the
  passage continues an item that starts on p. 34, so I read pp. 34–37."*
- If you cannot tell whether an earlier page is needed, offer it to the user
  rather than guessing: *"want me to pull the earlier pages of this document?"*

### 4. Answer with grounded citations

Every substantive claim should cite the source it came from, and **every
reference to a document or page carries its viewer link** — in a chat answer as
well as in a note. `pha cite <doc> <page> [--edited]` prints the exact URL and
the variant to name:

```
[doc 63, p. 66](http://127.0.0.1:8765/doc/<slug>/p066)
```

- Name the document, page and variant too: `(document #<id>, p.<page_no>, raw
  transcription | edited [<editor>])`. Never build the slug by hand, and never
  link a `library/` path or a numeric id.
- The link opens only on the archive's machine while `pha serve` is running:
  check that it is, and say so in the answer.
- Quote the *edited* variant only as the modernised reading; quote the *raw*
  transcription when the user wants the original wording.
- If you used a snippet alone (short factual hit), say so; if you used context
  pages, say which.

## Quick reference

| Need | Profile M (MCP) | Profile C (CLI/files) |
| --- | --- | --- |
| Numbered search results | `pha_search` returns list — number it yourself | `pha search "…"` (already numbered); `--json` for structured |
| Exact name / phrase only | `pha_search` (keyword-only in some runtimes) | `pha search "…" --mode keyword` |
| Topic, archive may use other words | — (use the CLI if the tool has no `mode`) | `pha search "…" --mode hybrid` |
| Wider result set | `limit` up to the tool's cap | `--limit 25` |
| One collection only | — | `pha search "…" --collection collections/COLX` |
| Does the archive hold a work? | `pha_list_documents` | `pha status`, `pha bib`, `ls dropbox/collections/` |
| Full page raw | `pha_get_page(id, p)` → `transcribed` | `pha page DOC p` |
| Full page edited | `pha_get_page(id, p)` → `edited` dict | `pha page DOC p --edited` |
| Structured records of page | `pha_get_page` → `encoded` | `pha page … --json` / library files |
| Notes already written on the subject | `pha_search(source="notes")` → `kind: "note"` hits | `pha search "…" --source notes` |
| Read one note in full | the note hit's `text` (cap 20000), else `path` | `pha notes show <name>`, or `notes/<name>.md` |
| What notes exist at all | `pha_search(source="notes")` with a broad term | `pha notes` (list) |
| Whole document | `pha_get_document(id, max_chars)` (raw; edited per page) | read `library/…/<stem>_<date>/` files; `pha page` per page |
| Document metadata / editor | `pha_list_documents` | `pha status`, `pha editor DOC` |
| Is an edited version available? | `edited` non-empty in `pha_get_page` | `pha page DOC P --edited` succeeds; `edited-*/` folder exists |
| Page count / document size | `pha_get_document` → `pages`; `pha_list_documents` | page files in the date folder |

## When not to use this skill

- Local `pha test` runs that never touch the archive DB (scratch output only).
- Work purely on raw source images / renders without any search step.
- If the user is only configuring models/editors/encoders and not searching.

## Checklist

- [ ] The archive was searched **before** the internet; external sources are
      labelled as external, cited to the edition actually read, and a missing
      work that matters was offered for acquisition rather than cited forever.
- [ ] More than one formulation was tried (modern name, the source's own
      spelling, a distinctive phrase from the expected passage), in keyword
      and/or hybrid as appropriate, with `--limit` wide enough to see past the
      first five hits.
- [ ] The collections that could hold the answer were swept, and the coverage
      was reported ("searched A, B; nothing in C") rather than implied.
- [ ] "Do we have X?" was answered from the catalogue (`pha status` /
      `pha bib`), distinguishing a holding from a citation.
- [ ] A "why" question was swept in the reference works and in the sources'
      own vocabulary before saying the archive has nothing, and equal scores
      were read as a tie rather than a ranking.
- [ ] The notes were searched for the subject, and any note hits were
      **offered to the user** before being folded into an answer.
- [ ] A note written or changed in this session was indexed
      (`pha notes index <name>`) before it was cited or the turn ended.
- [ ] A note that was used is reported as an earlier conclusion, kept separate
      from the source evidence, and verified against the page where it matters.
- [ ] Every document/page citation carries its viewer link from `pha cite`;
      the link opens only while `pha serve` is running.
- [ ] Search results presented **numbered**, with document, page, variant.
- [ ] Twin hits (raw + edited of the same page) deduped / explained.
- [ ] No answer given from a bare snippet without offering the full page.
- [ ] Full page fetched (raw) before quoting; edited version fetched/offered
      when the page has one.
- [ ] Whole document offered when the hit is one page of a longer item.
- [ ] Mid-document hits: preceding pages read back to the document/item start
      and the context pull reported.
- [ ] Every claim cites document id, page, and variant (raw vs edited).
- [ ] A sweep that spans several collections was fanned out one agent per
      collection (or per name variant), warmed the cache first, and returned
      the fixed table; the lead deduplicated by (document_id, page_no) and
      reported the coverage.
'''

SKILLS_README_MD = '''# Skills

This folder holds the **agent skills pha bundles with an archive** — short,
self-contained instruction files that tell an AI agent how to operate *this*
archive (and do recurring research tasks on it) without reading the pha source
code. They are the archive's own copy, seeded here when the archive was
created, so an agent that was pointed at this directory alone can find them (no
pha checkout, no network).

Each skill is one folder with a `SKILL.md` inside:

    skills/<name>/SKILL.md

A skill may also ship the files it needs — helper `scripts/`, `examples/`, a
`LICENSE`, its own `README.md`. `pha` seeds every bundled file, so an archive
with no source checkout gets the whole skill, not only the instructions.

Paths inside a skill are relative to the skill's own folder: run its
`scripts/...` from there (or with the full path), not from the archive root.

The `SKILL.md` file starts with YAML front matter carrying a `name` (which
**must match the folder name**) and a `description` (the trigger — when an
agent should reach for it), followed by the instructions:

    ---
    name: pha-search-context
    description: Use when an agent has run `pha search` and must answer ...
    ---

    # pha Search Context
    ...

## How an agent should use these

**Using the archive:** before the matching task, read
`skills/<name>/SKILL.md` and follow it. The eight skills seeded here cover the
most common tasks:

- `pha-search-context` — a search hit is a *snippet*; recover the full page
  (raw and edited) before quoting or summarizing. Also covers the archive's
  **notes** as memory (search them beside the sources, and offer them as
  earlier conclusions to check, never as evidence), the **order of evidence**
  (archive first, the web only as a labelled supplement), the **coverage
  loop** that stops "partial results" (several formulations, both search
  modes, wider limits, a sweep of the collections, and a report of what was
  searched), and "do we have X?" as a *catalogue* question (`pha status`)
  rather than a full-text one.
- `pha-document-operations` — re-scan / re-edit / re-encode one
  **already-ingested** document or collection (`pha scan --path … --reprocess`,
  `pha edit --path … --page N`, `pha test`).
- `pha-library-folders` — find and consolidate a document whose library folder
  was **split in two**: two dated folders (`<stem>_<date>`, what the timezone bug
  did) or a bare `edited-<editor>` beside its `edited-<editor>@<model>` sibling.
  Ships `scripts/consolidate_library_date_dupes.py` (dry run by default; moves
  the encoder deliverables into the canonical folder and parks the remainder
  under `bin/` with a rollback README) and points at
  `pha prune --library-variants` for the bare alias.
- `lmstudio-model-locality` — determine whether an LM Studio model is
  local or remote when LM Link is enabled, before a `pha scan`/`pha edit`;
  helper `scripts/lmstudio_locality.py` joins `lms ls` / `lms ps` / `lms link status`
  and prints the pre-load recipe for a deterministic local instance.
- `pha-zotero-bibliography` — import a PDF from Zotero with its bibliographic
  sidecar, or build/refresh one document's reference from the owner's Zotero
  library (the local API's MODS **and the attachment file itself**, the RDF
  export as the fallback, `pha bib <doc> --to-json --write`, and the provenance
  rules that keep an unverified reference from being cited as fact), and link the
  two records both ways (`record_id` ↔ the item's `pha-doc`/`pha-slug`/`pha-path`
  lines plus a viewer link attachment).
- `palaeographers-compare` — compare two or more palaeographers' (or
  transcription models') readings of the same pages into a uniform comparative
  edition: a `comparison/` folder with one file per page (readings stacked
  under `## Entry-by-entry comparison` plus a `## Key differences on this
  page` list) and an `overview.md`; the compared pages' images are copied to a sibling `images/` folder. Ships `scripts/normalize_comparison.py`
  (skeleton normalisation), `scripts/verify_comparison.py` (skeleton +
  reading-count checks) and `scripts/make_reference.py` (one-line-per-entry
  `reference/` variant); a reviewed `human/` folder is read-only for agents.
- `obsidian-vault` - search, create and organise notes in the owner's
  Obsidian vault (wikilinks, index notes) through Obsidian itself — the MCP
  tools or the `obsidian` CLI, never a filesystem path — and keep
  archive-derived notes in sync: YAML provenance is checked/stamped with
  `scripts/archive_note_sync.py`, which goes through the Local REST API
  (`OBSIDIAN_API_KEY`, `OBSIDIAN_BASE_URL`; `--archive` or `PHA_ARCHIVE_DIR`).
  Every run prints which vault the API is serving, from that vault's
  `.pha-vault.md` sentinel, and the script refuses to write to a vault it cannot
  prove is the intended one (`identify` writes the sentinel, after the user
  confirms).
- `timelink-kleio-provenance` - cite facts from Timelink/Dehergne
  prosopography by going from the SQLite attribute row back to the Kleio
  file and line, and render a `vscode://file/<absolute-path>:<line>` link;
  helper `timelink_provenance.py` (`MHK_HOME`).

**Installing them into an agent runtime:** some runtimes (DeepSeek Harness —
<https://www.deepseek.com/en/harness/> — and other tools that read the shared
agent-skills convention) discover skills from
a user-level directory instead of the archive. Copy the whole skill folder
there — including any `scripts/`, `examples/`, … files it ships:

    cp -R skills/palaeographers-compare ~/.agents/skills/

Keep the folder names unchanged — a skill's front-matter `name` must match its
folder name.

## More skills: the open pha skill index

The skills above ship with pha. More are published openly and listed — with the
repository and folder each one lives in — in the **pha skill index**:

    https://github.com/joaquimrcarvalho/pha-skill-index

The index holds only the list. For each skill it gives the name, what it does,
the repository, the folder inside that repository, and the licence (today
`digitarq-get` and `bnp-digital-download`, which download page images from the
Portuguese archives). Its README is written for agents: present the list, then
**ask which one to install** — never invent a skill, a URL or a path that is
not in the index.

To add one to this archive, clone the repository and copy the folder the index
names:

    git clone --depth 1 <repository URL> /tmp/pha-skill
    cp -R /tmp/pha-skill/<skill path> skills/<name>

Then read `skills/<name>/SKILL.md` before the task it covers, and install it
into your agent runtime as above (`cp -R skills/<name> ~/.agents/skills/`). A
skill you add by hand is yours: pha seeds only its own and never touches a
folder it did not write.

## Editing and updating

`pha` seeds this folder from the skills bundled with the installed pha
version, and it keeps improving them — a skill is guidance an agent obeys, so
a stale copy is worse than none. Every file pha writes carries a **stamp** at
the end recording a hash of what it wrote:

    <!-- pha-skill-template: sha256:… -->      (in a .md file)
    # pha-skill-template: sha256:…             (in a script)

That stamp is how pha tells your work from its own:

- **Untouched** (stamp still matches): refreshed on `pha update` or
  `pha skills update`, silently — that is how an improved skill reaches an
  existing archive.
- **Edited by you** (the text no longer matches the stamp, or you appended
  something after it): **never overwritten**. `pha skills status` lists it and
  `pha update` tells you it was kept. To take pha's version anyway:

      pha skills update --replace pha-search-context

  Your copy is written to `.pha/skills-backup/<date>/` first, so the choice is
  reversible. `--replace` with no name takes pha's version of every edited
  file; `--skill <path>` limits it.
- **Written before pha stamped skills** (no stamp, and different from the
  installed pha's copy): pha cannot prove it is untouched, so it treats it as
  yours and reports it as `unverified` rather than guessing. `--replace` is
  again the explicit way to take pha's version.
- A bundled file you delete is re-created; a whole skill added in a newer pha
  version appears on the next run.

Add your own skills — any folder holding a `SKILL.md` conforming to the format
above — and edit or extend the bundled ones freely. Only bundled files are
compared; a folder of your own is never read, reported or replaced.
'''

_SKILL_ZOTERO_BIBLIOGRAPHY = '''---
name: pha-zotero-bibliography
description: Import a PDF from Zotero into personal-historical-archive (pha) and give it a bibliographic sidecar, and build or refresh the reference of a document already in the archive from the owner's Zotero library. Use when the user says they "exported from Zotero", hands over a Zotero RDF or MODS export file, asks to "add the bibliographic data / reference / citation" to a document, or wants a sidecar (`<stem>.dc.json`) beside a PDF. Covers the Zotero local API (MODS and the attachment file), the Zotero RDF export package, where the PDF belongs, the sidecar formats, the provenance rules that stop an unverified reference from being cited as fact, and the backlinks that tie a Zotero item to its archive document (`record_id` ↔ the item's `extra` plus a viewer link attachment).
---

# pha Zotero Bibliography

Three jobs, one skill:

- **Import** a PDF that lives in Zotero (or in a Zotero export package) into
  the archive, with its reference beside it.
- **Build or refresh the reference** of a document that is *already* in the
  archive, from the matching Zotero record.
- **Link the two records** once both exist, so each says where the other is
  (`record_id` in the sidecar, `pha-doc`/`pha-slug`/`pha-path` in the item's
  `extra`, plus a clickable viewer link).

## Before you start: talk to a historian

You are working inside an archive, so the person asking is most likely a
**historian, not a programmer**. Say what you are about to import or record,
and why, in plain language and in terms of their documents — "I'm adding the
catalogue to your ANTT collection with its full reference from your Zotero
library", not "writing a sidecar". If the job needs anything beyond the archive
(reaching Zotero on the machine, installing something), explain in simple words
what you need, what it is for and what will change, and wait for a clear yes.

**A new document's reading route is the owner's decision, not yours.** When an
import creates a new collection (or the first document in one), the palaeographer
and editor are chosen by the person who owns the archive: read `palaeographers/`
and `editors/`, offer the two or three candidates that fit (script, language,
printed vs manuscript, single vs double column) with one line each, and **wait
for a clear yes before writing a `pha.yaml`** — do not write it and then report
it. If nothing fits, say so and park it with `editor: null` rather than forcing a
weak route; the document can wait in `inbox/`, which is never scanned.

**A wrong reference reads exactly like a correct one.** Everything below exists
to stop a plausible-looking citation from being treated as fact. When in doubt,
record less and mark it unverified.

## What a bibliographic sidecar is

A document may carry its reference in a file **beside it**, all parsing to the
same record, so the format never changes how a citation looks:

| file | role |
| --- | --- |
| `<stem>.dc.json` | JSON — **the form a human edits** |
| `<stem>.mods.xml` | MODS 3.8 — a machine interchange format (what Zotero exports) |
| `<stem>.bib` | BibTeX — the form an agent can draft from a scan |

Rules that follow from that:

- **Same stem as the document**, in the document's own folder. A
  directory-of-images document keeps it *inside* the folder
  (`vol04/vol04.dc.json`).
- **Presence only — no inheritance, no default.** A document with no sidecar
  simply has no reference. Never copy a neighbour's reference and never add a
  sidecar "to fill in" a collection: an inherited reference is a confidently
  wrong citation, which is worse than none.
- **JSON wins.** If more than one is present, `pha cite` uses the JSON and
  warns; resolve it (`pha bib --check` reports it). The clean end state is
  **one** sidecar per document — the `.dc.json`.
- Key spelling is forgiving (`part_number`, `partNumber`, `dcterms:partNumber`
  are one field), so a qualified Dublin Core JSON-LD record works too.

## Determine your profile first

- **C — CLI + files** (you are on the archive machine). Zotero runs on this
  machine and answers on `http://localhost:23119`. This is the normal case.
- **D — dsh-pha plugin**: the `pha_*` model tools plus the archive's files.
  The Zotero API calls still have to run on the archive machine.
- **M — FastMCP** (remote agent): you **cannot reach the owner's Zotero** —
  `localhost:23119` is on their machine, not yours. Ask the operator to run the
  one `curl` below and hand you the MODS, or to drop it in the archive; then
  use `pha_upload` to push content into the dropbox and `pha_scan_now()`.

## Route A — the Zotero local API (preferred)

Zotero 10+ exposes a local API while it is running — read freely; writing (the
item's `extra`, a link attachment) needs a confirmation from the user, see
*Linking the two records*:

    curl "http://localhost:23119/api/users/0/items/<KEY>?format=mods"

- **Find `<KEY>`** — search the API, or in Zotero right-click the item and
  choose *Show Items…*/look at its key in the right pane:
  `curl --get --data-urlencode "q=<title words>" --data "qmode=titleCreatorYear&limit=5" "http://localhost:23119/api/users/0/items"`
  returns JSON with each item's `key`.
  **`itemID` is NOT a query filter.** A request like
  `?itemID=18283` is *silently ignored* and returns the library's first items —
  a real trap: check that the returned `title` is the work you meant.
- **Zotero not running / API off?** A connection error means Zotero is closed;
  `403` means the local API is switched off in Zotero's advanced settings. On
  **Zotero 9 or older** the answer carries no `Zotero-Server-ID` header and the
  API is **read-only** — reading is still fine.
- **Never read `~/Zotero/zotero.sqlite`.** While Zotero is running, current
  data lives in the write-ahead log, so a `mode=ro` connection returns a
  **stale snapshot** and can mis-map `items.itemID` → `items.key` — silently
  yielding wrong answers that look authoritative. (This really happened: a
  stale read made one Zotero record look like a different edition, and the
  wrong conclusion was reported.) The local API is the reading route.
- **Strip `<note>` before saving.** Zotero's MODS embeds every annotation and
  highlight the owner wrote (~86% of the bytes). They are not bibliographic
  data and must not be republished:

      python3 - <<'PY'
      import xml.etree.ElementTree as ET
      src, dst = "item.mods.xml", "REF.mods.xml"
      tree = ET.parse(src); root = tree.getroot()
      parent = {c: p for p in root.iter() for c in p}
      for note in [e for e in root.iter() if e.tag.rsplit("}", 1)[-1] == "note"]:
          parent[note].remove(note)
      tree.write(dst, encoding="utf-8", xml_declaration=True)
      PY

### Getting the PDF itself (no export needed)

The same local API also says where the item's file lives, so a PDF already in
Zotero does **not** need *Export Items*:

    # 1. the item's attachments — key, filename, contentType, linkMode
    curl "http://localhost:23119/api/users/0/items/<ITEMKEY>/children?itemType=attachment"

    # 2. the file's absolute path, in the redirect (a file:/// Location header)
    curl -s -D - -o /dev/null "http://localhost:23119/api/users/0/items/<ATTACHMENTKEY>/file"

`/file` answers **302** with `Location: file:///<absolute path>`; copy that file
into the archive (see *Where the PDF goes*). `curl -L` will **not** follow a
`file://` URL, so read the header rather than expecting bytes.

**Do not guess the storage root.** Zotero's data directory is configurable and is
often not `~/Zotero` — an iCloud Drive folder, an external volume, a second
profile. A `~/Zotero` left over from an earlier install looks right and can be
years stale, while the redirect is authoritative. `linkMode: imported_file` and
`imported_url` have a file; `linked_url` (an HTML snapshot, a bookmark) does not;
`linked_file` points outside the storage tree, still at an absolute path.

## Route B — a Zotero RDF export package

*Export Items* with **Format: RDF** produces a folder holding `<name>.rdf` plus
the PDFs under `files/<itemID>/`. This route needs no running Zotero, and it is
how a Zotero item travels *with* its file. It is **lossy** — often no
publisher, date, ISBN or volume — so if Zotero is reachable, prefer Route A.

**It is the fallback, not the default.** Use it when Zotero is not running (no
local API), when the export was made on another machine, or when the item has no
file attachment at all (an Internet Archive identifier, a `linked_url`-only
bookmark). Otherwise Route A gives the record *and* the file in one step, with no
manual export and no staging folder to clean up.

Reading the RDF:

- The **item** is the child of `rdf:RDF` that is neither `z:Attachment` nor
  `bib:Memo`.
- A **`bib:Memo` is a Zotero note**, i.e. the owner's annotation — never
  bibliographic data; drop it.
- Each `z:Attachment` carries `z:path@rdf:resource` = `files/<itemID>/<name>`,
  the PDF to move.
- `rdf:about="#item_N"` on the item is the Zotero **itemID** (not the 8-char
  key); it is a fine `record_id` when the key is not available.

Field mapping (Zotero RDF → sidecar):

| RDF | sidecar |
| --- | --- |
| `dc:title` | `title` |
| `bib:authors/rdf:Seq/rdf:li/foaf:Person` (`foaf:surname`, `foaf:givenName`) | `creators` (`"Surname, Given"`, role `aut`) |
| `dc:date` | `date_issued` |
| `dc:publisher/foaf:Organization/foaf:name` | `publisher` |
| `z:language` | `language` |
| `z:itemType` | `type` (`text`) + `genre` (`book`, `article`, `chapter`, `thesis`, `manuscript`, `report`, `misc`) |
| `z:archive` | `repository` |
| `dc:coverage` | `shelfmark` |
| attachment `dc:identifier/dcterms:URI/rdf:value` | `url` |

## Where the PDF goes

- **`dropbox/collections/<collection>/`** — a collection is just a folder under
  the dropbox. Put it where the user's own words (or their inbox layout) point;
  if it is genuinely unclear, ask rather than invent a new collection.
- **Filename**: a stable lowercase-hyphenated slug (`antt-armario-jesuitico-catalogo.pdf`),
  or the original name when that is already good. The sidecar must share the
  stem exactly.
- **`inbox/` is a hold area** — never scanned. `pha inbox` lists it and
  `pha inbox --move` relocates an entry into the dropbox **mirroring its
  relative path** (`inbox/collections/COLX/a.pdf` → `dropbox/collections/COLX/a.pdf`).
- **Coming from Route A**: **copy** the file, never move it — Zotero still owns
  its storage copy, and moving it silently empties the item's attachment.
- **Coming from Route B**: copy the PDFs out of the export's `files/`, leaving
  the `<name>.rdf` beside them until the sidecar is written. The export folder is
  **scratch, not provenance**: once the PDFs are parked in `inbox/` or the
  dropbox, delete it. It is a one-shot carrier that pha neither scans nor tracks,
  and a staging folder that accumulates is not an archive.
- A Zotero export of one work can arrive as several PDFs (parts of a book).
  Each file is a separate document, and **each needs its own sidecar** —
  presence-only means no sharing. (Joining the parts into one file first is
  fine too; then there is one document and one sidecar.)

## A Zotero export package: `zotero-export/` is staging, then `inbox/`

An *Export Items* package dropped in **`zotero-export/`** at the archive root
is **staging**, not archive content: the folder is gitignored and sits outside
both `dropbox/` and `inbox/`, so pha never scans it.

The route, in order:

1. the package lands in `zotero-export/`;
2. its PDFs are moved to **`inbox/collections/<collection>/`**, each with its
   own bibliographic sidecar sharing the stem;
3. the **palaeographer and editor for that collection are chosen** into a
   `pha.yaml` sidecar beside the documents (the owner decides — see *Before
   you start*);
4. **once the content is parked in `inbox/`, delete the export folder from
   `zotero-export/`** — the inbox copy is the record, and the staging folder
   must not accumulate.

`inbox/` is a **hold area: nothing in it is ever scanned** (`pha status` lists
it; `pha inbox --move` later relocates it into the dropbox, mirroring its
relative path).

## Writing the sidecar

**Never hand-craft MODS XML, and never ask a human to edit it.** Convert it
once, then keep the JSON:

    pha bib <doc> --to-json --write          # writes <stem>.dc.json, drops the other formats
    pha bib <doc> --to-bibtex --write        # BibTeX instead
    pha bib <doc> --to-json --write --keep-others   # keep the .mods.xml/.bib as well
    pha bib <doc> --to-json --qualified      # Dublin Core JSON-LD (dcterms:/pha: keys)

`--to-json`/`--to-bibtex` only *print* unless you add `--write`. `<doc>` is a
document id or a filename substring, so the document must already be known to
the archive: for a **brand-new** PDF, place it in the dropbox and `pha scan`
it first (the sidecar may be added before or after — a reference never
re-transcribes anything).

For a **Route B (RDF)** import there is no MODS to convert, so write the JSON
with pha's own emitter, which guarantees the file parses back identically:

    python3 - <<'PY'
    import pathlib
    from personal_historical_archive import bibliography as B
    bib = B.Bibliography(
        title="Armário Jesuítico: catálogo",
        creators=[B.Name(name="Braga, Joana", role="aut")],
        type="text", genre="book",
        place="Lisboa", publisher="Arquivo Nacional da Torre do Tombo",
        date_issued="2020", language="pt", url="https://…",
        record_id="67CD94VL",
        record_origin="imported-from-zotero-rdf-unverified",
    )
    pathlib.Path("antt-armario-jesuitico-catalogo.dc.json").write_text(
        B.to_dc_json_text(bib), encoding="utf-8")
    PY

Keep the source `.rdf` beside the document as `<stem>.zotero.rdf` if the user
wants the raw export kept — pha ignores unknown suffixes, so it stays out of
the way.

## Provenance: mark, never assert

`record_origin` decides how the reference is reported. Set it honestly:

| value | meaning | effect |
| --- | --- | --- |
| `fetched-from-zotero-unverified` | read from the owner's library via the API | reported by `pha bib`, **not** badged in citations |
| `imported-from-zotero-rdf-unverified` | same, from an RDF export | as above |
| `imported-from-internet-archive-unverified` | another maintained source | as above |
| `agent-drafted-unverified` | **a model drafted it** (e.g. from a title page) | every citation ends `[unverified reference]` |
| `human-supplied` / `human-confirmed` / `human-reviewed` | a person checked it | treated as verified |

- Anything containing `zotero`, `imported` or `unverified` counts as
  not-yet-reviewed; anything containing `agent`/`draft` also badges the
  citation; a human marker always wins.
- **Only a human may set a `human-*` marker.** Never upgrade one yourself, and
  never remove `agent-drafted-unverified`.
- **Never invent** a shelfmark, publisher, volume, place or date. Omit the
  field instead — a missing field is visibly missing; a fabricated one is not.
- **Never overwrite a `human-supplied` record** without saying so.

## Linking the two records (backlinks)

A reference is half the job. The Zotero item should say where the *reading* lives,
and the sidecar should say which Zotero item it belongs to. One field in each
direction; nothing invented, nothing duplicated.

### pha → Zotero: `record_id` is the Zotero item key

| field | holds |
| --- | --- |
| `record_id: 6URU6HYK` | the Zotero **item key** (8 chars) — how pha finds the item |
| `record_origin` | where the *reference* came from (see Provenance above) |
| `url`, `identifiers` | the canonical online source and the ISSN/ISBN/IA id |

`record_id` names the record **in the system that owns it**: the Zotero **item
key** as soon as the item exists, and — only until then — the source identifier
of an import that has no Zotero item. Read a sibling before writing: a volume
imported from the Internet Archive keeps its IA id only because no Zotero item
was ever made for it, and an id that looks numeric is usually an RDF `itemID`,
which is legitimate for a Route B import but is not the key. Never a publisher or
an ISBN — those have `url` and `identifiers`. The usual order of work puts the
PDF first and the Zotero item later, so **set the key when the item is created**;
a **pha doc id** in this field is not an identifier of the source at all (an
earlier round did exactly that — eleven sidecars on one archive — and the only
fix is to add the key once the item exists).

### Zotero → pha: three lines in the item's `extra`

`extra` is where Zotero already keeps machine-readable lines (`Citation Key:` for
Better BibTeX); it syncs, survives export, and does not displace `url`:

    pha-doc: 150
    pha-slug: reference-works-dehergne-1953-la-mission-de-pekin-vers-1700
    pha-path: collections/reference-works/Dehergne - 1953 - La mission de Pékin vers 1700.pdf

Three, because they fail differently: the **doc id** is what a person types
(`pha page 150 1 --edited`), the **slug** is what the viewer URL is built from,
the **path** is the anchor that survives a database rebuild (ids are assigned by
the DB; the slug derives from the file path, so renaming the file breaks the slug
but not the path). **Append** them — keep whatever human notes the field already
carries (`extra` may hold a note someone typed, or a title-variant note you wrote
earlier); never replace the field wholesale.

### The clickable link is a child attachment, not `url`

Create a "Link to URI" (`linkMode: linked_url`, `contentType: text/html`):

    POST /api/users/0/items
    [{ "itemType": "attachment", "parentItem": "<itemKey>", "linkMode": "linked_url",
       "title": "pha archive — doc 150 (article p. 314)",
       "url": "http://127.0.0.1:8765/doc/<slug>/p001",
       "accessDate": "<ISO-8601 Z>", "contentType": "text/html", "charset": "" }]

`url` stays the item's canonical online location. A `127.0.0.1:8765` address is
not a location: it answers only while `pha serve` runs, and means nothing on
another machine or after a restart — in a link attachment, though, "a link I
consult" is exactly the meaning.

### Two traps

- The viewer URL takes the **document** page number, not the printed one:
  `/p001` is the article's first page even where it is printed *314*; `/p314` is
  a 404. Generate the link with `pha cite <doc> <page>`, which prints the right one
  (the archive's own rule: never store a `library/…` path — it carries the
  processing date and goes stale on the next re-read).
- Both directions are **writes**: the sidecar is a file edit (free), while
  `extra` and the attachment are local-API writes that need the `Zotero-Server-ID`
  header (the API hands the value back when it refuses one — a mismatch is a
  `412`) and a confirmation from the user. Ask for **Always Allow**: with plain
  "Allow" you get one dialog per write.

## Fix the source in Zotero, not the sidecar

The sidecar mirrors Zotero; Zotero is the source of truth. When the record is
*wrong* — a "creator" that is really the holding library, a journal article
that is a thesis, a year that contradicts the title page — **fix it in Zotero**
and re-import. Patching only the sidecar creates a second, diverging record
that the next import silently overwrites.

Tell the user plainly what you found and what it should be, and let them
decide; their Zotero library is theirs. Report data-quality findings even when
you do not act on them.

To correct a record, either use the zotero.org Web API with an API key
(`https://api.zotero.org/users/<id>/items/<key>`, sending
`If-Unmodified-Since-Version` so a concurrent edit cannot be clobbered), or
upgrade to Zotero 10+ and authorize a local key via the approval dialog. The
local API is read-only on Zotero 9: `PATCH /api/users/0/items/<key>` returns
`501 Method not implemented`, and `/api/local/authorize` is `404` (Zotero 10+
only; check the `X-Zotero-Version` response header). A local correction in a
sidecar is lost if the sidecars are re-fetched, so the durable fix belongs in
Zotero.

## Verify

    pha bib <doc>                 # one document's reference, and whether it is verified
    pha bib                       # coverage: which documents have no reference
    pha bib --check               # sidecars that are broken, empty or duplicated
    pha cite <doc> <page>         # the rendered citation, as a reader will see it

**Editing a sidecar never re-transcribes a document.** It is metadata: it does
not touch the hash, page text, status or library version, so no `pha scan` is
needed to pick it up — `pha cite` and `pha bib` read the file live. The DB
snapshot that `pha serve` and the MCP tools read is refreshed by `pha scan`,
`pha reindex`, or any `pha bib` run.

## Quick reference

| Need | Command |
| --- | --- |
| Read a record from Zotero (MODS) | `curl "http://localhost:23119/api/users/0/items/<KEY>?format=mods"` |
| Find a key by title | `curl --get --data-urlencode "q=<title>" --data "qmode=titleCreatorYear" .../items` |
| Get the item's PDF path | `curl -s -D - -o /dev/null ".../items/<ATTACHMENTKEY>/file"` → `Location: file:///…` |
| Link Zotero → pha | append `pha-doc:` / `pha-slug:` / `pha-path:` lines to the item's `extra` |
| Link pha → Zotero | set the sidecar's `record_id` to the Zotero **item key** |
| Clickable link to the reading | child attachment, `linkMode: linked_url`, `…/doc/<slug>/p001` |
| Authorize a local-API write | `POST /api/local/authorize` with `Zotero-Server-ID` → user picks **Always Allow** |
| Register a new PDF | `pha scan --path collections/COLX` |
| MODS → editable JSON | `pha bib <doc> --to-json --write` |
| Draft a reference from a scan | `pha bib <doc> --to-bibtex --origin agent-drafted-unverified --write` |
| Show one reference | `pha bib <doc>` |
| List documents with no reference | `pha bib` |
| Find broken/duplicate sidecars | `pha bib --check` |
| Render the citation | `pha cite <doc> <page>` |
| Move a held document out of the inbox | `pha inbox --move` |

## When not to use this skill

- The user just wants a quick reference drafted from the **scan itself**, with
  no Zotero involved — that is a plain `.bib` with
  `--origin agent-drafted-unverified`, and the same "never invent" rules apply.
- Re-running transcription/editing on an already-ingested document — that is
  `pha-document-operations`.
- Finding or quoting text — that is `pha-search-context`.

## Checklist

- [ ] Asked which Zotero item, and confirmed the record is the *right* one
      (compare the returned title/creator, not the id).
- [ ] Route chosen: the live API (record **and** file, preferred) or the RDF
      export package as the fallback (Zotero closed, another machine, no file).
- [ ] `<note>` elements stripped from any MODS before it is saved.
- [ ] PDF placed in the right collection, with a stable filename; the sidecar
      shares the stem. A file taken from Zotero was **copied**, not moved.
- [ ] Reference written as `.dc.json` (converted with `pha bib --to-json
      --write`, or emitted with `to_dc_json_text`) — not hand-written MODS.
- [ ] `record_origin` set honestly, and **no** `human-*` marker invented.
- [ ] Nothing invented: every shelfmark, publisher and date came from the
      record or the user.
- [ ] Wrong source data reported to the user (to fix in Zotero), not silently
      patched in the sidecar.
- [ ] Only **one** sidecar per document; verified with `pha bib <doc>` and
      `pha cite <doc> <page>`.
- [ ] Backlinks set both ways: `record_id` = the Zotero **item key** once the item
      exists (an Internet Archive id is only for an import with no Zotero item —
      never a pha doc id), and the item's `extra` carries `pha-doc` / `pha-slug` /
      `pha-path` — appended, not overwriting what was there.
- [ ] Clickable link added as a `linked_url` child attachment built from
      `pha cite` (document page number — `/p001`, not the printed page), and
      `url` left as the canonical online source.
'''

_SKILL_PALEOGRAPHERS_COMPARE = '''---
name: palaeographers-compare
description: Compare multiple palaeographers' (or transcription models') readings of the same historical document page-by-page and produce a uniform comparative edition — an overview of differences plus one markdown file per page with entry-by-entry stacked readings (1. reading A / 2. reading B / … / N. reading N; any number of readings, 2 or more). Use when the user asks to compare or collate transcriptions, compare palaeographers or transcription models, find differences between readings of the same document, or generate a comparative overview of catalogue/archive transcriptions.
---

# Palaeographers Compare

Produces a **uniform comparative edition** from two or more independent
readings of
the same document (e.g. three palaeographers, or several vision-model
transcriptions of the same pages) and keeps the corpus behind it in the shape
`pha bench` expects:

    <corpus>/
      bench.yaml                 # reader order, source document, rules
      <reader>/<page>.md         # one reading per reader per page
      comparison/<page>.md       # aligned stacked readings (this skill's output)
      reference/<page>.md        # machine merge, variants joined with '/'
      human/<page>.md            # the human-corrected gold
      images/                    # optional; otherwise resolved from the source

The output of the comparison step is still a `comparison/` folder: one markdown
file per page in a **fixed uniform skeleton**, every entry with its readings
stacked as `1.` … `N.` (or `= all readings:` when identical), plus a "Key
differences" bullet list, and an `overview.md` that maps the readers, describes
the conventions and highlights the significant disagreements.

The reference implementation remains the 1577 Portuguese Jesuit catalogue
benchmark under `benchmarks/collections/jesuit-catalogues/…/1577/palaeographers/`
(readings + `comparison/` + `reference/` + `human/`).

## Inputs

- **One subdirectory per palaeographer** in the corpus folder, each holding one
  markdown file per page of the same document, with **matching basenames across
  readers** (`507v.md`, `508.md`, …). The transcription may sit inside a fenced
  block under `## Transcription` or be the body before `## Notes`; an unclosed
  fence left by an older run ends at the next heading. Only the transcription is
  compared — `Notes` / `Named entities` / `Content summary` are context.
- **`bench.yaml`** declares the reader order — that order is the `1..N`
  numbering used in every comparison and reference file — plus the source
  document, the transcription rules id and, optionally, the rights line.
  `pha bench init` writes it (taking the order from the comparison's own title
  when one exists); the order is data, not a guess made at generation time.
- **Page images are resolved, not copied:** corpus `images/<page>.<ext>` → the
  declared source directory → a PDF page rendered on demand.
  `pha bench export` materialises the images into the published site, and
  `pha bench verify` warns when no image can be found;
  `pha bench verify --require-images` makes a missing image a hard failure. A
  working corpus therefore does not need an `images/` folder.

## Workflow

`pha bench` does the mechanical steps; the comparative edition itself is still
the agent's work whenever the draft is wrong.

1. **Declare the corpus.** `pha bench init <corpus>` writes `bench.yaml` from the
   reader folders. Set `document.path` (and `document.pages` when the page ids
   are not the source image stems) and the `palaeographer` rules id, then check
   the result with `pha bench status <corpus>`.

2. **Produce readings** if they do not exist yet:

       pha bench run <corpus> --pages 4,5 --dry-run     # the plan, no model call
       pha bench run <corpus> --pages 4,5

   Each run is a `pha test` scratch run: the archive is never touched and the
   editor stays off. The model must be named per reader in `bench.yaml`; a
   reader with no model is refused rather than run with the archive default.

3. **Build the comparison draft.** `pha bench compare <corpus>` writes
   `comparison/` — profile `tabular` for numbered catalogue rows, `lines` for
   free text, `auto` by default. `auto` picks `tabular` only when every reading
   on the page looks tabular; mixed formats fall back to positional `lines`, and
   a reader with no reading is aligned line by line as `[missing]`, not treated
   as a divergent page. It is a mechanical draft: entries are aligned by row
   number or by line position. **It overwrites `comparison/`**, so if the folder
   holds a hand-edited edition, commit it (or copy it aside) before rerunning.

4. **Edit the comparison where the draft is wrong.** This is the skill's real
   work: split or merge entries the mechanical pass got wrong, align a missed
   line, rewrite Context, and write Key differences. Every file must follow the
   uniform skeleton below. Pages fan out naturally to subagents, but the
   skeleton is not negotiable.

5. **Verify.** `pha bench verify <corpus>` checks the skeleton, contiguous
   entries, each entry's reading count (default: the corpus's readers), the
   images, and the gold's structure and freshness. The bundled
   `scripts/verify_comparison.py` remains for a machine without `pha`.

6. **Reference merge.** `pha bench reference <corpus>` writes `reference/` —
   one line per entry, variants joined with `/`. It is generated; never
   hand-edit it, regenerate it.

   **Adding a reader later:** `pha bench add-reader <corpus> --dir D --model M`
   appends it and inserts its column into the existing comparisons without
   regenerating them. Row-numbered pages are automatic; hand-aligned pages are
   skipped unless `--force-lines` (a line mapping there is a guess). The gold
   stays valid — its hash covers the readers recorded in its front matter — so
   the new reader is scored against it; re-read a recorded reader and the page
   becomes stale.

7. **Human review.** The reviewer works in `pha bench serve` (the page image
   beside the stacked readings; a draggable divider sets the split). **Save
   draft** keeps a part-finished page for the next session (`status: draft`,
   excluded from scoring); **Save gold** completes it. Empty gold entries are
   valid: a reader may add extra lines the page does not carry, and the correct
   gold for those extra lines is blank. A refused save keeps the submitted text
   in the form beside the error. Agents do not edit `human/` — see below.

8. **Score and export.** `pha bench score <corpus>` writes
   `scores/results.json` (pending and stale gold pages excluded, with the
   reasons and the caveats); `pha bench export <corpus> --out DIR` writes a
   self-contained static site. Corpus CER is pooled over gold characters (sum
   of character errors / sum of gold characters), not the mean of page rates;
   nearly blank pages (under 50 gold characters) are listed apart and excluded
   from the main aggregates. `WER` is word-level Levenshtein over `norm_modern`
   words (substitutions + deletions + insertions / gold word count), pooled
   the same way.

## Benchmark state

- Gold is per page: a corpus is finished when every page is `human-corrected`
  (`pha bench status`). `scores/results.json` and `results.csv` are generated by
  `pha bench score` — never hand-edit them; `pha bench export` writes the site.
- `.review/<page>.json` is the reviewer's tick state: session state, not gold.
  A changed `readings_hash` invalidates it.
- `comparison/` is yours to edit; `reference/` is generated; `human/` is the
  human's and is never edited by an agent.

## Alignment rules


- One **entry** = one line of the catalogue (a person's name with or without role, a heading such as `Casos.` / `1ª classe de humanidad.`, a count marker, the `+IESVS` header).
- Entries appear in the same order in all readings; if a palaeographer misses, adds, or splits a line, align by position and meaning and **flag it** in Key differences.
- When readings diverge **fundamentally** (no shared lines — e.g. one palaeographer reads a blank leaf, another a rotated index, a third a show-through roster), present each reading **in full as one entry** (`[1]` … `[N]`) inside the fenced block and explain the disagreement in Context and Key differences.
- Preserve each reading's own structure verbatim (columns, numbering, class numbers) — never harmonise the palaeographers' structural choices; flag the disagreement.

## Fidelity rules (verbatim transcription)

- Preserve the original text **exactly**: diacritics (`ç ã ñ`), `[square bracket]` expansions, `[?]` and `[illegible]` markers, honorific variants (`P.`, `P[adr]e`, `P.e`, `Pº`), punctuation, slashes, trailing dashes, abbreviation forms (`Hernade3`, `coadintor`, `co[n]fessa`). Never modernise or normalise.
- `= all readings:` (older files may say `= all three:`) is used **only** when the readings are identical in every substantive character. Trailing periods, long filler-dash runs (`————`), and the name↔role connector (`—` vs `,`+dashes vs `/`) are treated as padding and ignored for the equality test.

## Output format — per-page file (uniform skeleton)

Every page file must have **exactly** this layout (title line, one Context paragraph, one section with a *single* fenced code block, one Key-differences section):

```markdown
# <page> — Comparative readings (1. <P1> · … · N. <PN>)

Context: <one or two sentences: what the page contains, column layout, rotation/damage notes, reading order>

## Entry-by-entry comparison

```
[1] 1. <reading 1>
    2. <reading 2>
    3. <reading 3>
    …

[2] = all readings: <shared reading>

[3] 1. <only the differing lines are shown; identical lines are dropped>
    ...
```

## Key differences on this page

- <bullet list of the most significant disagreements: name variants, one reading legible where another has [?], different role/office readings, extra/missing entries, structural differences — quoting the readings concisely>
```

Skeleton rules (non-negotiable):

- Title: `# <page> — Comparative readings (1. <P1> · … · N. <PN>)` — one numbered reading line per reading, `1.` … `N.` in order.
- Exactly two `##` sections, named `## Entry-by-entry comparison` and `## Key differences on this page`.
- **One single fenced code block** holding *all* `[n]` entries — never one fenced block per entry, never narrative prose sections.
- One blank line before the opening fence; entries separated by one blank line; stacked readings indented under their number.
- No stray label lines inside the block (e.g. a subagent's `Nuovices heading.`), no redundant "Numbering:" line (the mapping is in the title).

## Output format — overview.md

1. **Corpus** — what the document is (date, communities/colleges listed), table of pages with one-line content summaries.
2. **The palaeographers** — the fixed 1.…N. mapping, with the user's example reading quoted if one was given.
3. **Overall picture** — how much the readings agree; systematic orthographic/editorial conventions per palaeographer; the three kinds of difference (spelling conventions, damaged-character readings, structural interpretation).
4. **Page-by-page highlights** — for each page, the most significant disagreements with the competing readings quoted (e.g. a name read three ways, a role disagreement, a class-numbering difference).
5. **Consensus notes** — where a majority of readings agree, that reading is more probable; flag internally suspicious readings (e.g. dittography); keep historical identifications hedged ("historically plausible", verify against the edition) unless confirmed.
6. **Files** — index of the per-page files and sources.

## Scripts

`pha bench verify` and `pha bench reference` supersede these scripts in an
archive with the current pha; they are kept for a machine that has only the
skill folder, and their checks are what `pha bench verify` runs.

After generating the files by hand, normalise and verify the whole folder:

```bash
# Merge per-entry fenced blocks into one block; restore blank lines; collapse double blanks
python3 scripts/normalize_comparison.py comparison/

# Structural check: 2 fences per file, correct sections, contiguous entries
python3 scripts/verify_comparison.py comparison/

# ...and check every entry carries exactly N readings:
python3 scripts/verify_comparison.py comparison/ --readings 3
```

- `normalize_comparison.py` — for every page file (not `overview.md`): locates the section between `## Entry-by-entry comparison` and `## Key differences on this page`, removes per-entry fence lines, collapses blank runs, and wraps the entries in a single pair of fences. Optionally `--drop-label "Nuovices heading."` style stray lines via repeated `--drop-label` arguments.
- `verify_comparison.py` — prints OK/FAIL per file for: exactly 2 fences, exactly the two `##` sections, contiguous numbered entries inside one block, blank line before the opening fence, and matching entry counts. With `--readings N` it also fails any entry whose reading count is not N (0 is accepted for `= all …` entries; pages kept unconsolidated — a single reading per entry — are exempt), catching silent mis-merges. Exits non-zero if any check fails.
- `make_reference.py` — builds a **`reference/` folder for producing a reference translation**: every entry becomes ONE line with common words written once and variants joined with `/` in reading order (any number of readings). See "Reference variant" below.

## Reference variant (for producing a reference translation)

`pha bench reference <corpus>` is the supported path (same alignment, front
matter and output skeleton); the bundled script below does the same merge when
`pha` is not installed.

From the comparison folder, generate a sibling `reference/` folder aimed at translation work:

```bash
python3 scripts/make_reference.py comparison/            # writes reference/ next to comparison/
python3 scripts/make_reference.py comparison/ reference/ # explicit output folder

# guard against a wrong reading count (refuses to write if a page has more):
python3 scripts/make_reference.py comparison/ --readings 3

# pages that cannot be consolidated are auto-detected; force one explicitly:
python3 scripts/make_reference.py comparison/ --divergent 511
```

Each entry becomes one line, e.g. (entry [7] of `507v.md`):

```
[7] P./P[adr]e Iuan/Juan Correa/correa —————————/— Ministro.
```

Rules implemented by the script:

- Token-level sequence alignment (edit-distance DP) merges the N readings per entry, handling insertions/deletions.
- Common words are written once; variants are joined with `/` in reading order (1/2/…/N).
- Padding: trailing periods/commas, line-end hyphenation (`-`/`=` at line end), and standalone `/`/`-` name↔role connectors are dropped; em-dash layout leaders (`————`) are kept and shown as variants (`————————/—`).
- The first variant keeps its own punctuation (`P.`), later variants are punctuation-normalised (`P[adr]e`).
- Entries identical in all readings are given as-is. Pages whose readings diverge fundamentally (every entry carrying a single full reading — e.g. a leaf read as blank vs index vs show-through) are auto-detected and kept unconsolidated; `--divergent PAGE` forces the same for a named page. Reading markers are recognised only in sequence (`1.`, `2.`, …), so an embedded number in a wrapped line ("3. Nouicos.") is not mistaken for a reading.
- The output files keep the same uniform skeleton (title with palaeographer mapping, Context, one fenced block, Notes).

## Human-reviewed gold (`human/`)

The gold is the reviewer's resolution of the variants: same page files, a
`## Corrected text` section, and YAML front matter that records who validated
it and against which readings:

    ---
    page: 507v
    status: human-corrected        # human-corrected | machine-merged | pending | draft
    reviewed_by: Joaquim Carvalho
    reviewed_at: 2026-08-30
    readings: [DeepSeek-V4-FVE, M3, Qwen3.8-Max]
    readings_hash: sha256:…
    ---

- Only `status: human-corrected` counts as gold. `pending` marks a copy kept
  for reference (August 2026: seven of the eight 1577 files are such copies of
  an older reference, not reviewed readings); `machine-merged` is a generated
  merge; `draft` is a part-reviewed page saved from the workbench — excluded
  from scoring, and the page the reviewer resumes from.
- `readings_hash` makes the gold **stale** when a reading beneath it changes
  (a re-read, a new model, a prompt edit). `pha bench status` and
  `pha bench verify` report it, and `pha bench score` excludes a stale page.
- The reviewer works in `pha bench serve`, which writes the file for them. An
  agent never edits `human/` — not to correct, not to reformat, not to
  regenerate. It may read the gold freely, compare readings against it, and
  use the disagreements to improve prompts (the gold paired with the slashed
  variants is the best few-shot evidence there is).

## Quality checklist


- [ ] Every page file shares the exact uniform skeleton (title / Context / one fenced block / Key differences).
- [ ] All readings verbatim: diacritics, `[?]`/`[illegible]`, bracket expansions, honorific variants preserved.
- [ ] `= all readings` (older files: `= all three`) used only for substantive identity; differing readings all shown.
- [ ] Structural disagreements (class numbering, columns, fundamental page disagreements) flagged, not harmonised.
- [ ] `overview.md` present with palaeographer mapping, conventions, page-by-page highlights, consensus notes.
- [ ] `pha bench verify <corpus>` passes (or `scripts/verify_comparison.py`
      when `pha` is not installed).
- [ ] No `human-corrected` page is reported stale, and no agent has edited
      `human/`.
- [ ] No `draft` page is treated as gold: drafts are excluded from scoring and
      resumed from, never published as the reading.

## Examples

- `examples/entry-format.md` — minimal sample of the uniform skeleton.
- Live reference output: `comparison/`, `reference/` and `human/` in the 1577
  Jesuit catalogue benchmark (8 pages, 3 palaeographers); `pha bench status
  <corpus>` reports its coverage and `pha bench verify` its shape.
'''

_SKILL_PALEOGRAPHERS_COMPARE_README = r'''# palaeographers-compare

Compare two or more independent readings of the same historical document —
different palaeographers, or different transcription models — and produce a
uniform comparative edition: one markdown file per page with the readings
stacked entry by entry, plus an overview of the disagreements.

This folder is the **agent skill** for that work. In an archive managed by
`personal-historical-archive` (`pha`), the corpus around it is declared by
`bench.yaml` and driven by the `pha bench` commands; the skill adds the part no
command can do — judging where the mechanical alignment is wrong.

## Install

- **In a pha archive:** the skill is shipped there. `pha skills status` shows
  whether it is current; `pha skills update` refreshes it (a file you edited is
  reported and left alone until `--replace`).
- **Standalone:** copy this folder to `~/.agents/skills/`, or publish it and
  `npx skills add github.com/USER/palaeographers-compare`.

## Corpus layout

    <corpus>/
      bench.yaml                 # reader order, source document, rules, rights
      <reader>/<page>.md         # one reading per reader per page
      comparison/<page>.md       # this skill's output
      reference/<page>.md        # machine merge ("a/b" variants)
      human/<page>.md            # human-corrected gold (front matter + status)
      images/                    # optional; resolved from the source otherwise

`bench.yaml` fixes the reader order — it is the `1..N` numbering in every
comparison and reference file. `human/` is written only by the reviewer, via
`pha bench serve`: **Save draft** keeps a part-reviewed page (status `draft`,
excluded from scoring), **Save gold** completes it.

## Commands

| command | does |
|---|---|
| `pha bench init <corpus>` | writes `bench.yaml`, inferring readers and models |
| `pha bench run <corpus> --pages …` | produces readings with `pha test` (no archive writes) |
| `pha bench compare <corpus>` | mechanical comparison draft (`comparison/`) |
| `pha bench verify <corpus>` | skeleton, entry counts, images, gold freshness |
| `pha bench reference <corpus>` | the slashed merge (`reference/`) |
| `pha bench serve` | the local workbench: image + readings + gold editor |
| `pha bench score <corpus>` | scores readings against the gold (`scores/results.json`) |
| `pha bench export <corpus> --out DIR` | a self-contained static site |
| `pha bench status <corpus>` | coverage: readings, comparison, gold, stale |

The full workflow, the uniform page skeleton, the alignment and fidelity rules
and the `human/` rules are in [`SKILL.md`](SKILL.md).

## Scripts

`scripts/normalize_comparison.py`, `scripts/verify_comparison.py` and
`scripts/make_reference.py` still work on a machine without `pha`; in an archive
with the current tool, `pha bench verify` and `pha bench reference` supersede
them.

## License

MIT — see [`LICENSE`](LICENSE).
'''

_SKILL_PALEOGRAPHERS_COMPARE_LICENSE = r'''MIT License

Copyright (c) 2026 Joaquim R. Carvalho

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
'''

_SKILL_PALEOGRAPHERS_COMPARE_ENTRY_FORMAT = r'''# 12r — Comparative readings (1. Alpha · 2. Beta · 3. Gamma)

Context: Folio 12 recto — start of the community roster; two columns; mild show-through from the verso.

## Entry-by-entry comparison

```
[1] 1. P. Juan Perez — confessa.
    2. P[adr]e Juan Perez — co[n]fessa
    3. P. Juan Perez — confiessa.

[2] = all three: Casos.

[3] 1. P. Pero [illegible] — leyente.
    2. P. Pero de Mora — leyente
    3. P. Pero de Mora — leyente
```

## Key differences on this page

- Entry [1]: verb forms differ (confessa / co[n]fessa / confiessa) — spelling only.
- Entry [3]: the Casos reader's surname is illegible in reading 1 but read as "de Mora" by readings 2 and 3.
'''

_SKILL_PALEOGRAPHERS_COMPARE_MAKE_REFERENCE = r'''#!/usr/bin/env python3
"""Build a reference/ folder (consolidated variant lines) from a comparison/ folder.

Works with ANY number of readings per entry (2, 3, 4, …).

For every page file in comparison/, produce reference/<page>.md where each entry
is ONE line: common words written once, differing words joined with '/' in
reading order. Token-level sequence alignment handles insertions/deletions;
trailing periods/commas and line-end hyphenation are treated as padding; em-dash
layout leaders are kept as variants, bare '/' and '-' name<->role connectors are
dropped.

Usage:
  python3 scripts/make_reference.py comparison/ [reference/] [--readings N] [--divergent PAGE ...]

  --readings N     expected number of readings per entry; the script refuses to
                   write anything if a page turns out to have MORE readings than
                   declared (silent mis-merges are the failure mode to avoid)
  --divergent PAGE page stem(s) to keep unconsolidated (repeatable). Pages whose
                   entries each carry only a single reading are detected as
                   divergent automatically.
"""
import argparse
import pathlib
import re
import sys

M1 = "## Entry-by-entry comparison"
M2 = "## Key differences on this page"

ANNOT = re.compile(r"\s*\([^)]*(?:reading|renders|is written|not transcribed|omitted)[^)]*\)")
# matches "= all three:", "= all readings:", "= all:" …
ALL_RE = re.compile(r"^=\s*all\b[^:]*:\s*(.*)$", re.I)
READ_RE = re.compile(r"^(\d+)\.\s+(.*)$")

# standalone tokens that act as name<->role connectors (padding for equality)
CONN = {"--", "-", "/"}


def canon_conn(tok):
    return "--" if tok in CONN else tok


def dehyphenate(lines):
    """Join transcription lines, resolving line-end hyphenation (- or =)."""
    out = ""
    for ln in lines:
        s = ANNOT.sub("", ln.strip())
        if not s:
            continue
        if out and out[-1] in "-=" and s[0] not in "-=":
            out = out[:-1] + s
        elif out:
            out = out + " " + s
        else:
            out = s
    return out


def parse_entries(path):
    """Parse a comparison page file.

    Returns (entries, max_reading):
      entries      -> list of (num, kind, payload)
                      kind 'all'  -> payload is the shared text (str)
                      kind 'diff' -> payload is a LIST of the readings present
      max_reading  -> highest reading index seen on the page (0 if none)

    Reading markers are recognised only in sequence (1., 2., 3., …), so a
    continuation line that happens to start with a number ("3. Nouicos.") is
    not mistaken for a new reading.
    """
    text = path.read_text()
    i = text.index(M1)
    j = text.index(M2)
    block = text[i + len(M1):j].splitlines()
    raw = []
    cur = None
    for ln in block:
        s = ln.strip()
        if s == "" or s == "```":
            continue
        m = re.match(r"^\[(\d+)\]", s)
        if m:
            if cur:
                raw.append(cur)
            cur = {"num": int(m.group(1)), "rest": s[m.end():], "lines": []}
        elif cur is not None:
            cur["lines"].append(ln)
    if cur:
        raw.append(cur)

    entries = []
    max_reading = 0
    for e in raw:
        rest = e["rest"].strip()
        m = ALL_RE.match(rest)
        if m:
            txt = dehyphenate([m.group(1)] + e["lines"])
            entries.append((e["num"], "all", txt))
            continue
        reads = {}
        cur_n = None
        expected = 1
        for ln in [rest] + e["lines"]:
            s = ln.strip()
            m = READ_RE.match(s)
            if m and int(m.group(1)) == expected:
                cur_n = int(m.group(1))
                reads[cur_n] = [m.group(2)]
                expected += 1
            elif cur_n is not None:
                reads[cur_n].append(s)
        if not reads:                       # no reading markers at all
            reads[1] = [rest] + [l.strip() for l in e["lines"]]
        idxs = sorted(reads)
        max_reading = max(max_reading, idxs[-1])
        entries.append((e["num"], "diff", [dehyphenate(reads[k]) for k in idxs]))
    return entries, max_reading


def tok_eq(a, b):
    return a.rstrip(".,") == b.rstrip(".,") or (
        a in CONN and b in CONN)


def align(a, b):
    """Token-level sequence alignment; returns list of (a_tok|None, b_tok|None)."""
    n, m = len(a), len(b)
    dp = [[0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        dp[i][0] = i
    for j in range(m + 1):
        dp[0][j] = j
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            c = 0 if tok_eq(a[i - 1], b[j - 1]) else 1
            dp[i][j] = min(dp[i - 1][j - 1] + c, dp[i - 1][j] + 1, dp[i][j - 1] + 1)
    i, j = n, m
    pairs = []
    while i > 0 or j > 0:
        if i > 0 and j > 0 and dp[i][j] == dp[i - 1][j - 1] + (0 if tok_eq(a[i - 1], b[j - 1]) else 1):
            pairs.append((a[i - 1], b[j - 1]))
            i -= 1
            j -= 1
        elif i > 0 and dp[i][j] == dp[i - 1][j] + 1:
            pairs.append((a[i - 1], None))
            i -= 1
        else:
            pairs.append((None, b[j - 1]))
            j -= 1
    pairs.reverse()
    return pairs


def merge(readings):
    """readings: list of N token lists -> consolidated string with '/' variants."""
    lists = []
    for toks in readings:
        # bare '/' and '-' are name<->role connectors (padding): drop them before
        # alignment; em-dash runs ('—', '————') are layout leaders and are kept.
        lists.append([t for t in toks if t not in ("/", "-")])
    lists = [l for l in lists if l]
    if not lists:
        return ""
    if len(lists) == 1:
        return " ".join(lists[0])

    base = lists[0]
    cols = [{0: t0, 1: t1} for t0, t1 in align(base, lists[1])]

    for idx in range(2, len(lists)):
        col = 0
        for t0, ti in align(base, lists[idx]):
            if t0 is not None:
                while col < len(cols) and (cols[col].get(0) is None or cols[col][0] != t0):
                    col += 1
                if col < len(cols):
                    cols[col][idx] = ti
                    col += 1
            else:
                nxt = col
                while nxt < len(cols) and cols[nxt].get(0) is None:
                    nxt += 1
                # merge into the preceding insertion column (same position, no token for this reading yet)
                if nxt > 0 and cols[nxt - 1].get(0) is None and cols[nxt - 1].get(idx) is None:
                    cols[nxt - 1][idx] = ti
                else:
                    cols.insert(nxt, {0: None, idx: ti})

    def norm(tok):
        return tok.rstrip(".,;:")

    parts = []
    for k in cols:
        vals = [k.get(i) for i in range(len(lists))]
        vals = [v for v in vals if v is not None]
        if not vals:
            continue
        vals = [canon_conn(v) for v in vals]
        if all(norm(v) == norm(vals[0]) for v in vals):
            parts.append(vals[0])
            continue
        # first variant kept raw (keeps its punctuation, e.g. 'P.'), the
        # remaining variants are punctuation-normalised ('P[adr]e')
        uniq = [vals[0]]
        for v in vals[1:]:
            if norm(v) not in [norm(u) for u in uniq]:
                uniq.append(v)
        rendered = uniq[0]
        if len(uniq) > 1:
            rendered += "/" + "/".join(norm(u) for u in uniq[1:])
        parts.append(rendered)
    return " ".join(parts)


def reference_text(entries):
    """Render the consolidated lines for a page (str for the fenced block)."""
    lines = []
    for num, kind, payload in entries:
        if kind == "all":
            lines.append(f"[{num}] {payload}")
        else:
            lines.append(f"[{num}] {merge([t.split() for t in payload])}")
    return "\n".join(lines)


def page_meta(src_text):
    raw_title = re.match(r"^# (.+)$", src_text, re.M).group(1)
    title = "# " + raw_title.replace("Comparative readings", "Reference text with variants")
    order = re.search(r"\((.*)\)\s*$", raw_title)
    order = order.group(1) if order else "reading order"
    ctx = re.search(r"^Context: .*$", src_text, re.M)
    context = ctx.group(0) if ctx else "Context: (see comparison file)"
    return title, order, context


def write_page(src, dst, force_divergent=False):
    """Write one reference page. Returns (n_entries, n_readings_max, divergent)."""
    src_text = src.read_text()
    title, order, context = page_meta(src_text)
    entries, max_reading = parse_entries(src)
    diff_entries = [e for e in entries if e[1] == "diff"]

    # a page where every entry carries a single reading cannot be consolidated
    divergent = force_divergent or (
        bool(diff_entries) and all(len(e[2]) == 1 for e in diff_entries))

    if divergent:
        block = re.search(r"```\n(.*?)\n```", src_text, re.S).group(1)
        section = (
            "No consolidation possible — the readings for this page diverge fundamentally "
            "(see comparison/{0}). Each reading is given in full:\n\n"
            "```\n{1}\n```".format(src.name, block)
        )
        notes = [
            "- The readings for this page cannot be aligned; every reading is kept in full.",
            "- See comparison/{0} for the full discussion.".format(src.name),
        ]
        print(f"wrote {dst.name}: divergent readings kept in full")
    else:
        section = "```\n" + reference_text(entries) + "\n```"
        notes = [
            "- Convention: common words are written once; where the readings differ the variants are "
            "joined with '/' in reading order ({0}).".format(order),
            "- Trailing periods/commas and line-end hyphenation are treated as padding; the name<->role "
            "connector ('—', '/', '-') is rendered as '—'. Entries identical in all readings are given as-is.",
            "- Generated from comparison/{0} — see that file for the full stacked readings and the key "
            "differences.".format(src.name),
        ]
        print(f"wrote {dst.name}: {len(entries)} entries")

    content = (
        title + "\n\n" + context + "\n\n"
        "## Reference text (variants in slashes)\n\n"
        + section + "\n\n"
        "## Notes\n\n" + "\n".join(notes) + "\n"
    )
    dst.write_text(content)
    return len(entries), max_reading, divergent


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("comparison", help="comparison folder (input)")
    ap.add_argument("reference", nargs="?", default=None,
                    help="reference folder (output; default: sibling 'reference' of the comparison folder)")
    ap.add_argument("--readings", type=int, default=None, metavar="N",
                    help="expected number of readings per entry; causes an error if a page has more")
    ap.add_argument("--divergent", action="append", default=[], metavar="PAGE",
                    help="page stem(s) to keep unconsolidated (repeatable)")
    args = ap.parse_args()

    comp = pathlib.Path(args.comparison)
    if not comp.is_dir():
        print(f"error: {comp} is not a directory", file=sys.stderr)
        return 2
    if args.readings is not None and args.readings < 2:
        print("error: --readings must be at least 2", file=sys.stderr)
        return 2

    pages = [p for p in sorted(comp.glob("*.md")) if p.name != "overview.md"]
    if not pages:
        print(f"error: no page files found in {comp}", file=sys.stderr)
        return 2

    # validate BEFORE writing anything, so a wrong --readings never produces bad output
    if args.readings is not None:
        too_many, too_few = [], []
        for p in pages:
            entries, max_reading = parse_entries(p)
            if max_reading > args.readings:
                too_many.append((p.name, max_reading))
            diffs = [e for e in entries if e[1] == "diff"]
            divergent = bool(diffs) and all(len(e[2]) == 1 for e in diffs)
            if divergent:
                continue
            for num, kind, payload in entries:
                if kind == "diff" and len(payload) < args.readings:
                    too_few.append((p.name, num, len(payload)))
                    break
        if too_many:
            print(f"error: --readings {args.readings} was declared, but these pages have MORE readings:",
                  file=sys.stderr)
            for name, mx in too_many:
                print(f"  - {name}: reading {mx} found", file=sys.stderr)
            print("  (nothing was written — fix --readings or the comparison files)", file=sys.stderr)
            return 1
        if too_few:
            print(f"warning: --readings {args.readings} declared; pages with fewer readings detected:",
                  file=sys.stderr)
            for name, num, n in too_few[:10]:
                print(f"  - {name} entry [{num}]: {n} reading(s)", file=sys.stderr)

    ref = pathlib.Path(args.reference) if args.reference else comp.parent / "reference"
    ref.mkdir(parents=True, exist_ok=True)

    divergent = set(args.divergent)
    n_div = 0
    for p in pages:
        _, _, was_divergent = write_page(p, ref / p.name, force_divergent=p.stem in divergent)
        n_div += int(was_divergent)
    print(f"\nreference folder: {ref}  ({len(pages)} pages, {n_div} kept unconsolidated)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

_SKILL_PALEOGRAPHERS_COMPARE_NORMALIZE = r'''#!/usr/bin/env python3
"""Normalise the layout of palaeographers-compare output files.

For every page file (not overview.md) in a comparison folder, collapses
per-entry fenced code blocks into ONE fenced block (the uniform skeleton):
  - removes lines that are exactly ```
  - trims leading/trailing blank lines of the entry section
  - collapses runs of 2+ blank lines into one
  - wraps the whole entry section in a single pair of fences
  - restores a single blank line before the opening fence
Also collapses double blank lines in the header area and optionally drops
stray label lines (--drop-label "...").
"""
import argparse
import pathlib
import re
import sys


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("folder", nargs="?", default="comparison",
                    help="comparison output folder (default: comparison)")
    ap.add_argument("--drop-label", action="append", default=[],
                    metavar="TEXT",
                    help="drop lines that exactly equal TEXT (repeatable)")
    args = ap.parse_args()

    folder = pathlib.Path(args.folder)
    if not folder.is_dir():
        print(f"error: {folder} is not a directory", file=sys.stderr)
        return 2

    changed = 0
    for p in sorted(folder.glob("*.md")):
        if p.name == "overview.md":
            continue
        text = p.read_text()
        original = text

        for label in args.drop_label:
            text = re.sub(rf"^\s*{re.escape(label)}\s*$\n?", "", text, flags=re.M)

        m1 = "## Entry-by-entry comparison"
        m2 = "## Key differences on this page"
        if m1 not in text or m2 not in text:
            print(f"skip  {p.name}: section markers not found")
            continue
        i = text.index(m1)
        j = text.index(m2)
        head, middle, tail = text[:i], text[i + len(m1):j], text[j:]

        lines = [ln for ln in middle.splitlines() if ln.strip() != "```"]
        while lines and lines[0].strip() == "":
            lines.pop(0)
        while lines and lines[-1].strip() == "":
            lines.pop()
        out, prev_blank = [], False
        for ln in lines:
            blank = (ln.strip() == "")
            if blank and prev_blank:
                continue
            out.append(ln)
            prev_blank = blank
        body = "\n".join(out)

        head = re.sub(r"\n{3,}(## Entry-by-entry comparison)", r"\n\n\1", head)
        new_text = head + m1 + "\n\n```\n" + body + "\n```\n\n" + tail
        if new_text != original:
            p.write_text(new_text)
            changed += 1
            n_entries = sum(1 for ln in out if ln.startswith("["))
            print(f"fixed {p.name}: {n_entries} entries in one fenced block")
        else:
            print(f"ok    {p.name}")

    print(f"\n{changed} file(s) normalised")
    return 0


if __name__ == "__main__":
    sys.exit(main())
'''

_SKILL_PALEOGRAPHERS_COMPARE_VERIFY = r'''#!/usr/bin/env python3
"""Verify the uniform skeleton of palaeographers-compare output files.

Checks per page file (not overview.md):
  - exactly 2 fenced code blocks
  - exactly the two sections "## Entry-by-entry comparison" and
    "## Key differences on this page", in that order
  - a blank line before the opening fence
  - all [n] entry markers contiguous inside the single fenced block
  - entry numbers form a continuous sequence [1]..[N]
  - with --readings N: every entry carries exactly N readings (or is an
    "= all …" entry); catches silent mis-merges on corpora with a different
    number of palaeographers
  - the corpus images/ folder sits next to palaeographers/ and every
    compared page has its image there (warn by default;
    --require-images makes it a failure)
Exits non-zero if any check fails.
"""
import argparse
import pathlib
import re
import sys


def find_images_dir(folder):
    """Locate the images/ folder that should sit next to the corpus.

    The comparison folder is normally <corpus>/palaeographers/comparison, so
    images/ can be a sibling of the comparison folder, of palaeographers/, or
    of the corpus. Return the nearest existing one, or None.
    """
    for cand in (folder / "images", folder.parent / "images",
                 folder.parent.parent / "images"):
        if cand.is_dir():
            return cand
    return None


def reading_counts(middle):
    """Count the reading markers of every [n] entry in a fenced block.

    Reading markers are only recognised in sequence (1., 2., 3., …), matching
    make_reference.py, so embedded numbering ("3. Nouicos.") is not counted.
    "= all …" entries count as 0 readings.
    """
    counts = {}
    cur = None
    expected = 0
    for ln in middle.splitlines():
        s = ln.strip()
        if s == "" or s == "```":
            continue
        m = re.match(r"^\[(\d+)\]", s)
        if m:
            cur = int(m.group(1))
            counts[cur] = 0
            expected = 1
            s = s[m.end():].strip()
        if cur is None:
            continue
        mm = re.match(r"^(\d+)\.\s+", s)
        if mm and int(mm.group(1)) == expected:
            counts[cur] += 1
            expected += 1
    return counts


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("folder", nargs="?", default="comparison")
    ap.add_argument("--readings", type=int, default=None, metavar="N",
                    help="expected number of readings per entry")
    ap.add_argument("--require-images", action="store_true",
                    help="fail when the images/ folder or a page image is missing")
    args = ap.parse_args()

    folder = pathlib.Path(args.folder)
    if not folder.is_dir():
        print(f"error: {folder} is not a directory", file=sys.stderr)
        return 2

    failures = 0
    files = [p for p in sorted(folder.glob("*.md")) if p.name != "overview.md"]

    images_dir = find_images_dir(folder)
    image_exts = (".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp")
    if images_dir is None:
        msg = (f"no images/ folder for the corpus (looked in {folder}/images, "
               f"{folder.parent}/images, {folder.parent.parent}/images)")
        if args.require_images:
            print(f"FAIL {msg}", file=sys.stderr)
            return 1
        print(f"WARN {msg} - copy each page image next to palaeographers/")
    else:
        print(f"images: {images_dir}")
    for p in files:
        text = p.read_text()
        problems = []

        fences = [ln for ln in text.splitlines() if ln.strip() == "```"]
        if len(fences) != 2:
            problems.append(f"expected 2 fence lines, found {len(fences)}")

        sections = re.findall(r"^## (.+)$", text, flags=re.M)
        if sections != ["Entry-by-entry comparison", "Key differences on this page"]:
            problems.append(f"sections are {sections!r}")

        if "## Entry-by-entry comparison" in text and "## Key differences on this page" in text:
            i = text.index("## Entry-by-entry comparison")
            j = text.index("## Key differences on this page")
            middle = text[i + len("## Entry-by-entry comparison"):j]

            if not middle.startswith("\n\n```"):
                problems.append("no blank line before the opening fence")
            if not middle.rstrip().endswith("```"):
                problems.append("entry block not closed by a fence")

            body = [ln for ln in middle.splitlines()
                    if ln.strip() not in ("", "```")]
            nums = []
            for ln in body:
                m = re.match(r"^\[(\d+)\]", ln.strip())
                if m:
                    nums.append(int(m.group(1)))
            if not nums:
                problems.append("no [n] entry markers found")
            elif nums != list(range(1, len(nums) + 1)):
                problems.append(f"entry numbers not continuous: {nums[:8]}...")

            if args.readings is not None:
                counts = reading_counts(middle)
                nonzero = [c for c in counts.values() if c]
                divergent = bool(nonzero) and all(c == 1 for c in nonzero)
                if divergent:
                    pass  # page kept unconsolidated (one full reading per entry)
                else:
                    bad = {n: c for n, c in counts.items()
                           if c not in (0, args.readings)}
                    if bad:
                        preview = ", ".join(f"[{n}]={c}" for n, c in sorted(bad.items())[:6])
                        problems.append(
                            f"entries whose reading count != {args.readings}: {preview}")

        if images_dir is not None and not any(
                (images_dir / (p.stem + e)).exists() for e in image_exts):
            msg = f"no image for {p.name} in {images_dir}"
            if args.require_images:
                problems.append(msg)
            else:
                print(f"warn {p.name}: {msg}")

        if problems:
            failures += 1
            print(f"FAIL {p.name}:")
            for pr in problems:
                print(f"     - {pr}")
        else:
            print(f"ok   {p.name}")

    print(f"\n{len(files) - failures}/{len(files)} files OK")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
'''

_SKILL_OBSIDIAN_VAULT = r'''---
name: obsidian-vault
description: Search, create, and manage notes in the Obsidian vault with wikilinks and index notes. Use when user wants to find, create, or organize notes in Obsidian, or when syncing archive-derived notes between the pha archive and the main Obsidian vault.
---

# Obsidian Vault

## Addressing the vault

There is **no vault path to learn**. The vault is whatever Obsidian has open,
and notes are addressed by **name** or **vault-relative path**, never by an
absolute filesystem path. Use, in this order:

- the **Obsidian MCP tools**, when the runtime has them:
  `mcp__obsidian__search`, `get_file_contents`, `put_content`,
  `append_content`, `open_file`, `semantic_search`, `list_files_in_vault`;
- the **Obsidian CLI** (`obsidian <command>`, bundled with the app) from a
  shell: `obsidian search query="…"`, `obsidian read file="…"`,
  `obsidian create file="…" content="…"`, `obsidian append …`,
  `obsidian files`, `obsidian backlinks file="…"`;
- the **Local REST API** (`http://127.0.0.1:27123`, Bearer key) for bulk work
  neither can do — the provenance script below uses it.

**Never write into the vault through the filesystem.** Obsidian keeps its own
index and cache: a file written behind it appears in the tree but not in
search, links or the graph until a reload, and the path differs per machine. If
Obsidian is not running, say so and stop — a closed vault is not a reason to
edit its files directly.

Mostly flat at root level, with a main `01 Notes/` folder for topic notes.

## Naming conventions

- **Index notes**: aggregate related topics, e.g. `Ralph Wiggum Index.md`
- **Title case** for note names: `Cosme de Torres.md`
- No folders for organisation inside `01 Notes`; use links and index notes instead.

## Linking

- Use Obsidian `[[wikilinks]]`.
- Add related notes at the bottom under `## See also`.
- If the exact note title differs, use an alias link: `[[Nicolau Lanciloto|Nicolau Lancillotto]]`.

## Archive-derived notes and sync provenance

Some vault notes are summaries or mirrors of pha archive notes living in
`<archive>/notes/`, where `<archive>` is the pha archive root (`PHA_ARCHIVE_DIR`
when set):

When creating such a vault note, record provenance in YAML frontmatter:

```yaml
archive_source: notes/cosme-de-torres.md
archive_source_sha256: <sha256 of the archive note>
archive_source_mtime: 2026-10-04T19:02:04
vault_note_created: 2026-10-04
vault_note_updated: 2026-10-04
vault_synced_at: 2026-10-04T19:50:46+08:00
sync_policy: archive-note-is-source-of-truth
```

Never invent an archive hash: compute it from the archive note at the moment
the vault note is created or updated.

**If you write or change the archive note itself** (`<archive>/notes/<name>.md`
— new note, or an edit the vault note mirrors), index it so pha search can find
it, and do it in the same step:

```bash
pha notes index <name>          # the file stem, no .md
```

A note that is not indexed is memory the archive cannot use: a later question
sees the old text or nothing at all. `pha search` also syncs changed notes, but
the write itself is the moment the two can drift, and indexing a named note
takes a second.

### Checking for stale vault notes

Use the bundled script — it talks to Obsidian's Local REST API, so it takes the
archive root but **no vault path**:

```bash
python3 <archive>/skills/obsidian-vault/scripts/archive_note_sync.py check \
    --archive "<archive>"
```

It asks Obsidian for the notes carrying `archive_source`, recomputes the source
SHA-256/mtime, and prints `UP_TO_DATE`, `STALE`, or `MISSING_SOURCE`.

When a note is genuinely reviewed and brought up to date, stamp it with:

```bash
python3 <archive>/skills/obsidian-vault/scripts/archive_note_sync.py stamp \
    --archive "<archive>"
```

It needs `OBSIDIAN_API_KEY` (the same key the MCP server uses) and takes
`OBSIDIAN_BASE_URL` (default `http://127.0.0.1:27123`); `--archive` defaults to
`$PHA_ARCHIVE_DIR` or the current directory. It only edits the frontmatter keys
`archive_source_sha256`, `archive_source_mtime`, `vault_synced_at`, and
`vault_note_updated`; it never rewrites the note body. Reviewing the archive
change and updating the body is a human or agent decision.

### Which vault is this? The identity line and the sentinel

The Local REST API cannot say **which** vault it serves, and when two vaults are
open the wrong one answers exactly like an empty one: `checked=0` and a clean
exit. So every run starts with an identity line, and each vault carries a
`.pha-vault.md` sentinel at its root naming the vault and the archive it
belongs to (the archive is shown as its resolved absolute path):

    vault: jrc-notes — 65 entries — archive: <archive>

Read that line before the results, and act on the state:

- **`UNIDENTIFIED`** — the vault has no sentinel. Show the line to the user and
  ask whether that is the vault they mean; the top-level entries are how they
  recognise it. Only on a clear yes, write the sentinel and re-run:

      python3 <archive>/skills/obsidian-vault/scripts/archive_note_sync.py identify \
          --vault <name> --archive "<archive>"

  `<name>` is the folder basename — the same name the `obsidian` CLI takes as
  `vault=`. `stamp` **refuses** until the sentinel exists; `check` runs with a
  warning. Never write the sentinel unprompted; with no user to ask, stop.
- **`WRONG`** — the sentinel names another archive. Do **not** overwrite it:
  that is evidence of a wrong target, not a gap to fill. Report both archives
  and let the user decide which side is wrong.
- **unreachable** — Obsidian is not running, or the plugin is off. Say so and
  stop; a closed vault is not a reason to edit its files.

The sentinel is a dotfile: Obsidian hides it, and pha's notes indexer skips
names starting with `.` or `_`, so it never becomes a searchable note.

## Workflows

### Search for notes

```bash
obsidian search query="keyword"      # vault-relative paths of the matches
obsidian files                       # everything, when you need the shape
```

In a runtime with the MCP server, `mcp__obsidian__search` is the same search and
`mcp__obsidian__semantic_search` adds concept matching.

### Create a new note

1. Use **Title Case** for the filename.
2. Write content as a unit of learning.
3. Add `[[wikilinks]]` to related existing notes at the bottom.
4. If derived from an archive note, add the sync provenance frontmatter above.
5. Run the sync checker and, if desired, `stamp`.

### Find related notes

```bash
obsidian backlinks file="Note Title"   # who links to it
obsidian links file="Note Title"       # what it links to
```

### Find index notes

```bash
obsidian files | grep -i index
```
'''

_SKILL_OBSIDIAN_VAULT_ARCHIVE_NOTE_SYNC = r'''#!/usr/bin/env python3
"""Check or stamp the provenance frontmatter of archive-derived vault notes.

The vault is addressed through Obsidian's **Local REST API** — the same API the
Obsidian MCP server uses — so there is no vault path anywhere: the vault is
whatever Obsidian has open. Candidates come from `POST /search/simple/` (so
Obsidian's own index decides what exists), reads from `GET /vault/<path>` and
the stamp writes through `PUT /vault/<path>`. Nothing is written behind
Obsidian's back.

    python3 archive_note_sync.py check    --archive /path/to/archive
    python3 archive_note_sync.py stamp    --archive /path/to/archive
    python3 archive_note_sync.py identify --vault jrc-notes --archive /path/to/archive

The API cannot say WHICH vault it serves, so each vault carries an identity: a
`.pha-vault.md` note at its root naming the vault and the archive it belongs to.
Every run starts by printing it. `stamp` refuses to write to a vault that has no
sentinel, and both commands refuse a vault whose sentinel names a different
archive — the wrong vault is otherwise indistinguishable from an empty one.

Environment:
    OBSIDIAN_API_KEY    the Local REST API key (required; the MCP server's key)
    OBSIDIAN_BASE_URL   default http://127.0.0.1:27123
    PHA_ARCHIVE_DIR     default for --archive (else the current directory)
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import pathlib
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

FENCE = '---'
SEARCH_TERM = 'archive_source'
SENTINEL = '.pha-vault.md'
DEFAULT_BASE_URL = os.environ.get('OBSIDIAN_BASE_URL') or 'http://127.0.0.1:27123'
DEFAULT_ARCHIVE = pathlib.Path(
    os.environ.get('PHA_ARCHIVE_DIR') or pathlib.Path.cwd()
).expanduser()


class Vault:
    """Obsidian's Local REST API, addressed by vault-relative path."""

    def __init__(self, base_url=DEFAULT_BASE_URL, api_key=None, timeout=20):
        self.base_url = base_url.rstrip('/')
        self.api_key = api_key or os.environ.get('OBSIDIAN_API_KEY')
        self.timeout = timeout
        if not self.api_key:
            raise SystemExit(
                'OBSIDIAN_API_KEY is not set: the script talks to Obsidian over'
                ' its Local REST API (the key the MCP server uses).')

    def _call(self, method, path, query=None, body=None, content_type=None,
              missing_ok=False):
        url = self.base_url + path
        if query:
            url += '?' + urllib.parse.urlencode(query)
        data = body.encode('utf-8') if isinstance(body, str) else body
        request = urllib.request.Request(url, data=data, method=method)
        request.add_header('Authorization', 'Bearer ' + self.api_key)
        if content_type:
            request.add_header('Content-Type', content_type)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.read()
        except urllib.error.HTTPError as err:
            if missing_ok and err.code == 404:
                return None
            if err.code in (401, 403):
                raise SystemExit(
                    'Obsidian refused the API key (HTTP %d): check '
                    'OBSIDIAN_API_KEY.' % err.code)
            raise SystemExit(
                'Obsidian returned HTTP %d for %s %s' % (err.code, method, path))
        except urllib.error.URLError as err:
            raise SystemExit(
                'cannot reach the Obsidian Local REST API at %s (%s). Is Obsidian'
                ' running with the Local REST API plugin enabled?'
                % (self.base_url, err.reason))

    def paths(self):
        raw = self._call('GET', '/vault/')
        return list(json.loads(raw or b'{}').get('files') or [])

    def shape(self, limit=6):
        """(first few top-level entries, total entries) — a recognisable face."""
        entries = self.paths()
        names = [e for e in entries if '/' not in e.rstrip('/')]
        return names[:limit], len(entries)

    def candidates(self):
        raw = self._call('POST', '/search/simple/',
                         query={'query': SEARCH_TERM, 'contextLength': 0})
        hits = json.loads(raw or b'[]')
        return sorted({h['filename'] for h in hits if h.get('filename')})

    def read(self, path):
        return self._call(
            'GET', '/vault/' + urllib.parse.quote(path, safe='/')).decode('utf-8')

    def read_or_none(self, path):
        raw = self._call('GET', '/vault/' + urllib.parse.quote(path, safe='/'),
                         missing_ok=True)
        return None if raw is None else raw.decode('utf-8')

    def write(self, path, text):
        self._call('PUT', '/vault/' + urllib.parse.quote(path, safe='/'),
                   body=text, content_type='text/markdown')


def read_frontmatter(text, name='<note>'):
    """Return (frontmatter dict or None, lines) for one note's text."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != FENCE:
        return None, lines
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == FENCE:
            end = i
            break
    if end is None:
        return None, lines
    frontmatter = {}
    for line in lines[1:end]:
        match = re.match(r'^([A-Za-z0-9_\-]+):\s*(.*)$', line)
        if match:
            frontmatter[match.group(1)] = match.group(2).strip()
    return frontmatter, lines


def apply_updates(lines, updates, name='<note>'):
    """Return the note with the given frontmatter keys set (body untouched)."""
    if not lines or lines[0].strip() != FENCE:
        raise SystemExit(name + ': no YAML frontmatter; refusing to stamp')
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() == FENCE:
            end = i
            break
    if end is None:
        raise SystemExit(name + ': unterminated YAML frontmatter')
    out = list(lines)
    for key, value in updates.items():
        pattern = re.compile(r'^' + re.escape(key) + r':\s*')
        for i in range(1, end):
            if pattern.match(out[i]):
                out[i] = key + ': ' + value
                break
        else:
            out.insert(end, key + ': ' + value)
            end += 1
    return '\n'.join(out) + '\n'


def sha256_file(path):
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def mtime_iso(path):
    return dt.datetime.fromtimestamp(path.stat().st_mtime).replace(
        microsecond=0).isoformat()


def sentinel_text(vault_name, archive, role='notes'):
    return (
        '---\n'
        'vault: ' + vault_name + '\n'
        'pha_archive: ' + str(archive) + '\n'
        'role: ' + role + '\n'
        '---\n\n'
        'Written by pha (`archive_note_sync.py identify`) so an agent can tell\n'
        'which vault it is talking to. The Obsidian API cannot name its vault,\n'
        'and the wrong vault looks exactly like an empty one. Do not edit by\n'
        'hand; re-run `identify` instead.\n'
    )


def resolved(path):
    return pathlib.Path(path).expanduser().resolve()


def identify(vault, archive):
    """Say which vault the API serves: (state, line).

    state is 'ok' (sentinel matches this archive), 'missing' (no sentinel:
    identity unknown), or 'wrong' (the sentinel belongs to another archive).
    """
    names, total = vault.shape()
    face = ', '.join(names) if names else '(no top-level entries)'
    raw = vault.read_or_none(SENTINEL)
    if raw is None:
        return 'missing', ('vault: UNIDENTIFIED \u2014 %d entries \u2014 top-level: %s'
                           % (total, face))
    frontmatter, _ = read_frontmatter(raw, SENTINEL)
    frontmatter = frontmatter or {}
    name = frontmatter.get('vault') or '(unnamed)'
    recorded = frontmatter.get('pha_archive') or ''
    same = bool(recorded) and resolved(recorded) == resolved(archive)
    if not same:
        return 'wrong', ('vault: WRONG \u2014 %s says archive %s, this run is for %s'
                         % (name, recorded or '(none)', resolved(archive)))
    return 'ok', ('vault: %s \u2014 %d entries \u2014 archive: %s'
                  % (name, total, recorded))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description='Check, stamp or identify archive provenance in Obsidian '
                    'notes (through the Local REST API; no vault path).')
    parser.add_argument('command', choices=['check', 'stamp', 'identify'])
    parser.add_argument('--archive', type=pathlib.Path, default=DEFAULT_ARCHIVE,
                        help='pha archive root (default: $PHA_ARCHIVE_DIR or cwd)')
    parser.add_argument('--base-url', default=DEFAULT_BASE_URL,
                        help='Obsidian Local REST API (default: $OBSIDIAN_BASE_URL'
                             ' or http://127.0.0.1:27123)')
    parser.add_argument('--key', default=None,
                        help='API key (default: $OBSIDIAN_API_KEY)')
    parser.add_argument('--vault', default=None,
                        help='identify only: the vault name to record '
                             '(folder basename, e.g. jrc-notes)')
    parser.add_argument('--role', default='notes',
                        help='identify only: a short role, e.g. notes or main-notes')
    parser.add_argument('--verbose', action='store_true')
    args = parser.parse_args(argv)

    vault = Vault(base_url=args.base_url, api_key=args.key)

    if args.command == 'identify':
        if not args.vault:
            raise SystemExit(
                'identify needs --vault <name> (the folder basename the Obsidian'
                ' CLI accepts, e.g. --vault jrc-notes).')
        state, line = identify(vault, args.archive)
        print(line)
        if state == 'wrong':
            raise SystemExit(
                'refusing to overwrite a sentinel that names another archive:'
                ' that is evidence, not a gap to fill. Decide which side is wrong')
        vault.write(SENTINEL, sentinel_text(args.vault, str(resolved(args.archive)),
                                            args.role))
        print('wrote ' + SENTINEL + ' \u2014 vault: ' + args.vault
              + ' \u2014 archive: ' + str(resolved(args.archive)))
        return 0

    state, line = identify(vault, args.archive)
    print(line)
    if state == 'wrong':
        raise SystemExit(
            'refusing to work on the wrong vault: the sentinel names another'
            ' archive. Nothing was read or written.')
    if state == 'missing':
        if args.command == 'stamp':
            raise SystemExit(
                'vault is UNIDENTIFIED: this vault carries no ' + SENTINEL + ', so'
                ' it cannot be proven to be the intended one. Confirm with the user'
                ' that the vault printed above is the right one, then run'
                ' `archive_note_sync.py identify --vault <name> --archive '
                + str(resolved(args.archive)) + '` and retry. Nothing was written.')
        print('warning: vault is UNIDENTIFIED (no ' + SENTINEL + '); reads only')

    checked = 0
    changed = 0
    for note in vault.candidates():
        if not note.endswith('.md'):
            continue
        text = vault.read(note)
        frontmatter, lines = read_frontmatter(text, note)
        if not frontmatter or not frontmatter.get('archive_source'):
            continue
        checked += 1
        source = args.archive / frontmatter['archive_source']
        if not source.exists():
            print('MISSING_SOURCE\t' + note + '\t' + frontmatter['archive_source'])
            changed += 1
            continue
        current_sha = sha256_file(source)
        current_mtime = mtime_iso(source)
        recorded_sha = frontmatter.get('archive_source_sha256', '')
        status = 'UP_TO_DATE' if recorded_sha == current_sha else 'STALE'
        if status == 'STALE':
            changed += 1
        if args.command == 'check':
            print(status + '\t' + note + '\t' + frontmatter['archive_source'])
        else:
            updates = {
                'archive_source_sha256': current_sha,
                'archive_source_mtime': current_mtime,
                'vault_synced_at': dt.datetime.now().replace(
                    microsecond=0).isoformat(),
                'vault_note_updated': dt.date.today().isoformat(),
            }
            vault.write(note, apply_updates(lines, updates, note))
            print('STAMPED\t' + note + '\t' + frontmatter['archive_source'])
        if args.verbose:
            shown = recorded_sha[:12] if recorded_sha else 'missing'
            print('  recorded=' + shown + ' current=' + current_sha[:12]
                  + ' mtime=' + current_mtime)
    if args.command == 'check':
        print('checked=' + str(checked) + ' stale_or_missing=' + str(changed))
    return 0


if __name__ == '__main__':
    sys.exit(main())
'''

_SKILL_TIMELINK_KLEIO_PROVENANCE = r'''---
name: timelink-kleio-provenance
description: Use when citing facts that come from Timelink/Dehergne prosopography (entities such as `deh-*`, `bio-*`, `ivc-*`, `manuel-*`) or when a note needs a link to the original Kleio `.cli`/`.kleio` source file and line. Covers where the Timelink SQLite databases live, the `attributes → entities → sources` join that yields the Kleio file path and line number, how to turn that into a `vscode://file/<absolute-path>:<line>` link, and the caveats about line drift, uncertainty markers and file-level bibliographies.
---

# Timelink / Kleio provenance and citations

## What this is for

Timelink prosopographies (the Dehergne *Répertoire des Jésuites de Chine*, the
China–Coimbra project, etc.) are built from **Kleio source files** (`.cli` /
`.kleio`). Those files are imported into a SQLite database, where each fact is
an **attribute** row. The database keeps enough information to point back to
the exact **file and line** of the original fact. This skill says how to find
that file and line, and how to render it as a clickable link (VS Code
`vscode://file/…:line`).

Never cite the Obsidian `deh-*.md` export as if it were the source. Go to the
SQLite row and from there to the Kleio file + line.

## Where the data lives

The Timelink home is `$MHK_HOME` (the helper reads `MHK_HOME`, then `MHK`,
defaulting to `~/mhk-home`; check `.mhk-home`, `.kleio.json`). Useful entry
points:

| path | what it is |
| --- | --- |
| `mhk-home/.db_status` | database schemas and row counts (`dehergne`, `china_coimbra`, `mhk`) |
| `mhk-home/sources/<project>/database/sqlite/<project>.sqlite` | read-only SQLite backup of the project's database (e.g. `sources/dehergne/database/sqlite/dehergne.sqlite`, `sources/china-coimbra/database/sqlite/china_coimbra.sqlite`) |
| `mhk-home/sources/<project>/sources/*.cli` | the Kleio source files (e.g. `sources/dehergne/sources/dehergne-t.cli`) |
| `mhk-home/system/db/mhk/imports/<project>/` | import folders per project |
| `mhk-home/sources/<project>/inferences/` | derived reports (e.g. the Coimbra lists) |

The live services (Kleio at `http://localhost:8088`, MySQL at `:3306`) may not
be running. The SQLite backups are read-only and sufficient. Do **not** modify
them.

## Schema (the bits that matter)

- `attributes`: `id` (the **attr_id**), `entity` (the person id), `the_type`,
  `the_value`, `the_date`, `obs`.
- `entities`: `id`, `class`, `inside`, `the_source`, `the_order`, `the_level`,
  `the_line`, `groupname`, `extra_info`.
- `sources`: `id`, `the_type`, `the_date`, `loc`, `ref`, `kleiofile`,
  `replaces`, `obs`.

Key model facts:

- Every attribute is itself an entity: **`attributes.id = entities.id`**; the
  person it belongs to is `attributes.entity`.
- The attribute entity's **`the_source`** is the source id; **`the_line`** is
  the line for the attribute in the Kleio file.
- **`sources.kleiofile`** is the path of the Kleio file relative to
  *kleio-home*; **`sources.obs`** is the bibliographic description of the
  source (file-level, not necessarily person-level).

## The query

```sql
SELECT a.id AS attr_id, a.entity AS entity_id, a.the_type, a.the_value, a.the_date,
       e.the_line, e.the_source, s.kleiofile, s.obs AS source_desc
FROM attributes a
JOIN entities e ON e.id = a.id
LEFT JOIN sources s ON s.id = e.the_source
WHERE a.entity = ? AND a.the_type LIKE ? AND a.the_value LIKE ?;
```

Worked example:

- `attributes` row: `id = deh-antoine-thomas-att430-124`,
  `entity = deh-antoine-thomas`, `the_type = estadia-x`,
  `the_value = Coimbra`, `the_date = 1678000`.
- `entities` row for that attr_id: `the_line = 670`,
  `the_source = dehergne-t`.
- `sources` row `dehergne-t`: `kleiofile = /kleio-home/sources/dehergne-t.cli`,
  `obs = Dehergne, … Répertoire…, 1973. Letra T…`.
- Result to cite: **`sources/dehergne-t.cli`, line 670**.

## Kleio-home and the local file

*Kleio-home* is the directory that contains the `database` directory of the
SQLite database. For
`$MHK_HOME/sources/dehergne/database/sqlite/dehergne.sqlite`,
kleio-home is `$MHK_HOME/sources/dehergne`; for
`…/sources/china-coimbra/database/sqlite/china_coimbra.sqlite`, it is
`$MHK_HOME/sources/china-coimbra`.

The `kleiofile` value keeps the original container prefix `/kleio-home/…`. To
get the local file:

1. strip `/kleio-home/` from `kleiofile` (e.g. `sources/dehergne-t.cli`, or
   `sources/china-coimbra-biografias/sources/coimbra-visitantes.cli`);
2. locate the file under `mhk-home/sources/**/sources/` by basename, e.g.
   - `sources/dehergne-t.cli` →
     `$MHK_HOME/sources/dehergne/sources/dehergne-t.cli`;
   - `sources/china-coimbra-biografias/sources/coimbra-visitantes.cli` →
     `$MHK_HOME/sources/china-coimbra-biografias/sources/coimbra-visitantes.cli`.

**Verify the local file exists before writing a link.**

## The citation and the link

Cite the `attr_id`, the Kleio file, the line, the source id and `sources.obs`.
VS Code link format:

```
vscode://file/<absolute-path>:<line>
```

The Markdown form (label = relative path + line):

```markdown
[sources/dehergne-t.cli:670](vscode://file/<absolute-path-to-kleio-home>/sources/dehergne-t.cli:670)
```

- No extra slash after `file/`: `vscode://file/<absolute-path>:<line>`, not
  `vscode://file//<absolute-path>:<line>`.
- Paths with spaces must be percent-encoded (`%20`).
- Alternative from a terminal: `code -g <absolute-path>:<line>`.
- Obsidian may or may not make custom URI schemes clickable; always keep the
  plain path + line and the `attr_id` visible as a fallback.

## Caveats

- **Line drift:** `entities.the_line` is the line recorded at import time. If
  the `.cli` has been edited since, the line may have shifted. The `attr_id`
  disambiguates; if a link lands on the wrong line, give the `attr_id` and/or
  search the file for the `the_type`/`the_value` token. Example: the DB
  records line 670 for `deh-antoine-thomas-att430-124`, while the current file
  may have the `ls$estadia-x/Coimbra` line at a different position.
- **Uncertainty:** `%?` in the Kleio line (and often the Timelink record)
  flags the fact as uncertain; keep the `(?)` in the note.
- **File-level bibliography:** `sources.obs` describes the whole source file
  (e.g. "Dehergne, … Letra T"), not the individual person.
- **Multiple projects:** search both `dehergne.sqlite` (entities `deh-*`) and
  `china_coimbra.sqlite` (entities `bio-*`, `ivc-*`, `duarte-*`,
  `manuel-*`, …); a person can appear in both with different ids.

## Common searches

Find every attribute of a person that mentions Coimbra:

```sql
SELECT a.id, a.the_type, a.the_value, a.the_date
FROM attributes a
WHERE a.entity = 'deh-antoine-thomas' AND a.the_value LIKE '%Coimbra%';
```

Find everyone with an `estadia` in Coimbra (not only `jesuita-entrada`):

```sql
SELECT a.id, a.entity, a.the_type, a.the_value, a.the_date
FROM attributes a
WHERE a.the_type LIKE 'estadia%' AND a.the_value LIKE '%Coimbra%';
```

Then run the provenance query above on each `a.id`/`a.entity`.

## Helper

`timelink_provenance.py` in this skill folder (`<archive>/skills/timelink-kleio-provenance/`
when seeded into an archive) takes a database or project name and an entity id,
runs the join and prints the citation and the VS Code link. It reads `MHK_HOME`
(or `MHK`, defaulting to `~/mhk-home`), and `--db` also accepts a `.sqlite` path.
See its `--help`.
'''

_SKILL_TIMELINK_KLEIO_PROVENANCE_HELPER = """#!/usr/bin/env python3
\"\"\"Timelink/Kleio provenance helper.

Set MHK_HOME (or MHK) to the Timelink home, or pass a .sqlite path as --db.

Usage:
  python3 timelink_provenance.py --db dehergne --entity deh-antoine-thomas
  python3 timelink_provenance.py --db china_coimbra --entity duarte-de-sande --value Coimbra
  python3 timelink_provenance.py --db /path/to/dehergne.sqlite --entity deh-adriano-pestana --json

For each matching attribute it prints the attr_id, the Kleio file and line
(from entities.the_line / sources.kleiofile), and a vscode://file/<abs>:<line>
link. Read-only: it never writes to the database or the Kleio files.
\"\"\"
import argparse, glob, json, os, sqlite3, sys

MHK = os.path.expanduser(
    os.environ.get('MHK_HOME') or os.environ.get('MHK') or '~/mhk-home'
)

def resolve_db(name):
    if os.path.isfile(name):
        return os.path.abspath(name)
    pats = [os.path.join(MHK, 'sources', '*', 'database', 'sqlite', name + '.sqlite'),
            os.path.join(MHK, 'sources', '*', 'database', 'sqlite', name),
            os.path.join(MHK, '**', name + '.sqlite')]
    for p in pats:
        hits = sorted(glob.glob(p, recursive=True))
        if hits:
            return hits[0]
    sys.exit('database not found: ' + name + ' (set MHK_HOME or pass a .sqlite path)')

def kleio_home(db):
    # directory containing the 'database' directory of the sqlite db
    d = os.path.dirname(os.path.abspath(db))
    while d and d != '/':
        if os.path.basename(d) == 'database':
            return os.path.dirname(d)
        d = os.path.dirname(d)
    return os.path.dirname(os.path.abspath(db))

def local_file(kleiofile):
    rel = (kleiofile or '').replace('/kleio-home/', '').lstrip('/')
    base = os.path.basename(rel)
    hits = [h for h in glob.glob(os.path.join(MHK, 'sources', '**', base), recursive=True)
            if os.sep + 'sources' + os.sep in h]
    hits.sort(key=len)
    if hits:
        return hits[0]
    # fallback: try the relative path under mhk-home
    cand = os.path.join(MHK, rel)
    return cand if os.path.exists(cand) else ''

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--db', required=True, help='project name (dehergne, china_coimbra) or path to .sqlite')
    ap.add_argument('--entity', required=True, help='entity id, e.g. deh-antoine-thomas')
    ap.add_argument('--type', default='%', help='attribute type (SQL LIKE), default all')
    ap.add_argument('--value', default='%', help='attribute value (SQL LIKE), default all')
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args()
    db = resolve_db(args.db)
    con = sqlite3.connect('file:' + db + '?mode=ro', uri=True)
    con.row_factory = sqlite3.Row
    q = '''SELECT a.id AS attr_id, a.entity AS entity_id, a.the_type, a.the_value, a.the_date,
                  e.the_line, e.the_source, s.kleiofile, s.obs AS source_desc
           FROM attributes a
           JOIN entities e ON e.id = a.id
           LEFT JOIN sources s ON s.id = e.the_source
           WHERE a.entity = ? AND a.the_type LIKE ? AND a.the_value LIKE ?'''
    rows = [dict(r) for r in con.execute(q, (args.entity, args.type, args.value))]
    con.close()
    out = []
    for r in rows:
        lf = local_file(r['kleiofile'])
        line = r['the_line']
        r['local_file'] = lf
        r['vscode'] = ('vscode://file' + lf + ':' + str(line)) if lf else ''
        rel = (r['kleiofile'] or '').replace('/kleio-home/', '')
        r['cite'] = rel + ':' + str(line)
        out.append(r)
    if args.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return
    if not out:
        print('no attributes for', args.entity)
        return
    for r in out:
        print('entity :', r['entity_id'])
        print('attr_id:', r['attr_id'])
        print('type   :', r['the_type'], '=', r['the_value'], '| date:', r['the_date'])
        print('cite   :', r['cite'])
        print('file   :', r['local_file'] or r['kleiofile'])
        print('link   :', r['vscode'])
        print('source :', r['the_source'])
        print('desc   :', (r['source_desc'] or '').strip()[:300])
        print('-' * 70)

if __name__ == '__main__':
    main()
"""

_SKILL_LMSTUDIO_MODEL_LOCALITY = r'''---
name: lmstudio-model-locality
description: Use when configuring or starting `pha scan` / `pha edit` models on a machine with LM Studio and LM Link, especially when a model may be loaded on another device. Determines whether each model copy is local or remote with the `lms` CLI (the LM Studio API does not expose locality), and gives the pre-load recipe that makes a local model immune to LM Link routing.
---

# LM Studio Model Locality (LM Link)

## Why this exists

pha talks to an OpenAI-compatible endpoint (`base_url`, usually
`http://127.0.0.1:1234/v1`) and names a model (`model:` in
`models/<id>.md`). With **LM Link**, that local endpoint can be answered by
another device: the local LM Studio keeps serving the same port and routes a
request for a model that is already loaded remotely to that remote instance,
even when a copy exists on the local disk but is not loaded.

The LM Studio API does **not** tell you where a model is:

- `GET /v1/models` lists ids, nothing about location;
- `GET /api/v0/models` adds `state: loaded|not-loaded`, but still no device;
- an id shown as `loaded` can be loaded on a different machine.

The `lms` CLI does expose location. Always decide with `lms`, not with the
API, when the machine has LM Link enabled (or when you are not sure).

## The locality rules

Run the helper from this skill folder:

```sh
python3 scripts/lmstudio_locality.py                # all models
python3 scripts/lmstudio_locality.py --model qwen   # filter by id substring
python3 scripts/lmstudio_locality.py --json
python3 scripts/lmstudio_locality.py --model qwen --require-local
```

The rules it applies:

| view | command | local means | remote means |
| --- | --- | --- | --- |
| on disk | `lms ls --json` | `deviceIdentifier` is null / empty / this device's id | `deviceIdentifier` is another device's id (and `path` is often `"<deviceId>:..."`) |
| loaded | `lms ps --json` | `deviceIdentifier` is null / empty / this device's id | `deviceIdentifier` is another device's id |
| device names | `lms link status --json` | this device's `deviceIdentifier` / `deviceName` | each `peers[]` entry maps a remote id to a device name |
| server | `lms server status --json` | `running: true`, `port` | the local server is not running |

`lms ps --json` lists the loaded instances across LM Link; join
`deviceIdentifier` with `lms link status --json` to get the machine name.

Do not infer locality from:

- `base_url: http://127.0.0.1:1234/v1` — the port is local, the model is not;
- a `model:` id that appears in `/v1/models` — every LM Link device's models
  appear there too;
- `state: loaded` in `/api/v0/models` — loaded somewhere, not necessarily here.

## Preflight before `pha scan` / `pha edit`

1. Read the model the pass will use (for example
   `models/qwen3-vl-8b.md`) and note its `model:`, `base_url:` and `server:`.
2. Ask where that model is:
   ```sh
   python3 scripts/lmstudio_locality.py --model <model-id>
   ```
3. Act on the verdict:

   - **`local_loaded`** — ready. The helper prints the loaded identifier;
     make sure the model file's `model:` matches an identifier the API lists.
   - **`local_available_not_loaded`** — the usual LM Link trap. Pre-load the
     local copy *under a unique identifier* and point pha at that identifier:
     ```sh
     lms load <model-key> -y --identifier pha-local-<short-name>
     ```
     then in the pha model file:
     ```yaml
     model: pha-local-<short-name>
     ```
     `model:` must be the identifier, not the shared model key, so the request
     cannot be routed to the remote loaded instance. `pha`'s own
     `check_model` looks the identifier up in `/v1/models`, where a locally
     loaded instance appears immediately.
   - **`remote_loaded_only` / `remote_only`** — there is no local instance.
     Either download/pre-load a local copy and follow the step above, or
     accept remote execution explicitly. For remote execution set the model
     file's `server:` to the remote device name so pha's model-server lock
     serialises with other jobs that use that device, and budget for the
     network latency.
   - **`not_found`** — not on local disk and not visible through LM Link;
     download it or choose another model.

4. Re-run the helper with `--require-local` after loading:

   ```sh
   python3 scripts/lmstudio_locality.py --model <model-id> --require-local
   ```

   Exit status 0 means every matched model has a locally loaded instance.

5. Then start the pass. `pha doctor` shows the server keys and slots that
   pha will lock; see `skills/pha-document-operations/SKILL.md` for the
   targeted scan/edit commands and the model-server lock rules.

## The deterministic local recipe, in full

This was verified against LM Studio with LM Link, including a remote instance
of the same model already loaded:

```sh
lms load text-embedding-nomic-embed-text-v1.5@q4_k_m \
  -y --identifier pha-local-embed

# observe: the local instance has deviceIdentifier null
lms ps --json

# the API lists the identifier, and requests using it are served locally
curl -s http://127.0.0.1:1234/v1/models
curl -s http://127.0.0.1:1234/v1/embeddings \
  -H 'content-type: application/json' \
  -d '{"model":"pha-local-embed","input":"locality probe"}'
```

Point pha's embedding model at that identifier. The embedding model is NOT a
`models/<id>.md` file — it is `embeddings.model`, a machine setting, so change it
with the per-user setter rather than editing a checkout's `config.yaml`:

```sh
pha set embeddings --model pha-local-embed \
  --base-url http://127.0.0.1:1234/v1 --server this-machine
pha doctor        # "embedding model (semantic search)": model + where it came from
pha reindex       # re-embed with the new model (only that model's chunks are stale)
```

`--server this-machine` gives the endpoint a lock identity, so jobs that use the
same LM Studio serialise. `pha set embeddings` with no flags prints the current
model, endpoint and source; `--unset` returns to `config.yaml`/the default.

The unique identifier is the important part: the shared model key can already
be loaded remotely, while a fresh `pha-local-*` identifier is a local instance
and nothing else.

## If you cannot pre-load: disable LM Link for the pass

If the local model cannot be pre-loaded reliably, disable LM Link while the
pass runs, so the local server can only resolve local models:

```sh
lms link disable
# run the pha scan/edit pass
lms link enable
```

This is deterministic but machine-wide: it also stops other people on this
machine from reaching remote models while the pass runs. Prefer the unique
identifier recipe unless remote routing must be impossible.

## Quick reference

```sh
lms ls --json                # copies on disk; null deviceIdentifier = local
lms ps --json                # loaded instances; null deviceIdentifier = local
lms link status --json       # device id -> name, peers, this device
lms server status --json     # local server running/port
lms load <key> -y --identifier pha-local-<name>   # force a local instance
lms unload <identifier>                            # remove an instance
```

`lms load` is a mutation: load only the model you are about to use, and unload
it when the pass is over if the machine needs the memory. Never unload or
restart another user's loaded model without being asked.
'''

_SKILL_LMSTUDIO_MODEL_LOCALITY_HELPER = r'''#!/usr/bin/env python3
"""Report where LM Studio models live, for pha/model-server decisions.

LM Studio's own API (`/api/v0/models`, `/v1/models`) reports model ids and
`state: loaded|not-loaded`, but not *where* a model is loaded. With LM Link a
request to `localhost:1234` can be served by another device, and a model loaded
remotely can win over a local copy that is not loaded.

The `lms` CLI does report locality:

* ``lms ls --json``      model copies on disk; ``deviceIdentifier`` null = local
* ``lms ps --json``      loaded instances; ``deviceIdentifier`` null = local
* ``lms link status --json``  device id -> device name, this device included
* ``lms server status --json``  local server running/port

This script joins those views. It never loads or unloads a model; when a local
copy is present but not loaded it prints the exact ``lms load`` command to make
one, with a unique identifier that pha can then address directly.

Usage::

    python3 lmstudio_locality.py                 # every model
    python3 lmstudio_locality.py --model qwen    # filter by id substring
    python3 lmstudio_locality.py --json
    python3 lmstudio_locality.py --model qwen --require-local

Exit status is 0 normally, and with --require-local it is 0 only when every
matched model has a locally loaded instance.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys

# `lms` is Node and writes UTF-8; a Windows ANSI code page would mangle model
# ids and crash on a redirected stdout.
sys.stdout.reconfigure(encoding="utf-8", errors="replace")


def run_json(argv: list[str]) -> object:
    try:
        proc = subprocess.run(argv, capture_output=True, text=True,
                              encoding="utf-8", errors="replace")
    except FileNotFoundError:
        raise SystemExit("lms not found on PATH (LM Studio CLI is not installed)")
    text = (proc.stdout or "").strip()
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        raise SystemExit("failed: " + " ".join(argv) + (": " + detail if detail else ""))
    if not text:
        return None
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # `lms` sometimes prints progress/log lines before the JSON body.
        for opener in ("[", "{"):
            start = text.find(opener)
            if start >= 0:
                try:
                    return json.loads(text[start:])
                except json.JSONDecodeError:
                    continue
        raise SystemExit("could not parse JSON from: " + " ".join(argv))


def link_status() -> dict:
    try:
        data = run_json(["lms", "link", "status", "--json"])
    except SystemExit:
        return {}
    return data if isinstance(data, dict) else {}


def server_status() -> dict:
    try:
        data = run_json(["lms", "server", "status", "--json"])
    except SystemExit:
        return {}
    return data if isinstance(data, dict) else {}


def device_names(link: dict) -> dict[str, str]:
    names: dict[str, str] = {}
    for peer in link.get("peers") or []:
        dev = peer.get("deviceIdentifier")
        if dev:
            names[str(dev)] = str(peer.get("deviceName") or dev)
    dev = link.get("deviceIdentifier")
    if dev:
        names[str(dev)] = str(link.get("deviceName") or dev)
    return names


def is_current(dev, current: str | None) -> bool:
    if dev in (None, ""):
        return True
    if current and str(dev) == str(current):
        return True
    return False


def is_local_disk(entry: dict, current: str | None) -> bool:
    dev = entry.get("deviceIdentifier")
    path = str(entry.get("path") or "")
    if not is_current(dev, current):
        return False
    # Defensive: a remote path is prefixed with the remote device id.
    match = re.match(r"^([0-9a-f]{32}):", path)
    if match and (not current or match.group(1) != str(current)):
        return False
    return True


def suggested_identifier(model_key: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", "pha-local-" + model_key).strip("-")
    return cleaned[:80] or "pha-local-model"


def device_label(dev, names: dict[str, str], current: str | None) -> str:
    if dev in (None, ""):
        return "this device"
    if current and str(dev) == str(current):
        return str(names.get(str(dev), "this device"))
    return str(names.get(str(dev), "remote:" + str(dev)[:12]))


def collect(ls: list[dict], ps: list[dict], current: str | None) -> dict:
    models: dict[str, dict] = {}

    def entry_for(key: str, kind: str) -> dict:
        model = models.setdefault(key, {
            "modelKey": key,
            "type": kind,
            "disk": {"local": False, "local_path": None, "remote": []},
            "loaded": {"local": [], "remote": []},
        })
        if kind and not model.get("type"):
            model["type"] = kind
        return model

    for item in ls:
        if not isinstance(item, dict):
            continue
        key = str(item.get("modelKey") or item.get("indexedModelIdentifier") or item.get("path") or "?")
        model = entry_for(key, str(item.get("type") or ""))
        if is_local_disk(item, current):
            model["disk"]["local"] = True
            model["disk"]["local_path"] = item.get("path")
        else:
            dev = item.get("deviceIdentifier")
            if dev and dev not in model["disk"]["remote"]:
                model["disk"]["remote"].append(dev)

    for item in ps:
        if not isinstance(item, dict):
            continue
        key = str(item.get("modelKey") or item.get("identifier") or "?")
        model = entry_for(key, str(item.get("type") or ""))
        record = {
            "identifier": item.get("identifier"),
            "status": item.get("status"),
            "deviceIdentifier": item.get("deviceIdentifier"),
            "contextLength": item.get("contextLength"),
            "ttlMs": item.get("ttlMs"),
        }
        if is_current(item.get("deviceIdentifier"), current):
            model["loaded"]["local"].append(record)
        else:
            model["loaded"]["remote"].append(record)

    for model in models.values():
        if model["loaded"]["local"]:
            model["verdict"] = "local_loaded"
        elif model["disk"]["local"]:
            model["verdict"] = "local_available_not_loaded"
        elif model["loaded"]["remote"]:
            model["verdict"] = "remote_loaded_only"
        elif model["disk"]["remote"]:
            model["verdict"] = "remote_only"
        else:
            model["verdict"] = "not_found"
    return models


def recommendation(model: dict) -> str:
    key = model["modelKey"]
    if model["verdict"] == "local_loaded":
        ids = [str(r.get("identifier")) for r in model["loaded"]["local"] if r.get("identifier")]
        return "local instance loaded; address it by identifier: " + ", ".join(ids)
    if model["verdict"] == "local_available_not_loaded":
        ident = suggested_identifier(key)
        return (f"pre-load the local copy: lms load {key} -y --identifier {ident}; "
                f"then set `model: {ident}` in the pha model file")
    if model["verdict"] == "remote_loaded_only":
        return ("only a remote instance is loaded; pre-load the local copy first if "
                "the pass must run locally, or accept the remote device and record it "
                "in the model file's `server:` label")
    if model["verdict"] == "remote_only":
        return ("no local disk copy; download it locally or accept the remote copy, "
                "recording the remote device in the model file's `server:` label")
    return "not on local disk and not visible through LM Link"


def filter_models(models: dict, needle: str | None) -> list[dict]:
    rows = [m for m in models.values()]
    if needle:
        low = needle.lower()
        rows = [m for m in rows
                if low in str(m.get("modelKey", "")).lower()
                or any(low in str(r.get("identifier", "")).lower() for r in m["loaded"]["local"])
                or any(low in str(r.get("identifier", "")).lower() for r in m["loaded"]["remote"])]
    return sorted(rows, key=lambda m: str(m.get("modelKey")))


def render_human(payload: dict, rows: list[dict]) -> None:
    link = payload.get("link") or {}
    server = payload.get("server") or {}
    print("LM Studio locality")
    print(f"  this device : {link.get('deviceName') or '(LM Link disabled or unavailable)'}"
          f" {link.get('deviceIdentifier') or ''}".rstrip())
    print(f"  LM Link     : {link.get('status') or 'unknown'}"
          f" ({len(link.get('peers') or [])} peer(s))")
    if server:
        print(f"  local server: {'running' if server.get('running') else 'not running'}"
              f" on port {server.get('port')}")
    if not rows:
        print("  models      : none matched")
        return
    for model in rows:
        print()
        print(f"  {model['modelKey']}  [{model.get('type') or 'model'}]")
        print(f"    verdict: {model['verdict']}")
        disk = model["disk"]
        if disk["local"]:
            print(f"    local disk copy: {disk['local_path']}")
        names = payload.get("device_names") or {}
        if disk["remote"]:
            remotes = ", ".join(device_label(d, names, payload.get("deviceIdentifier")) for d in disk["remote"])
            print(f"    remote disk copies: {remotes}")
        for rec in model["loaded"]["local"]:
            print(f"    loaded local: {rec.get('identifier')} ({rec.get('status')})")
        for rec in model["loaded"]["remote"]:
            name = device_label(rec.get("deviceIdentifier"), names, payload.get("deviceIdentifier"))
            print(f"    loaded remote: {rec.get('identifier')} on {name} ({rec.get('status')})")
        print(f"    -> {recommendation(model)}")


def main() -> int:
    parser = argparse.ArgumentParser(description="report LM Studio model locality")
    parser.add_argument("--model", default=None,
                        help="only models whose id contains this substring")
    parser.add_argument("--json", action="store_true", help="emit JSON")
    parser.add_argument("--require-local", action="store_true",
                        help="exit non-zero unless every matched model is loaded locally")
    args = parser.parse_args()

    link = link_status()
    server = server_status()
    current = link.get("deviceIdentifier")
    try:
        ls = run_json(["lms", "ls", "--json"]) or []
        ps = run_json(["lms", "ps", "--json"]) or []
    except SystemExit as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not isinstance(ls, list):
        ls = []
    if not isinstance(ps, list):
        ps = []

    models = collect(ls, ps, str(current) if current else None)
    rows = filter_models(models, args.model)
    names = device_names(link)
    if args.json:
        print(json.dumps({
            "deviceIdentifier": current,
            "deviceName": link.get("deviceName"),
            "link": link,
            "server": server,
            "device_names": names,
            "models": rows,
        }, ensure_ascii=False, indent=2))
    else:
        render_human({
            "link": link,
            "server": server,
            "deviceIdentifier": current,
            "device_names": names,
        }, rows)

    if args.require_local:
        missing = [m for m in rows if m.get("verdict") != "local_loaded"]
        if missing:
            print("not loaded locally: " + ", ".join(str(m.get("modelKey")) for m in missing),
                  file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''

# The skills pha ships, as (folder_name, SKILL.md body). Embedded
# so seeding works with no source checkout; the repo's skills/ folder is the
# authored copy and a test keeps the two identical.
_SKILL_LIBRARY_FOLDERS = r'''---
name: pha-library-folders
description: Find and consolidate duplicated library folders in a personal-historical-archive (pha) archive — one document split across two dated folders (`<stem>_<date>`, which a timezone change causes), or a bare `edited-<editor>` alias sitting beside its `edited-<editor>@<model>` sibling. Use when the owner reports duplicated pages/readings or says a document "should have" files that are not there; when `pha status` or `pha doctor` flags a done document with no library folder; when an artifact filter wrote 0 files for a document that has records; or before re-processing a document whose library folder looks split.
---

# pha Library Folders

Consolidating a library folder that has been split in two — safely, reversibly,
and without re-running a model.

## Talk to a historian first

You are working inside an archive, so the person asking is most likely a
**historian, not a programmer**. Explain in their terms: "this document's pages
are in one folder and its generated records in another, so the search and the
citations were reading half of it; I am going to join them". Report the result
the same way ("3 of your volumes were split; the records are back beside the
pages").

Anything that **moves or deletes files** needs their agreement before you start,
and the machine's permission rules may ask for access outside the archive folder
— say what you need, what it is for, and what will change, then wait for a clear
yes.

## The two things that both look like "duplicate folders"

They have different causes and different fixes. Identify which one you have
before touching anything.

**1. Two DOCUMENT folders for one document.** The folder is
`library/<collection>/<stem>_<YYYY-MM-DD>/`. pha used to recompute that date
from the document's creation time **in the machine's current timezone**, so a
machine (or a laptop that travelled) whose zone changed looked for — and wrote —
a folder under a *different date* than the one on disk. One document then has
two folders: typically the pages (transcription + edited) in one and the encoder
deliverables (`records-*.json`, `concatenated-*.md`, `segments-*`,
`structure.json`, `.filter-stamps/`) in the other.

    ls -d library/*/*/<stem>_*        # two hits for one stem = this bug

Since pha 0.43.1 the folder name is **stored** on the document row
(`documents.library_slug`), so this no longer happens to new work — but the
folders created before the fix are still split, and this skill consolidates
them.

**2. A bare `edited-<editor>` beside `edited-<editor>@<model>`.** These are ONE
variant: the bare name only means the model was unknown when that folder was
written. pha already resolves only the qualified one, so the bare folder is
inert — but it occupies disk and misleads anyone reading `library/` by hand.
**Do not fix this by hand**: pha ships a guarded sweep for it (below).

## Do NOT "fix" a split by re-processing

`pha scan`/`pha edit`/`pha encode` are the wrong tool: they call a model (hours,
and the machine's model-server lock) and they are what *created* the split.
Re-running `pha encode` in particular can cost a full encoder pass over hundreds
of pages to regenerate what is already on disk.

The consolidation is a **filesystem move**. It calls no model, writes no
database row, and is reversible.

## Bug 1 — consolidate the dated folders

The skill ships the script; run it from the skill's own folder:

    # 1. ALWAYS dry-run first. It prints, per document, what it would move.
    python scripts/consolidate_library_date_dupes.py

    # 2. Read the report with the owner, then apply.
    python scripts/consolidate_library_date_dupes.py --apply

What it does, and why it is safe:

- It resolves **the canonical folder** the way pha now does: the folder that
  holds the document's `transcription-*` (its pages). That is where pha will
  write from now on.
- The other folder is *not* a duplicate — it holds the encoder deliverables. So
  every file **absent from, or differing from** the canonical copy is **moved
  into it**; nothing unique is left behind. The `source:` line in each moved
  `segments-*/*.md` is repointed at the new location so the provenance stays
  true.
- Only files already **byte-identical** to the canonical copy stay in the
  leftover folder, which is then parked under
  `bin/<date>-library-date-dupes/` with a `README.md` explaining what happened
  and how to revert. Nothing is deleted.
- The database is opened **read-only**: the consolidation writes no row. The
  folder name is stamped on the document by the next real scan/edit/encode pass.

Verify afterwards:

    pha status        # the ⚠ "library folder missing" marker must be gone
    pha doctor        # the `library` section must not appear
    ls -d library/*/*/<stem>_*        # exactly one hit per document now

## Bug 2 — the bare `edited-*` alias

There is a pha command for it; use that, never `rm`:

    pha prune --library-variants --dry-run     # read the report first
    pha prune --library-variants               # removes only what is provably redundant

Its guard is the point: it removes a bare folder **only when nothing lives in it
alone** — every page with text is exactly what the database holds (so
`pha export` regenerates it) or byte-identical to the qualified sibling. A
folder holding a genuinely different reading (an alternate OCR pass, another
translation generation) is **reported and kept**, and so is a bare-only variant
(a document whose only edited output is that folder). A re-run is a no-op.

Two habits worth keeping:

- **Back the folders up before the sweep**, as the archive already does for
  other retirements: copy each folder it will remove into
  `bin/<date>-bare-edited-variants/` with a short `README.md` (what it was, the
  date, and the `cp -a` command to put it back).
- The folders it keeps are an **archive decision, not a defect**: they hold a
  real reading. Do not delete them to make the tree tidy; tell the owner what
  they are and let them decide.

## If the folder is missing entirely

If a document is `done` but has **no** library folder at all (a cleanup outside
pha, a sync with `--delete`, a folder written under a date this machine no
longer computes), do not go looking for the split — regenerate it:

    pha export --doc N        # rewrites library/ from the database, no model call

Then re-encode if the records are missing too. `pha status` and `pha doctor`
report this case by name.

## What an agent must never do here

- Never `rm -rf` (or `mv`) a library folder to "clean up" a duplicate.
- Never hand-delete a bare `edited-*` folder — run the sweep, which refuses the
  ones that hold something.
- Never re-run `pha scan` / `pha edit` / `pha encode` to repair a split.
- Never edit a `segments-*` file by hand: it is generated output. Regenerate it
  with `pha export` / the encoder pass if it is wrong.
- Never merge two folders that hold **two different readings** of the same pages
  (two models, two translation generations): that is not a duplicate. Compare
  first — the `palaeographers-compare` skill is the tool for that.
'''


_SKILL_LIBRARY_FOLDERS_CONSOLIDATE = r'''#!/usr/bin/env python3
"""Consolidate a document's dated library folders after the timezone bug.

Ships with the `pha-library-folders` skill. Run it from the skill's own folder:

    python scripts/consolidate_library_date_dupes.py            # dry run
    python scripts/consolidate_library_date_dupes.py --apply
    python scripts/consolidate_library_date_dupes.py --doc 38 --doc 39 --apply

WHY THIS EXISTS. A document's library folder is
`library/<collection>/<stem>_<YYYY-MM-DD>/`. pha used to recompute that date from
the document's creation time **in the machine's current timezone**, so a machine
whose zone changed looked for — and wrote — a folder under a different date than
the one on disk: one document ended up with two folders. Since pha 0.43.1 the
name is stored on the document row (`documents.library_slug`), so no NEW split is
created; this repairs the ones already on disk.

THE OTHER FOLDER IS NOT A DUPLICATE. The folder pha now resolves to holds the
pages (transcription + edited); the other usually holds the encoder deliverables
(`records-*.json`, `concatenated-*.md`, `segments-*`, `structure.json`,
`.structure-*.sha256`, `.filter-stamps/`). Deleting it would destroy the output
the archive exists for. So this script MOVES every file that is absent from (or
differs from) the canonical folder into it, repoints the `source:` front-matter
line of the moved `segments-*/*.md` at the new location, and parks the
remainder — files already byte-identical to the canonical copy — under
`bin/<stamp>-library-date-dupes/` with a README explaining how to revert.

No model call and no database write: the connection is READ-ONLY, and the folder
name is stamped on the document by the next real scan/edit/encode pass.

The dry run is the default on purpose; nothing is written without `--apply`.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import hashlib
import shutil
import sys
from pathlib import Path


def _import_pha():
    """Use the INSTALLED pha; fall back to a checkout found above this file.

    An agent running this from an archive has pha installed and no source
    checkout — that is the normal case. The fallback is for running the same
    file from the pha repository itself.
    """
    try:
        from personal_historical_archive import db, ingest
        from personal_historical_archive.config import Config
        return db, ingest, Config
    except ImportError:
        pass
    for parent in Path(__file__).resolve().parents:
        candidate = parent / "src"
        if (candidate / "personal_historical_archive").is_dir():
            sys.path.insert(0, str(candidate))
            break
    from personal_historical_archive import db, ingest
    from personal_historical_archive.config import Config
    return db, ingest, Config


db, ingest, Config = _import_pha()


def _digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 16), b""):
            h.update(block)
    return h.hexdigest()


def _tree(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): _digest(p)
            for p in sorted(root.rglob("*")) if p.is_file()}


def _rewrite_source(text: str, old_name: str, new_name: str) -> tuple[str, bool]:
    """Point a moved artifact's `source:` front matter at its new folder."""
    out, changed = [], False
    for line in text.split("\n"):
        if line.startswith("source:") and f"/{old_name}/" in line:
            line = line.replace(f"/{old_name}/", f"/{new_name}/")
            changed = True
        out.append(line)
    return "\n".join(out), changed


def _groups(cfg, conn, wanted: set[int]) -> list[tuple[dict, Path, list[Path]]]:
    out = []
    for row in db.list_documents(conn, limit=100000):
        doc = dict(row)
        if wanted and int(doc["id"]) not in wanted:
            continue
        canon = ingest._resolve_library_dir(cfg, doc)
        others = [f for f in ingest._existing_doc_folders(cfg, doc) if f != canon]
        if others:
            out.append((doc, canon, others))
    return out


def _free_dir(base: Path) -> Path:
    cand, n = base, 1
    while cand.exists():
        n += 1
        cand = base.with_name(f"{base.name}-{n}")
    return cand


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Consolidate a document's dated library folders (dry run by default).")
    parser.add_argument("--apply", action="store_true",
                        help="perform the moves (default: dry run, nothing is written)")
    parser.add_argument("--doc", type=int, action="append", default=[],
                        help="only this document id (repeatable)")
    args = parser.parse_args()

    cfg = Config.load()
    # READ-ONLY on purpose: this repair is a filesystem move and must not run a
    # schema migration or write the database at all.
    conn = db.connect(cfg.db_path, readonly=True)
    groups = _groups(cfg, conn, set(args.doc))
    if not groups:
        print("nothing to consolidate — every document has exactly one library folder")
        return 0

    stamp = _dt.datetime.now().strftime("%Y%m%d")
    bin_root = _free_dir(cfg.bin / f"{stamp}-library-date-dupes")
    today = _dt.date.today().isoformat()

    moved_total = binned_total = 0
    report: list[str] = []
    for doc, canon, leftovers in groups:
        print(f'\n#{doc["id"]} {doc["filename"]}')
        print(f"  canonical : {canon.name}")
        canon_tree = _tree(canon) if canon.is_dir() else {}
        for leftover in leftovers:
            left_tree = _tree(leftover)
            move = [k for k, h in left_tree.items() if canon_tree.get(k) != h]
            size = sum((leftover / k).stat().st_size for k in move)
            print(f"  duplicate : {leftover.name}")
            print(f"      move into the canonical folder : {len(move)} file(s), {size/1e6:.1f} MB")
            print(f"      already identical there        : {len(left_tree) - len(move)}")
            if not args.apply:
                for k in move[:4]:
                    print(f"          + {k}")
                if len(move) > 4:
                    print(f"          … and {len(move) - 4} more")
                continue
            for rel in move:
                src, dst = leftover / rel, canon / rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                if dst.exists():
                    dst.unlink()
                if src.suffix == ".md" and "segments-" in rel:
                    text = src.read_text(encoding="utf-8")
                    text, changed = _rewrite_source(text, leftover.name, canon.name)
                    if changed:
                        dst.write_text(text, encoding="utf-8")
                        src.unlink()
                        continue
                shutil.move(str(src), str(dst))
            dest = bin_root / "library" / Path(doc["dir_path"] or "") / leftover.name
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(leftover), str(dest))
            moved_total += len(move)
            binned_total += 1
            rel_dest = dest.relative_to(cfg.archive_dir)
            print(f"      → {rel_dest}")
            report.append(
                f'## #{doc["id"]} {doc["filename"]}\n\n'
                f"- canonical folder (kept): `{canon.name}`\n"
                f"- folder parked here: `{leftover.name}` — {len(move)} file(s) were "
                f"MOVED into the canonical folder; the other {len(left_tree) - len(move)} "
                f"are byte-for-byte identical to the canonical copies.\n\n"
                f"To revert (this is only a PARTIAL revert — the moved files stay in "
                f"the canonical folder; move them back too):\n\n"
                f'    mv "{rel_dest}" \\\n'
                f'       "{Path("library") / Path(doc["dir_path"] or "") / leftover.name}"\n'
            )

    if not args.apply:
        print(f"\nDRY RUN — nothing written. {sum(len(o) for _, _, o in groups)} folder(s) "
              f"would be consolidated; backup under {bin_root.relative_to(cfg.archive_dir)}")
        return 0

    bin_root.mkdir(parents=True, exist_ok=True)
    (bin_root / "README.md").write_text(
        "# Duplicated library folders (timezone) — consolidated\n\n"
        f"Moved here on {today} while repairing the bug where a document's library\n"
        "folder name was recomputed from the machine's timezone (fixed in pha 0.43.1;\n"
        "see `pha-library-slug-timezone-bug-report.md` in the pha source repository).\n\n"
        "Each document had the SAME version in two folders with different dates. The\n"
        "canonical folder is the one holding the transcription; the other held the\n"
        "records and the generated segments. Before anything was moved, **every** file\n"
        "that did not exist (or differed) in the canonical folder was MOVED into it —\n"
        "so what is left here is, file by file, byte-for-byte identical to the\n"
        "canonical copy. Nothing that existed only here was lost. There is no\n"
        "`manifest.json`: `pha bin list` deliberately ignores this folder.\n\n"
        "## What was done, per document\n\n"
        + "\n".join(report) +
        "\n## Verify\n\n"
        "    pha status        # the library-missing marker must be gone\n"
        "    pha doctor        # the `library` section must not appear\n",
        encoding="utf-8",
    )
    print(f"\nDONE — {moved_total} file(s) moved into the canonical folders, "
          f"{binned_total} folder(s) parked under {bin_root.relative_to(cfg.archive_dir)}")
    print("verify with `pha status` (the library-missing marker must be gone)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
'''


SKILLS: tuple[tuple[str, str], ...] = (
    ("lmstudio-model-locality", _SKILL_LMSTUDIO_MODEL_LOCALITY),
    ("obsidian-vault", _SKILL_OBSIDIAN_VAULT),
    ("palaeographers-compare", _SKILL_PALEOGRAPHERS_COMPARE),
    ("pha-document-operations", _SKILL_DOCUMENT_OPERATIONS),
    ("pha-library-folders", _SKILL_LIBRARY_FOLDERS),
    ("pha-search-context", _SKILL_SEARCH_CONTEXT),
    ("pha-zotero-bibliography", _SKILL_ZOTERO_BIBLIOGRAPHY),
    ("timelink-kleio-provenance", _SKILL_TIMELINK_KLEIO_PROVENANCE),
)

# Extra files that travel with a skill (helper scripts, examples, licence, its
# own README), as (folder_name, ((path relative to the skill folder, text),
# ...)). SKILL.md is implicit and always first; a skill with no entry here is
# just its SKILL.md.
SKILL_FILES: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    (
        "lmstudio-model-locality",
        (
            ("scripts/lmstudio_locality.py", _SKILL_LMSTUDIO_MODEL_LOCALITY_HELPER),
        ),
    ),
    (
        "obsidian-vault",
        (
            ("scripts/archive_note_sync.py", _SKILL_OBSIDIAN_VAULT_ARCHIVE_NOTE_SYNC),
        ),
    ),
    (
        "palaeographers-compare",
        (
            ("README.md", _SKILL_PALEOGRAPHERS_COMPARE_README),
            ("LICENSE", _SKILL_PALEOGRAPHERS_COMPARE_LICENSE),
            ("examples/entry-format.md", _SKILL_PALEOGRAPHERS_COMPARE_ENTRY_FORMAT),
            ("scripts/make_reference.py", _SKILL_PALEOGRAPHERS_COMPARE_MAKE_REFERENCE),
            ("scripts/normalize_comparison.py", _SKILL_PALEOGRAPHERS_COMPARE_NORMALIZE),
            ("scripts/verify_comparison.py", _SKILL_PALEOGRAPHERS_COMPARE_VERIFY),
        ),
    ),
    (
        "pha-library-folders",
        (
            ("scripts/consolidate_library_date_dupes.py",
             _SKILL_LIBRARY_FOLDERS_CONSOLIDATE),
        ),
    ),
    (
        "timelink-kleio-provenance",
        (
            ("timelink_provenance.py", _SKILL_TIMELINK_KLEIO_PROVENANCE_HELPER),
        ),
    ),
)


def bundled_skills() -> tuple[tuple[str, str], ...]:
    """The skills pha ships, as (folder_name, SKILL.md text)."""
    return SKILLS


def bundled_skill_files() -> tuple[tuple[str, tuple[tuple[str, str], ...]], ...]:
    """Every file of every bundled skill, as
    (folder_name, ((path relative to the skill folder, text), ...)).

    `SKILL.md` is always first, followed by the files in `SKILL_FILES`. The
    order is deterministic (skills follow `SKILLS`), so seeding is reproducible.
    """
    extras = dict(SKILL_FILES)
    return tuple(
        (name, (("SKILL.md", body),) + extras.get(name, ()))
        for name, body in bundled_skills()
    )


# --- updating the bundled skills without destroying local work -------------
#
# Skills are guidance an agent obeys, so a fixed copy goes stale: pha must be
# able to improve `pha-search-context` and have the improvement reach the
# archive. But this folder is also the owner's (they are invited to edit and
# extend it), so a blind overwrite would throw away their work.
#
# The rule, the same one the archive docs use: every bundled file is written
# with a trailing stamp recording a hash of the body pha wrote. A file that
# still carries a MATCHING hash is untouched and can be refreshed; a file whose
# body no longer matches was edited and is never overwritten silently — it is
# reported, and `pha skills update --replace` is the explicit way to take the
# bundled version (the old file is backed up first).
#
# The stamp goes at the END, not the top: a `SKILL.md` must begin with its YAML
# front matter, and the helper scripts are Python/JSON, so an HTML comment would
# be a syntax error there.

_SKILL_MARKER_MD = "<!-- pha-skill-template: sha256:"
_SKILL_MARKER_HASH = "# pha-skill-template: sha256:"

# Which extras are not prose, so the stamp must be a `#` comment.
_HASH_COMMENT_SUFFIXES = {
    ".py", ".sh", ".bash", ".zsh", ".js", ".mjs", ".ts", ".json", ".yaml",
    ".yml", ".toml", ".ini", ".cfg", ".pl", ".rb", ".r", ".sql",
}


def _marker_prefix(relative_path: str) -> tuple[str, str]:
    suffix = Path(relative_path).suffix.lower()
    if suffix in _HASH_COMMENT_SUFFIXES:
        return _SKILL_MARKER_HASH, ""
    return _SKILL_MARKER_MD, " -->"


def _normalise(body: str) -> str:
    """One trailing newline, so a stamped file round-trips byte for byte."""
    return body.rstrip("\n") + "\n"


def _skill_sha(body: str) -> str:
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def stamp_skill(relative_path: str, body: str) -> str:
    """The text pha writes to the archive: the body plus its trailing stamp."""
    normalised = _normalise(body)
    prefix, suffix = _marker_prefix(relative_path)
    return (f"{normalised}\n{prefix}{_skill_sha(normalised)}{suffix}\n")


def _stamp_info(relative_path: str, text: str) -> tuple[str, str | None, str]:
    """(body before the stamp, recorded hash, text after the stamp).

    The stamp is only meaningful as the LAST content of the file. Text after it
    means the owner appended something — common, since the stamp sits at the end
    — and then the file is edited, not pristine.
    """
    prefix, suffix = _marker_prefix(relative_path)
    index = text.rfind(prefix)
    if index == -1:
        return _normalise(text), None, ""
    end = text.find(suffix, index + len(prefix)) if suffix else text.find("\n", index)
    if end == -1:
        return _normalise(text), None, ""
    recorded = text[index + len(prefix):end].strip()
    is_hash = len(recorded) == 64 and all(c in "0123456789abcdef" for c in recorded)
    if not is_hash:
        return _normalise(text), None, ""
    trailing_start = text.find("\n", end)
    trailing = "" if trailing_start == -1 else text[trailing_start + 1:]
    return _normalise(text[:index]), recorded, trailing


def unstamp_skill(relative_path: str, text: str) -> tuple[str, str | None]:
    """(body, recorded hash) for a file pha wrote; (body, None) when unstamped."""
    body, recorded, trailing = _stamp_info(relative_path, text)
    if trailing.strip():
        # content after the stamp: the file is no longer what pha wrote
        return _normalise(text), None
    return body, recorded


def _file_state(relative_path: str, text: str, bundled: str) -> str:
    """current | stamp | update | modified | unverified (see the block above)."""
    body, recorded, trailing = _stamp_info(relative_path, text)
    target = _normalise(bundled)
    if recorded is None:
        # Written before pha stamped skills (or pha's stamp was removed): pha
        # cannot prove it is untouched, so it is the owner's unless it still
        # matches the bundle exactly.
        return "stamp" if body == target else "unverified"
    if trailing.strip():
        return "modified"
    if _skill_sha(body) != recorded:
        return "modified"
    if body == target:
        return "current"
    return "update"


def bundled_skill_map() -> dict[str, str]:
    """Every bundled file as {archive-relative path: body}, README first."""
    out: dict[str, str] = {"README.md": SKILLS_README_MD}
    for name, files in bundled_skill_files():
        for relative_path, body in files:
            out[f"{name}/{relative_path}"] = body
    return out


def skill_states(archive_dir: str | Path) -> list[dict]:
    """What the archive's `skills/` folder holds against what pha bundles.

    Each entry: {path, state, has_local}. `state` is
    missing | current | stamp | update | modified | unverified.
    """
    root = Path(archive_dir) / "skills"
    states: list[dict] = []
    for relative_path, bundled in bundled_skill_map().items():
        target = root / relative_path
        if not target.is_file():
            states.append({"path": relative_path, "state": "missing",
                           "has_local": False})
            continue
        try:
            text = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            states.append({"path": relative_path, "state": "unverified",
                           "has_local": True})
            continue
        states.append({
            "path": relative_path,
            "state": _file_state(relative_path, text, bundled),
            "has_local": True,
        })
    return states


def _write_atomic(target: Path, text: str) -> None:
    """Write via a sibling temp file so a concurrent pha never sees half a file."""
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".pha-tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(target)


def _backup_root(archive_dir: Path) -> Path:
    import time

    stamp = time.strftime("%Y%m%d-%H%M%S")
    return archive_dir / ".pha" / "skills-backup" / stamp


def seed_archive_skills(archive_dir: str | Path,
                        refresh: bool = False) -> list[tuple[str, str]]:
    """Create `<archive>/skills/` and keep pha's own files identifiable.

    Actions per file: `created` (was missing), `stamped` (identical text, pha
    added its stamp), `updated` (an untouched bundled file refreshed — only
    with `refresh=True`), `kept` (left exactly as it is: the owner edited it, it
    predates the stamp, or an update is waiting for `pha skills update`).

    Default `refresh=False` is what `ensure_dirs` runs on every command: it is
    silent, creates what is missing, and stamps the files that still match the
    bundle so their provenance is known — but it never replaces outdated text,
    because that is the owner's decision to make on an update
    (`apply_skill_updates`, `pha skills update`). A file the owner edited is
    never overwritten here or there without `replace=True`.
    """
    root = Path(archive_dir) / "skills"
    root.mkdir(parents=True, exist_ok=True)
    results: list[tuple[str, str]] = []
    for relative_path, bundled in bundled_skill_map().items():
        target = root / relative_path
        if not target.is_file():
            _write_atomic(target, stamp_skill(relative_path, bundled))
            results.append((relative_path, "created"))
            continue
        try:
            current = target.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            results.append((relative_path, "kept"))
            continue
        state = _file_state(relative_path, current, bundled)
        if state == "stamp" or (state == "update" and refresh):
            _write_atomic(target, stamp_skill(relative_path, bundled))
            results.append((relative_path, "stamped" if state == "stamp" else "updated"))
        else:  # current | update (waiting) | modified | unverified
            results.append((relative_path, "kept"))
    return results


def apply_skill_updates(archive_dir: str | Path, replace: bool = False,
                        only: list[str] | None = None) -> dict:
    """Apply bundled-skill updates, optionally replacing locally edited files.

    `replace` overwrites the files the owner changed (`modified`) or that predate
    the stamp (`unverified`), but a copy of each is written to
    `<archive>/.pha/skills-backup/<stamp>/` first — "replace" must always be
    undoable by hand. `only` limits replacement to those archive-relative paths
    (a skill folder name also matches all its files), so one skill can be taken
    while another is kept.
    """
    archive_dir = Path(archive_dir)
    root = archive_dir / "skills"
    wanted = [w.strip().strip("/") for w in (only or []) if str(w).strip()]

    def selected(relative_path: str, state: str) -> bool:
        if state not in ("modified", "unverified"):
            return False
        if not wanted:
            return True
        return any(relative_path == w or relative_path.startswith(w + "/")
                   for w in wanted)

    bundled = bundled_skill_map()
    states = {s["path"]: s["state"] for s in skill_states(archive_dir)}
    # `current` and `kept` are different answers: "already up to date" is not
    # "we left your file alone because you edited it". A caller that reports
    # `kept` as "your edits" (pha update does) must not see the first.
    report: dict = {"created": [], "stamped": [], "updated": [], "replaced": [],
                    "current": [], "kept": [], "backup": None}
    backup_dir = None
    for relative_path, body in bundled.items():
        state = states.get(relative_path, "missing")
        target = root / relative_path
        if state == "missing":
            _write_atomic(target, stamp_skill(relative_path, body))
            report["created"].append(relative_path)
            continue
        if state == "current":
            report["current"].append(relative_path)
            continue
        if state in ("stamp", "update"):
            _write_atomic(target, stamp_skill(relative_path, body))
            report["stamped" if state == "stamp" else "updated"].append(relative_path)
            continue
        if replace and selected(relative_path, state):
            if backup_dir is None:
                backup_dir = _backup_root(archive_dir)
            saved = backup_dir / relative_path
            saved.parent.mkdir(parents=True, exist_ok=True)
            saved.write_bytes(target.read_bytes())
            _write_atomic(target, stamp_skill(relative_path, body))
            report["replaced"].append(relative_path)
            continue
        report["kept"].append(relative_path)
    report["backup"] = str(backup_dir) if backup_dir else None
    return report


def skill_update_summary(archive_dir: str | Path) -> dict:
    """One-glance answer for `pha update`/`pha status`: what needs deciding.

    {updates: n, modified: n, unverified: n, paths: [locally-changed paths]}
    """
    states = skill_states(archive_dir)
    pending = [s for s in states if s["state"] in ("modified", "unverified")]
    return {
        "updates": sum(1 for s in states if s["state"] == "update"),
        "missing": sum(1 for s in states if s["state"] == "missing"),
        "modified": sum(1 for s in states if s["state"] == "modified"),
        "unverified": sum(1 for s in states if s["state"] == "unverified"),
        "paths": [s["path"] for s in pending],
    }
