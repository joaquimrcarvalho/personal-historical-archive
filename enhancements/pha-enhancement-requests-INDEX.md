# pha enhancement requests - index

Last reviewed: 2026-12-03 (the archivist request and the job-start path bug were
added; older rows were not re-verified). Current release: pha 0.54.1.

This file is the map, not the detail: each row links to the full document.
Open includes anything not fully shipped. A partially implemented item stays
under Open and names what remains. Closed means the requested work is shipped
or otherwise resolved; the document remains for the record.

## Open

### Bugs

| Report | Status | Remaining |
|---|---|---|
| [pha-search-all-hides-notes-bug-report.md](pha-search-all-hides-notes-bug-report.md) | FIXED (0.56.4) | A default search (`--source all`) returns no notes once pages and records fill the limit; in `hybrid` mode that is any archive with at least `limit` embedded chunks. Introduced in 0.55.1. Fix: reserve the notes' places before cutting pages and records, and strengthen `tests/test_search_scope.py`. Workaround: `--source notes`. |
| [pha-job-start-drops-non-ascii-path-bug-report.md](pha-job-start-drops-non-ascii-path-bug-report.md) | OPEN (2026-12-03, 0.54.1) | `pha_job_start` drops a `path` that fails `/^[\w./ -]+$/` (any accent: `Guzmán`) and spawns the base command **unscoped**; with `--reprocess` that is a whole-dropbox scan. Fix: validate relative segments (Unicode allowed, reject `..`/absolute/leading `-`) and **throw** instead of running without `--path`. Workaround documented in `jesuit-archive/skills/archive-archivist/SKILL.md` and `AGENTS.md`. |
| [pha-archive-pointer-loss-bug-report.md](pha-archive-pointer-loss-bug-report.md) | PARTLY FIXED | D1/D2/D4: defaults still seeded before an archive check, silent project-root fallback, no machine-level pointer; dsh-pha should treat configured: false as no archive. |
| [pha-latin-not-translated-thinking-disabled-bug-report.md](pha-latin-not-translated-thinking-disabled-bug-report.md) | PHA SIDE FIXED | F3 config-declared page-range editors; F5 a language guard that warns when a promised translation did not happen. |
| [pha-orphaned-model-lock-wedges-every-job-bug-report.md](pha-orphaned-model-lock-wedges-every-job-bug-report.md) | PARTLY FIXED | F1 age rule for a live-looking pid; F3 heartbeat; F4 unlock / orphan reporting; F5 an honest holder message. |
| [pha-markdown-from-records-drops-shared-page-records-bug-report.md](pha-markdown-from-records-drops-shared-page-records-bug-report.md) | OPEN (found 2026-10-10, 0.42.0) | Records that share a page lose their markdown file (isolated `continue`), and same-page records can overwrite one another; measured 472/6 609 records (7.1 %) on jesuit-archive. Proposed: never drop a record, unique file names, count and report. |
| [pha-same-page-record-dedup-deletes-distinct-entries-bug-report.md](pha-same-page-record-dedup-deletes-distinct-entries-bug-report.md) | FIXED (round 2, working tree 2026-10-23) — pending the archive re-encode | Round 1 (identity comparison, page in the key) took the Schütte index from 76 to 182 records but pp. 339/340 stayed SHORT: the fuzzy same-page check still ran **within one extraction window**. Round 2 adds `_dedupe_window()` (the guard compares only against records stored BEFORE the window) and puts the identity fields in `_record_key` (a text-less index row gave every entry on one page the same key — found while writing the regression test). Four new tests in `tests/test_ingest.py`. Remaining: release it, then `pha encode --doc 18 --reprocess` for `index_entry` and `person` and re-run `audit-completeness.py --doc 18` (pp. 339/340 must reach 37 and 28). |
| [pha-library-slug-timezone-bug-report.md](pha-library-slug-timezone-bug-report.md) | FIXED — F1 + F2 + F4 (§9); duplicates consolidated 2026-10-11/12 | The folder name is stored (`documents.library_slug`), writes/reads resolve before using it, and `pha status`/`pha doctor` report a `done` document with no library folder. F3 (UTC) dropped as unnecessary. The six two-dated folders on jesuit-archive were consolidated (793 files moved into the canonical folder, remainder parked in `bin/`), and `pha prune --library-variants` removed 3 provably redundant bare aliases. Remaining: the `markdown-from-records` 0-file warning (§8, its own report) and the 16 refused folders that hold a real reading. |
| [pha-missing-transcription-variant-bug-report.md](pha-missing-transcription-variant-bug-report.md) | FIXED (working tree, unreleased) — 2026-11-13 | The same date-sibling bug, one variant deep: a `done` document kept its `edited-*` folder while the `transcription-*` variant was gone, `pha status` called it healthy (F4 tested "any folder"), and the Edit button's error advised `pha scan` (no-op) / `pha export` (which would overwrite an un-imported correction). Now `library_missing_documents()` reports reason `folder`/`transcription` (status + doctor), `pha open` names `pha export --doc N`, and export keeps un-imported page files (and their mtime) instead of overwriting them. Doc 67's 53 raw pages were restored from the DB on 2026-11-13. Remaining: release it; a git-level sweep can still delete the only transcription (nothing detects it before the fact). |

### Enhancements

| Request | Status | Summary and remaining work |
|---|---|---|
| [pha-archive-agents-md-enhancement-request.md](pha-archive-agents-md-enhancement-request.md) | IMPLEMENTED (unreleased) — 2026-12-26 | The `AGENTS.md` pha writes into every archive shrinks from 353 to about 100 lines and opens with the rules for answers, viewer links first. An owner's own rules move to `ARCHIVE-RULES.md`, which pha never touches, so local rules stop freezing the standard file. Also fixes a hard-coded signature and the non-existent `pha documents` in the template and search skill. Includes the full proposed texts for the standard file and jesuit-archive. Remaining: release bump. |
| [pha-bench-historical-metrics-enhancement-request.md](pha-bench-historical-metrics-enhancement-request.md) | PARTLY IMPLEMENTED — WER (F1) 2026-12-26; rest proposed (2026-12-19, 0.56.2) | `pha bench score` gets optional columns taken from the historical-OCR literature (Levchenko 2025; Angleraud 2026; Greif 2025; Chen 2026; CHURRO): **WER**, strict/CI CER + **CaseER**, **HCPR/AIR** from a per-corpus grapheme inventory, **S/D/I edit breakdown** (+ substitution classes), **entry-sequence LCS F1** / omitted-inserted entries, **`--repeat N` stability** (CV), per-reader prompt/context variants and multi-page context (`OCR+PAGE1`/`PAGEN`), OCR-engine baseline readers, cost/time per reading, contamination note. Also fixes `extract_transcription` cutting at `^## ` inside a fence (1577 510v read as empty → 7/8). |
| [pha-archivist-role-enhancement-request.md](pha-archivist-role-enhancement-request.md) | DRAFT — package ready, not merged | A bundled `archive-archivist` skill plus an opt-in request queue in `notes/archivist/`: read freely, write only through the archivist. Includes the queue helper, the request template, the conditional `AGENTS.md` rule, queue tests and a validated upstream package (12/12 wiring, 10/10 archive-skill test, 16/16 update test). Phase 1 is ready to merge; Phase 2 proposes `pha archivist init/list/report`. |
| [pha-view-navigation-enhancement-request.md](pha-view-navigation-enhancement-request.md) | IMPLEMENTED (unreleased) | The left pane is a collapsible collection tree: aggregate counts per branch, a one-document folder shown as its document, a list filter over names/paths/`#N`, auto-reveal of the open document, and the same disclosure for notes/rules/inbox sections. Expansion is remembered per session. Remaining: release it. |
| [pha-post-filter-replay-enhancement-request.md](pha-post-filter-replay-enhancement-request.md) | Draft | Replay post filters without re-running the model; procedure proved by hand. |
| [pha-notes-search-enhancement-request.md](pha-notes-search-enhancement-request.md) | IMPLEMENTED (unreleased) | The notes are indexed (`notes`/`notes_fts`) and searched: `--source pages/records/notes/all`, `pha notes`, `pha_search(source=...)`, and the search skill offers them as memory. See §7 for what shipped vs the draft. |
| [pha-encoder-tools-enhancement-request.md](pha-encoder-tools-enhancement-request.md) | PARTLY IMPLEMENTED | The markdown-from-records artifact filter shipped; the structure prescan is still open. |
| [pha-handoff-enhancement-request.md](pha-handoff-enhancement-request.md) | SHIPPED (0.29.0) - follow-on open | Two-machine hand-over works; the section 12 render gap remains: an unscanned hand-out can come home with no page images. |
| [pha-stage-extends-enhancement-request.md](pha-stage-extends-enhancement-request.md) | Draft | Compose prompt files with extends (base plus delta). |
| [pha-skills-zotero-backlinks-enhancement-request.md](pha-skills-zotero-backlinks-enhancement-request.md) | IMPLEMENTED in this change (unreleased) | The bundled `pha-zotero-bibliography` skill gains the two-way backlinks (`record_id` = Zotero item key; `pha-doc`/`pha-slug`/`pha-path` in the item's `extra`; a `linked_url` child for the viewer), the local-API write-authorization flow it never had, and the two traps (document page number, never a `library/` path). §8.1 resolved: the archive-local `zotero-export/` staging text is stale — the local API's attachment `/file` redirect gives the PDF's path directly, so Route A now imports the file and the RDF export is explicitly the fallback. |
| [pha-relocate-archive-enhancement-request.md](pha-relocate-archive-enhancement-request.md) | Draft — decisions recorded 2026-10-23 | **Moving an archive breaks it silently.** `documents.path` holds an absolute path and is the key a scan matches on, so a copied archive at a new root makes every document look new: the next scan re-extracts all of it (and duplicates the rows) and reports success. Measured on 0.46.5. Proposed: **`pha archive-relocate NEW`** — preflight (no job holding a model-server lock), WAL checkpoint + DB backup, one transaction rebasing `documents.path` plus, by default (`--paths all`), `notes.path` and `document_bibliography.sidecar_path`; `--global` writes the per-user pointer, `--no-pointer` skips it; report paths missing on disk. Detection: `pha status` warns, and `pha scan`/`pha edit`/`pha encode` **warn and hold** (stop before any work, `--ignore-moved` overrides), naming the command. **Phase 2 (proposed, §13):** make `documents.rel_path` (POSIX, dropbox-relative — the value already stored as `dir_path`+`filename` and used by hand-off) the identity, backfilled from `path`, with a partial unique index and "write both, read `rel_path` first" for downgrade safety; then a move needs only the pointer change and `archive-relocate` becomes a repair tool. |
| [pha-single-page-encode-enhancement-request.md](pha-single-page-encode-enhancement-request.md) | IMPLEMENTED (working tree, unreleased) — 2026-11-21 | **`pha encode` now freezes a record for one page.** `pha encode --doc D --page P [--encoder R] [--model M] [--replace] [--dry-run] [--no-pin] [--unpin]`: one page, no entry detection, records pinned (`records.pinned_at` + `encoder_model`), a page with no record pins nothing, and a bulk `encode`/`--reprocess` keeps pinned rows and drops a re-derived duplicate of the same `(kind, number, series)`. Page mode takes the encoder's model-server lock; `pha records`/`pha status` show pins; `pha test --encoder` keeps the sidecar's model binding. `--page` already reached `pha_job_start encode` unchanged. Found through Documenta Indica vol. VII doc. 22 (printed p. 115 = PDF 195), whose number survives only in the running head. §11 of the report records five review corrections (raw-text fallback, no lock on bulk encode, no record embedding by `encode`, bulk duplicate suppression, `series` in the identity). **Remaining:** run acceptance §6 on `jesuit-archive` (doc 78, p. 195 — `documents` records 132 → 133) and release. |

### Proposals

| Proposal | Status | Summary |
|---|---|---|
| [SEARCH_WEB_SPEC.md](../SEARCH_WEB_SPEC.md) | For decision | Read-only search web mirror and UI. |
| [WEB_INTERFACE_PLAN.md](../WEB_INTERFACE_PLAN.md) | For decision | Web interface plan. |
| [VSCODE_EXTENSION_SPEC.md](../VSCODE_EXTENSION_SPEC.md) | For decision | VS Code extension spec. |
| [VLM_BENCHMARK_PLAN.md](../VLM_BENCHMARK_PLAN.md) and [VLM_BENCHMARK_INFRA_PLAN.md](../VLM_BENCHMARK_INFRA_PLAN.md) | Proposal, not implemented | Separate repository benchmark plan. |

## Closed

### Bugs

| Report | Status |
|---|---|
| [pha-duplicate-edited-variants-bug-report.md](pha-duplicate-edited-variants-bug-report.md) | FIXED |
| [pha-edit-staleness-trim-mismatch-bug-report.md](pha-edit-staleness-trim-mismatch-bug-report.md) | FIXED in 0.37.1 |
| [pha-embed-loss-bug-report.md](pha-embed-loss-bug-report.md) | FIXED |
| [pha-encoder-truncated-answer-loses-a-window-bug-report.md](pha-encoder-truncated-answer-loses-a-window-bug-report.md) | FIXED in 0.40.0 and 0.40.1 |
| [pha-filter-signature-mismatch-bug-report.md](pha-filter-signature-mismatch-bug-report.md) | FIXED |
| [pha-installed-wheel-missing-schema-bug-report.md](pha-installed-wheel-missing-schema-bug-report.md) | FIXED |
| [pha-markdown-from-records-page-contract-bug-report.md](pha-markdown-from-records-page-contract-bug-report.md) | FIXED |
| [pha-reindex-doc-flag-does-not-accumulate-bug-report.md](pha-reindex-doc-flag-does-not-accumulate-bug-report.md) | FIXED in 0.40.2 |
| [pha-reindex-skips-non-done-documents-bug-report.md](pha-reindex-skips-non-done-documents-bug-report.md) | FIXED |
| [pha-request-stall-timeout-bug-report.md](pha-request-stall-timeout-bug-report.md) | FIXED |
| [pha-review-scope-bug-report.md](pha-review-scope-bug-report.md) | FIXED |

### Enhancements

| Request | Status |
|---|---|
| [pha-record-search-enhancement-request.md](pha-record-search-enhancement-request.md) | Phase 1-3 committed and released (keyword, semantic and fielded record search) |
| [pha-encoder-structure-register-enhancement-request.md](pha-encoder-structure-register-enhancement-request.md) | Implemented and released in 0.42.0 |
| [pha-whats-new-enhancement-request.md](pha-whats-new-enhancement-request.md) | SHIPPED in 0.43.0 (packaged CHANGELOG.json, `pha whatsnew`, generator and update integration) |
| [pha-filters-enhancement-request.md](pha-filters-enhancement-request.md) | SHIPPED: stage filters plus the markdown-from-records artifact filter |
| [pha-per-server-model-lock-enhancement-request.md](pha-per-server-model-lock-enhancement-request.md) | SHIPPED in 0.28.0 |
| [pha-stable-page-addresses-enhancement-request.md](pha-stable-page-addresses-enhancement-request.md) | SHIPPED |
| [pha-page-navigation-enhancement-request.md](pha-page-navigation-enhancement-request.md) | SHIPPED |
| [pha-serve-page-text-enhancement-request.md](pha-serve-page-text-enhancement-request.md) | IMPLEMENTED (2026-10-21) | The served page viewer shows the render plus raw transcription and the effective edited reading when available; optional page JSON deferred. |
| [pha-single-page-rescan-enhancement-request.md](pha-single-page-rescan-enhancement-request.md) | IMPLEMENTED (0.33.0+) |
| [pha-handoff-transport-enhancement-request.md](pha-handoff-transport-enhancement-request.md) | IMPLEMENTED (2026-09-26) |
| [pha-handover-editing-workflow-enhancement-request.md](pha-handover-editing-workflow-enhancement-request.md) | ALL SIX GAPS FIXED |
| [pha-model-response-resilience-enhancement-request.md](pha-model-response-resilience-enhancement-request.md) | IMPLEMENTED |
| per-page edit override (the edit-stage twin of the single-page re-scan) | IMPLEMENTED (2026-09-22); see AGENTS.md and README.md |

### Proposals

No closed proposals yet.

## Notes

- `dot-writing-dir-review.md` is a process review, not a feature request; it is
  not part of the open/closed status table.
- Stable IDs and long per-item verification notes were removed from this index;
  the linked document is the source of detail. The git history keeps the long
  table if a specific old note is needed.
- The previous rules are kept: a partially implemented item stays under Open;
  a released item moves to Closed.
