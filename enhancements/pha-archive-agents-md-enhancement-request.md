# Enhancement request — a shorter archive `AGENTS.md`, with the owner's rules in their own file

**Status:** **IMPLEMENTED (unreleased, 2026-12-26)** — the standard template,
search skill and tests are changed; jesuit-archive carries the standard
`AGENTS.md` with its own `ARCHIVE-RULES.md`. A release bump is still needed to
reach installed machines.
**Date:** 2026-12-25. **Written against:** pha 0.56.4 (`abffab0`).
**Found on:** jesuit-archive, while reviewing why answers about the archive did
not carry viewer links.

**One line.** Cut the `AGENTS.md` that pha writes into every archive from 353
lines to about 100, put the rules for answering first, and move an owner's own
rules to `ARCHIVE-RULES.md`, so that local rules no longer stop pha from
updating the standard file.

Two files change: the **standard file** (`ARCHIVE_AGENTS_MD` in
`src/personal_historical_archive/archive_init.py`) and the **Jesuit archive's
own copy**, which has grown to 701 lines. The full proposed texts are in
appendices A and B.

> This repository is public. Appendix B therefore leaves out or generalises a
> few local details of the Jesuit archive, marked `<…>`. They are filled in
> when the file is written in the archive.

## 1. Problem

### 1.1 The most important rule is hard to find

The owner needs a viewer link on every document an answer cites. In both files
the links appear only under "Writing a note in `notes/`" (line 416 of the Jesuit
copy, whose hard rule is at line 433). Nothing asks for them in an answer. The
search skill, `skills/pha-search-context/SKILL.md` step 4, asks only for
`(document #<id>, p.<page_no>, variant)`. An agent that follows the skill
exactly gives no link.

### 1.2 A local rule freezes the whole file

`_should_refresh()` updates a stamped file only while its hash still matches, so
one added line ends the updates. That protects the owner's text, but there is no
other place offered for local rules. The Jesuit copy is customised and lacks
later additions to the standard file, including the instruction to index a note
after writing it and the skill index.

### 1.3 Errors in the standard file

- **It signs for the wrong person.** Every archive is told to end GitHub posts
  with "on behalf of Joaquim Carvalho", whoever owns the archive.
- **It names a command that does not exist.** `pha documents` is not a `pha`
  subcommand (`invalid choice: 'documents'`). The template uses it once and the
  search skill five times. `pha status` lists the documents, and MCP has
  `pha_list_documents`.
- **It contradicts itself on locks.** One section says one job per
  model-server; the re-scan section says a "single-local-model rule" applies to
  the whole machine. The first is right.
- **It omits rules the repository's own `AGENTS.md` treats as essential:**
  `pha rm`/`pha mv` instead of the shell's, and never writing an API key into a
  file.

### 1.4 Errors in the Jesuit copy

- It sends every change through the archivist, then gives the commands for
  making the changes directly, with no reference back to that rule.
- It says both that pha refreshes `skills/` and that pha never overwrites it.
  In fact, untouched files are refreshed by `pha update` or `pha skills update`,
  and edited ones are kept.
- It tells every session to read `notes/archive-todo-list.md`, now 5,344 lines.
- Procedures fill most of it, and several repeat a skill: the Latin repair, the
  hand-over and the re-scan sections.

### 1.5 Sessions may not load the file at all

A session started in this checkout loads the checkout's `AGENTS.md`. Its section
"Working in an archive" mentions that the archive has its own file but does not
say to open it.

## 2. Requirements

- **R1** The standard file opens with the rules for every answer, and the first
  is the viewer link, in chat answers as well as notes.
- **R2** It holds rules and pointers only. Procedures live in the skills,
  installation in `README.md`.
- **R3** An owner's rules live in `ARCHIVE-RULES.md`, which pha never writes,
  refreshes or deletes. The standard file says to read it and that it wins.
- **R4** A customised `AGENTS.md` is still never overwritten.
- **R5** The search skill asks for the link too, and no shipped text names
  `pha documents`.
- **R6** Nothing is lost: each removed passage has a named new home (§3.3, §4.2).

## 3. Proposed change 1 — the standard file

### 3.1 New structure

Appendix A, 103 lines:

1. Rules for every answer
2. Who you are talking to
3. Searching
4. Changing the archive
5. Which skill to read (a table, one line per bundled skill)
6. Where things are

### 3.2 Added

- Viewer links in every answer.
- Short names in each language the sources use, before longer phrases. In recent
  work on jesuit-archive these found more than long Latin queries.
- `pha rm`/`pha mv`, API keys, and asking before a paid or large job.
- The pointer to `ARCHIVE-RULES.md`.

The separate notes search stays even though 0.56.4 fixed the hidden notes
([report](pha-search-all-hides-notes-bug-report.md)): notes are still capped at a
quarter of a default search.

### 3.3 Removed, and where it goes

| Section today | New home |
|---|---|
| Installing and locating pha | `README.md` (already there) and `pha-location.md` |
| Installing an OCR engine | move to `ARCHIVE_README_MD`; `pha doctor` already gives the advice |
| Re-running a document | `skills/pha-document-operations/SKILL.md` (already there) |
| Benchmark corpora | `skills/palaeographers-compare/SKILL.md` and `README.md` (already there) |
| Long skill descriptions | each skill's own front matter; the table keeps one line |
| Note format | `notes/README.md` (already there) |
| Signing GitHub posts | dropped; this checkout's `AGENTS.md` keeps the rule for work on pha |

### 3.4 Related edits

- **Search skill:** step 4 and the checklist ask for the link printed by
  `pha cite`, and the opening advice puts short names first. Replace
  `pha documents` with `pha status`. Change both `skills/` and the embedded
  copy in `archive_skills.py`, which also uses the name in its skills README.
- **This checkout's `AGENTS.md`**, "Working in an archive", gains:

  > Before answering a question about an archive or working on it, open
  > `<archive>/AGENTS.md`, and `ARCHIVE-RULES.md` beside it if there is one.
  > `pha info` prints the archive's path. They are not loaded automatically
  > from this checkout.

## 4. Proposed change 2 — the Jesuit archive

### 4.1 Result

The archive goes back to the standard `AGENTS.md`, which pha then keeps up to
date, and gains `ARCHIVE-RULES.md` (appendix B) with only what is specific to
it: the archivist, collections on hold, availability checks, the Latin routine,
its extra skills, and how the owner likes answers argued.

### 4.2 What has to move first

| Passage in today's file | New home |
|---|---|
| Union catalogue search: endpoint, token, parameters, library codes | the archive's library-catalogue skill |
| Zotero: API only, the stale database, how to correct a record | `skills/pha-zotero-bibliography/SKILL.md` |
| `zotero-export/` → `inbox/` route | the same skill, reconciled with its own advice on staging folders |
| OCR installation | the archive's `README.md`, through §3.3 |
| Auditing Latin before running an encoder | `skills/latin-to-english-two-pass/SKILL.md`, which should also stop calling `AGENTS.md` the canonical text |
| `pha status` "stalled?" is unreliable | `skills/pha-document-operations/SKILL.md` |

The embedder and `pha_job_start` warnings are already in the
`archive-archivist` skill, and the hand-over traps in `pha-handoff`.

`pha-zotero-bibliography` and `pha-document-operations` are bundled with pha.
Make those edits here where they apply to every archive; editing the archive's
copy would freeze it, the same problem as §1.2.

The `archive-archivist` skill lists `pha notes index` among forbidden commands,
while the search skill requires it after writing a note. Appendix B allows it;
the archivist skill should say the same.

### 4.3 Order of work

1. Release change 1 and update pha on the archive's machine.
2. Move the passages in §4.2.
3. Write `ARCHIVE-RULES.md`.
4. Commit the current `AGENTS.md` in the archive's git history. It has
   uncommitted edits today.
5. Replace `AGENTS.md` with the standard file: with the old one moved aside, the
   next `pha` run creates it. Check that it opens with the
   `pha-docs-template` marker.

Steps 2 to 5 change the archive and need the owner's go-ahead.

## 5. Tests

The proposed text was tried in a scratch copy against
`tests/test_archive_docs_refresh.py`, `tests/test_location.py` and
`tests/test_archive_init.py`. Four tests check wording that would move or go:

| Test | Change |
|---|---|
| `test_archive_docs_tell_agents_the_user_is_a_historian` | match the new wording of the permission rule |
| `test_archive_agents_md_carries_the_ocr_install_advice` | look in `ARCHIVE_README_MD` |
| `test_archive_agents_md_tells_agents_to_sign_github_output` | replace: no person's name in the standard file |
| `test_init_archive_creates_structure` | expect the install commands in `README.md` only |

New tests:

- The viewer link is in the first section of `ARCHIVE_AGENTS_MD`.
- `ARCHIVE-RULES.md` is named there, and a refresh leaves an existing one
  byte-identical. `pha init-archive` does not create one.
- Every `pha <command>` in the archive docs and bundled skills is a real
  subcommand. This would have caught `pha documents`.
- Every bundled skill has a row in the table.

## 6. Compatibility

- **Untouched `AGENTS.md`:** replaced by the new text on the first run after the
  update, as today.
- **Customised `AGENTS.md`:** kept. Its owner can move their rules to
  `ARCHIVE-RULES.md` when they like.
- **A copy without the marker line** that still begins with the standard heading
  is treated as an old generated file and overwritten. Anyone shortening a
  customised file by hand must keep its first line.
- No database, model or pipeline change. The shipped text changes, so it needs a
  version bump to reach installed machines.

## 7. Relation to the archivist request

[pha-archivist-role-enhancement-request.md](pha-archivist-role-enhancement-request.md)
proposes a conditional archivist rule in the same template (its R4). With this
change, that rule could live in the `ARCHIVE-RULES.md` of archives that adopt the
role, and the standard file would need no condition.

## 8. Decisions

Settled by the owner on 2026-12-25:

1. The file is called `ARCHIVE-RULES.md`.
2. `pha init-archive` does not create it. The standard file explains it, and the
   owner or an agent adds it when there is a first rule to record.

## Appendix A — proposed standard `AGENTS.md`

~~~~markdown
# This directory is a pha archive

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
~~~~

## Appendix B — proposed `ARCHIVE-RULES.md` for the Jesuit archive

~~~~markdown
# Rules for this archive

The owner's own rules for this archive of Jesuit sources. They add to
`AGENTS.md` and win where the two differ. pha never changes this file.

## Answers

- Weigh assumptions, evidence, alternatives and implications (the Paul–Elder
  framework). Prefer accuracy to agreement.
- The sources are mostly in Latin, Portuguese, Spanish, French and Italian.
  Search a name in each form.
- Before saying a work is unavailable, check in order: Zotero, the local copy,
  `<the university library>`, `<the union catalogue>`. The procedure is in
  `skills/<library-catalogue skill>/SKILL.md`.

## Changes go through the archivist

Reading is free. Do not run `pha scan`, `edit`, `encode`, `review`,
`reindex`, `test`, `rm`, `mv`, `prune`, `handoff out`, `handoff fetch` or
`inbox --move` on your own initiative. File a request in
`notes/archivist/requests/`, as `skills/archive-archivist/SKILL.md` explains.
Run one yourself only if the owner explicitly says to do it here; that skill says
what to check and record.

Exception: always index a note you wrote, with `pha notes index <name>`.

Whoever carries out a change:

- Check `pgrep -fl pha` first. A `pha test` started during a scan is skipped but
  still reports success.
- Propose the reading route (palaeographer, editor, model) and any paid bulk
  pass, then wait for the owner's clear yes.
- Never trust an editor's claim that Latin was translated. Audit the text with
  `skills/latin-to-english-two-pass/SKILL.md`, and do so before encoding.
- In Zotero, use the local API. Never read `zotero.sqlite`: it can be stale.

## On hold

- `<two Chinese gazetteers>`, because of the cost of vision models. Do not scan
  them until a local model can read them or the owner lifts the hold
  (2026-12-25).

## Backlog

`notes/archive-todo-list.md` lists known quality problems. It is very long:
search it for your document or collection instead of reading it all.

## Extra skills in this archive

| Task | Skill in `skills/` |
|---|---|
| Request any change, report a defect | `archive-archivist` |
| Run a long pass on another machine | `pha-handoff` |
| Latin pages left untranslated | `latin-to-english-two-pass` |
| Is a book in a nearby library? | `<library-catalogue skill>` |
| Find or cite an MHSI volume | `mhsi-volume-locator` |
| Arquivo de Macau holdings | `arquivo-historico-macau` |
| Identify a place in Dehergne or Pfister | `pha-place-identification` |
| Resolve a Chinese place name | `tgaz-place-identification` |
~~~~

## 9. Implementation (2026-12-26)

The standard template is Appendix A; the OCR advice moved to `ARCHIVE_README_MD`;
the checkout's `AGENTS.md` points at `<archive>/AGENTS.md` and
`ARCHIVE-RULES.md`; the search skill and both embedded copies (`skills/` and
`archive_skills.py`) ask for the viewer link and no longer name `pha documents`;
the tests named in §5 were updated and the four new checks added.

jesuit-archive was migrated in the §4.3 order: its previous `AGENTS.md` was
committed first (`3463a349c1`), then replaced by the stamped standard file.
`ARCHIVE-RULES.md` holds the owner's rules; the passages of §4.2 now live in
`mpu-library-catalogue`, `pha-zotero-bibliography`, `pha-document-operations`,
`latin-to-english-two-pass` and `archive-archivist`, and the bundled skill
updates were applied.

Two things are deliberately not in this change:

- Appendix B's "On hold" bullet was left out of `ARCHIVE-RULES.md`: no archive
  record states that hold or its date. Add it when the owner confirms the two
  gazetteers.
- The release version is not bumped yet.
