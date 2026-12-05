# Enhancement request — an `archive-archivist` skill and an opt-in request queue

**Status:** **DRAFT (2026-12-03)** — the implementation package is ready in
`jesuit-archive` and validated against pha 0.54.1; not merged.
**Date:** 2026-12-03. **Found on:** jesuit-archive (309 documents, 305 `done`,
4 `processing`; 149 641 pages; 498 723 chunks).

**One line.** Archive-changing operations are spread across independent agent
sessions with no shared channel; this adds a bundled `archive-archivist` skill
and an opt-in, file-based request queue so one archivist role owns the model
locks, the budget, the variants and the registers — while reading and searching
stay free for everyone.

> **Where the package lives.** The skill, the queue helper and the upstreaming
> kit are in the archive at `/Users/jrc/jesuit-archive`, not in this repository.
> The links below are machine-local `file://` links so they open from this
> checkout; the upstream merge itself is described in §4 and §5.

## 1. Problem

### 1.1 Independent sessions mutate the same archive

Several sessions work on one archive at the same time. Each can run
`pha scan`/`edit`/`encode`, move the inbox, remove a document or change a
collection's route. The failures are not hypothetical:

- **Locks.** `pha scan`, `pha edit` and `pha test` take the same model-server
  lock. A second pass started beside a running one is *skipped* with exit 0,
  or waits, or fails — never loudly enough to notice.
- **Variants.** Changing an editor's name, or passing `--editor`, writes a
  second `edited-…` variant and splits a volume. A re-scan can overwrite a
  human correction.
- **Money.** A bulk pass spends the owner's model credit. The owner chooses the
  reading route for a collection; an agent that guesses one to avoid blocking
  produces a plausible-looking bad transcription of a reference work.
- **Duplicated work.** While this request was being written, a
  `pha reindex --source pages --doc 284 … 303` was already running in another
  process (observed 2026-12-03 07:45). Nothing on disk said so; the next
  session would have started a second pass.

### 1.2 The registers drift

The archive has four operational registers, and they disagree because no one
role owns them:

| Register | Measured | Documents |
|---|---|---|
| Inventory (`notes/arquivo-inventario.md`) | 2026-10-19/20 | 143 |
| Status note (Obsidian) | 2026-11-01 | 206 |
| Acquisitions (Obsidian) | 2026-11-29 | 304 |
| `pha status` | 2026-12-03 | **309** |

The quality backlog is the only one that stays close to current, and it is a
backlog, not an inventory. A work that enters the archive can be absent from
every register for weeks.

### 1.3 There is no durable cross-session channel

In DSH, `send_message` addresses agents in the caller's own subagent tree;
independent sessions have no shared bus. A chat instruction dies with the
session, and a subagent is not a shared service. The only channel that survives
a closed session, a reboot and a model swap is the filesystem.

## 2. Requirements

- **R1** A bundled skill, `archive-archivist`, states the boundary: read and
  search freely; **change** the archive only through the archivist.
- **R2** Requests live in `notes/archivist/requests/`, one file per request,
  with a type, a status, evidence and a reply written by the archivist.
- **R3** A helper creates, lists, reports and validates requests; standard
  library only; it creates the queue directories on first use and falls back to
  the template shipped with the skill.
- **R4** An `AGENTS.md` rule points sessions at the skill. It is **opt-in by
  the presence of `notes/archivist/`**, so the distribution does not impose the
  role on archives that do not want it.
- **R5** Tests cover the queue, the embedded-skill byte equality and the
  existing skill update/replace behaviour.
- **R6** No change to research-note indexing: the queue subfolder must stay out
  of `pha search`.
- **R7** No schema change, no model call, no migration; new files only.
- **R8** A documented path for an archive whose `AGENTS.md` is already
  customized (it will not get the rule from the template refresh).

## 3. Design

### 3.1 The one rule

**Read freely. Write only through the archivist.**

A session may run `pha status`, `documents`, `bib`, `page`, `cite`, `search`,
`records`, `pending`, `config`, `doctor`, `inbox` (list), `handoff status`,
`notes list/show`, `bench list/status`, and may read any file under `notes/`,
`skills/`, `dropbox/` and `library/`. It may not run `pha scan`, `edit`,
`encode`, `review`, `reindex`, `inbox --move`, `rm`, `mv`, `prune`, `test`,
`filter`, `notes index`, `bench run`, or `handoff out/fetch`.

### 3.2 Request types and statuses

| `type` | use |
|---|---|
| `ingestion` | put a source in and run the pipeline |
| `acquisition` | a work the archive lacks, with edition and where to get it |
| `status` | an answer only the archivist can give |
| `qa` | a defect in what is already there |
| `decision` | a choice the owner must make, with options and costs |
| `other` | anything that does not fit |

`new → triaged → accepted → in-progress → done` (or `declined`, `blocked`,
`duplicate`). Only the archivist changes the status and writes under
`## Archivist reply`. Requests are never deleted: they are the audit trail.

### 3.3 One file per request

A single ledger file is simpler to read but creates write contention and grows
into hundreds of kilobytes (as `archive-todo-list.md` already has). One file per
request lets two sessions file at once without clobbering each other, and the
directory is a ready-made queue.

### 3.4 Why `notes/archivist/` and not a top-level note

`note_files()` in `src/personal_historical_archive/notes.py` globs only
`notes/*.md` — deliberately non-recursive, because `notes/` also holds tool
state in subfolders. A subfolder is therefore invisible to `pha search`: the
queue does not pollute historical answers, but it is visible in Obsidian and in
the filesystem. If that glob ever becomes recursive, add an explicit exclusion
and a regression test.

### 3.5 Template fallback

The script prefers `<archive>/notes/archivist/_template.md` and falls back to
the copy shipped in the skill (`templates/request.md`). That makes the skill
self-contained: an archive needs no scaffold to file its first request.

### 3.6 The per-archive charter is not shipped

The skill is generic. The charter (`notes/arquivista.md`) names one archive's
registers, priorities and decisions; every archive writes its own. The skill
says “read the archive's charter if it has one”.

## 4. Upstream integration

The pha package has three constraints that shape the merge:

1. **Skills are embedded, not read from the repo.** `archive_skills.py` carries
   every file as a Python string; the repo's `skills/` is the authored copy.
   `tests/test_archive_skills.py` asserts byte equality. A new skill needs
   **both copies**, the `SKILLS` / `SKILL_FILES` entries, and the embedded
   `SKILLS_README_MD`.
2. **`AGENTS.md` is a hashed template.** A pristine file refreshes on update; a
   customized one is kept. The rule reaches new and pristine archives, not an
   archive whose `AGENTS.md` was already edited.
3. **`notes/` indexing is non-recursive.** The queue subfolder is invisible to
   search; keep it that way.

| Change | File |
|---|---|
| Authored skill | `skills/archive-archivist/SKILL.md` |
| Queue helper | `skills/archive-archivist/scripts/archivist_queue.py` |
| Request template | `skills/archive-archivist/templates/request.md` |
| README bullet | `skills/README.md` and `SKILLS_README_MD` |
| Embedded constants + registrations | `src/personal_historical_archive/archive_skills.py` |
| AGENTS rule | `ARCHIVE_AGENTS_MD` in `src/personal_historical_archive/archive_init.py` |
| Queue tests | `tests/test_archivist_queue.py` |

The exact merge checklist, the raw-string-safe constant generator and a
read-only wiring verifier are in the package (see §5).

**Phase 2 (proposed, not in this package):** a `pha archivist init/list/report`
CLI, with the queue logic moved into `personal_historical_archive/archivist.py`
and the skill script reduced to a thin wrapper; `pha archivist init` would
create the queue, seed a charter skeleton and offer to insert the AGENTS rule
for customized archives.

## 5. The implementation package

All links are machine-local; the package is in the archive.

| Artifact | Path | What it is |
|---|---|---|
| Skill | [skills/archive-archivist/SKILL.md](file:///Users/jrc/jesuit-archive/skills/archive-archivist/SKILL.md) | the protocol, the request types, the “never yours to do” list |
| Queue helper | [scripts/archivist_queue.py](file:///Users/jrc/jesuit-archive/skills/archive-archivist/scripts/archivist_queue.py) | `new`, `list`, `report`, `validate`, `next-id` |
| Request template | [templates/request.md](file:///Users/jrc/jesuit-archive/skills/archive-archivist/templates/request.md) | the file a session copies or the script fills |
| Upstreaming map | [local-tools/archivist-upstream/README.md](file:///Users/jrc/jesuit-archive/local-tools/archivist-upstream/README.md) | the full path: constraints, decisions, phases, merge checklist |
| PR description | [PR.md](file:///Users/jrc/jesuit-archive/local-tools/archivist-upstream/PR.md) | ready to paste into the pull request |
| AGENTS block | [AGENTS-block.md](file:///Users/jrc/jesuit-archive/local-tools/archivist-upstream/AGENTS-block.md) | the exact text, f-string-safe, both variants |
| Skills README entry | [skills-README-entry.md](file:///Users/jrc/jesuit-archive/local-tools/archivist-upstream/skills-README-entry.md) | the bullet and the lead-in change |
| Constant generator | [generate_embedding.py](file:///Users/jrc/jesuit-archive/local-tools/archivist-upstream/generate_embedding.py) | emits the `_SKILL_ARCHIVE_ARCHIVIST*` constants and tuple entries |
| Archive installer | [install_archive.py](file:///Users/jrc/jesuit-archive/local-tools/archivist-upstream/install_archive.py) | replicates the setup in another archive before upstream lands |
| Wiring verifier | [verify_upstream.py](file:///Users/jrc/jesuit-archive/local-tools/archivist-upstream/verify_upstream.py) | AST-checks the embedded copies against the authored files |
| Queue tests | [tests/test_archivist_queue.py](file:///Users/jrc/jesuit-archive/local-tools/archivist-upstream/tests/test_archivist_queue.py) | creation, increment, validation, fallback, report |
| Per-archive charter | [notes/arquivista.md](file:///Users/jrc/jesuit-archive/notes/arquivista.md) | the local operating model: registers, decision rights, triage |
| Queue manual | [notes/archivist/README.md](file:///Users/jrc/jesuit-archive/notes/archivist/README.md) | the queue's lifecycle in the archive |

## 6. Validation

Validated 2026-12-03 against the 0.54.1 checkout by simulating the full merge
in a temporary copy (patched `archive_skills.py` and `archive_init.py`, copied
the skill and README, ran the real tests):

| Check | Result |
|---|---|
| `verify_upstream.py` wiring | **12/12** |
| `tests/test_archive_skills.py` | **10/10** |
| `tests/test_skill_updates.py` | **16/16** |
| `tests/test_archivist_queue.py` | **8/8** |

The simulation also caught a packaging bug that a source review would miss: a
stray `__pycache__` in the skill folder made the byte test crash with
`UnicodeDecodeError` because the test reads *every* file as UTF-8. The merge
checklist now says to strip `__pycache__`, `*.pyc` and `.DS_Store` before
copying.

## 7. Compatibility and rollout

- **New files only.** Existing archives get the skill on `pha update` /
  `pha skills update`; nothing is overwritten. No migration, no schema change,
  no model call.
- **Pristine `AGENTS.md`** refreshes with the rule. **Customized `AGENTS.md`**
  is kept, so the rule does not land there automatically. That is the documented
  gap; `pha archivist init` (Phase 2) or the installer's `--agents` closes it.
- **`notes/archivist/`** is not indexed; research search is unaffected.
- **Adoption is one command:** the first `archivist_queue.py new` creates the
  queue, or a future `pha archivist init` does it deliberately.

## 8. Open decisions for the maintainer

1. **Opt-in by presence or default-on?** This request recommends opt-in: the
   skill ships everywhere, the AGENTS rule activates only when
   `notes/archivist/` exists. Default-on gives every archive coordination from
   day one, at the cost of ceremony and an ownership role nobody asked for.
2. **Phase 2 CLI now or after adoption?** Recommendation: after; the skill
   script is enough to prove the workflow.
3. **Charter language.** The local charter is Portuguese; the skill is English.
   A shipped charter template should probably be English with the registers
   left as placeholders.
4. **Queue retention.** Requests are never deleted. A future
   `pha archivist archive --before YYYY-MM-DD` can move closed requests to
   `notes/archivist/archive/` without touching the audit trail.

## 9. References

- The protocol: [SKILL.md](file:///Users/jrc/jesuit-archive/skills/archive-archivist/SKILL.md).
- The upstreaming map: [local-tools/archivist-upstream/README.md](file:///Users/jrc/jesuit-archive/local-tools/archivist-upstream/README.md).
- The PR body: [PR.md](file:///Users/jrc/jesuit-archive/local-tools/archivist-upstream/PR.md).
- The local charter: [notes/arquivista.md](file:///Users/jrc/jesuit-archive/notes/arquivista.md).
- The queue manual: [notes/archivist/README.md](file:///Users/jrc/jesuit-archive/notes/archivist/README.md).
