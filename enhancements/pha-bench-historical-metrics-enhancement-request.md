# Enhancement request — historical-OCR metrics and repeated-run stability for `pha bench`

**Status:** PARTLY IMPLEMENTED — WER (F1) is implemented (2026-12-26); the
corpus-owned prompt (F6's first part) is implemented (2026-12-27); the rest
is still proposed.
**Written against:** pha 0.56.2.
**Relates to:** `src/personal_historical_archive/bench.py` (`norm_diplomatic`,
`norm_modern`, `cer`, `name_tokens`, `score_page`, `score_corpus`,
`extract_transcription`), `skills/palaeographers-compare/SKILL.md` §8,
`BENCHMARK_TOOL_PLAN.md`, and the 1577 corpus in
`jesuit-archive/benchmarks/collections/jesuit-catalogues/jesuit-cat-type4/portugal/1577/palaeographers/`.

**One line.** The bench reports CER (two normalisation profiles), entry-exact
and names. The historical-OCR literature also measures word-level error,
historical-character fidelity (HCPR/AIR), an edit-type breakdown
(insertions ≈ hallucinations vs omissions), structure-aware scores, stability
over repeated runs, and context/prompt variants. Add these as optional,
configurable columns — without changing the existing numbers.

## 1. Motivation

`pha bench score` currently emits: `pages`, `CER dipl.`, `CER mod.`,
`entry` (entry-exact), `names`, plus `reference`. After the 1577 benchmark
(8 pages, 5 readers, gold from the owner) we computed WER by hand to compare
with a paper a reader pointed to, and the ranking changed:

| reader | CER mod. | WER (7 pp., corpus) |
|---|---|---|
| Qwen3.8-Max | 1.036 | 14.8% |
| Qwen4-Max | 6.628 | 15.8% |
| Qwen4-35B-Local | 5.259 | 23.8% |
| DeepSeek-V4-FVE | 12.399 | 42.7% |
| M3 | 9.226 | 46.0% |

At the character level the local 35B beats Qwen4-Max; at the word level it
loses. The two answer different questions (how many characters are wrong vs
how many words are wrong) and the current report cannot show that.

The historical-OCR evaluation literature (Levchenko 2025, arXiv:2510.06743;
Angleraud et al. 2026, arXiv:2603.02803; Greif et al. 2025, arXiv:2504.00414;
Chen et al. 2026, arXiv:2502.20295; Semnani et al. 2025, EMNLP) adds a
consistent set of measures that directly address what a historical archive
cares about — period-specific characters, hallucinated insertions vs omitted
text, structure, and run-to-run stability. None of them exists in the bench
today. The 1577 corpus is small, but the same readings already carry enough
information to compute most of them; only the code is missing.

## 2. Current behaviour (verified 0.56.2)

- `norm_diplomatic` is `_ws(text.casefold())` — **it is already
  case-insensitive**. `norm_modern` also folds long-s, strips diacritics,
  merges u/v, drops punctuation and lowercases.
- `cer(gold, reading, profile)` uses `difflib.SequenceMatcher` character
  alignment; a replacement counts `max(i2-i1, j2-j1)`; can exceed 1.
- `name_tokens` / `names` is a capitalised-token recall heuristic (not
  entity-linked).
- `entry_exact` compares `norm_modern` of the gold entry and the reader's
  entry, using the comparison's per-entry alignment; totals only where the
  comparison and the gold share the entry number (1577: 36 entries; the 507v
  and 511 contribute 0/0; the 510v comparison is still 3-reader so it does
  not contribute either).
- There is **no WER**, no case-sensitive CER, no CaseER, no HCPR/AIR, no
  S/D/I breakdown, no structure metric, no repeats, no prompt/context
  variant, no OCR-engine baseline, no cost/time field.
- **`extract_transcription` cuts at the first `^## ` even inside a fenced
  block.** A 1577 reading whose transcription started with the echoed
  heading `## Transcription` (inside the ``` fence) was therefore read as
  empty → `corpus.reading()` returned `None` → the reader counted 7/8,
  `partial`, and was excluded from comparison; removing that one line made it
  8/8 (510v, 2026-12-19). This is a real parser bug, not a model error.

## 3. Proposed changes

All new metrics are **optional and additive**: if a corpus does not declare
the configuration, the report is byte-identical to today's.

### F1 — WER, strict/CI CER, CaseER

- `WER` on `norm_modern` words: `(S+D+I)/n_words(gold)` via token-level
  Levenshtein (DP), macro per page and corpus-level; report `WER` in the table.
- Add `CER strict` (case-sensitive; punctuation/diacritics kept) and keep
  naming clear: today's `diplomatic` is the case-folded profile. Add
  `CI-CER`/`CI-WER` as aliases of the case-folded form, and `CaseER` = share
  of gold tokens whose case differs, or edit distance restricted to case
  changes (Levchenko 2025; Greif et al. 2025 report un-normalised +
  normalised CER/WER).
- (Optional) normalised Levenshtein similarity `1 - dist/len(longer)` in
  [0,1] (CHURRO, Semnani et al. 2025).

### F2 — HCPR / AIR (historical character fidelity)

- Declare a per-corpus grapheme inventory in `bench.yaml`, e.g.

  ```yaml
  metrics:
    period_graphemes: ["ſ", "ç", "ã", "õ", "æ", "=", "†"]   # 1577 example
    archaic_graphemes: []                                    # chars that are anachronistic for this corpus
  ```

  with a sane default derived from the gold (characters in the gold that are
  not in the `modern` alphabet).
- `HCPR` (Historical Character Preservation Rate): of the gold's period
  graphemes, the share present in the reading. `AIR` (Archaic Insertion
  Rate): occurrences of the `archaic_graphemes` in the reading that are not
  in the gold (per 1000 chars, or %). Levchenko 2025: HCPR for `i/ї, ѣ, ъ`,
  AIR for pre-Petrine characters; "a collection-specific grapheme inventory
  typically requires only a 10–20-page pilot".
- Our 1577 analogue: `ſ` (long-s), `ç`, tildes, `u/v`, `i/j`, the `=` line-end
  hyphen, `†`; AIR would catch added accents/diacritics the gold does not
  have ("over-accentuation" ≈ their over-historicisation).

### F3 — edit-type breakdown (S / D / I + substitution classes)

Follow Angleraud et al. 2026: decompose the character and word edits into
**substitutions, insertions, deletions**, reported per 100 reference units
("insertions approximate hallucinations, deletions capture omitted content").
Classify substitutions: same base letter with a different diacritic
(accents/tilde), `u↔v`, `i↔j`, `ſ↔s`, `ç↔c`, case. Write
`scores/errors.json`; print a short table (`S/I/D per 100`, top classes).
This answers "does the model *add* text or *drop* it?" — which CER alone
hides.

### F4 — structure-aware scores (entry sequence)

Angleraud et al. evaluate structure with LCS F1 in reading order over
`<ref>`/`<note>` markers, count-based F1 for headers, and recall/specificity
for indentation. For the 1577 catalogue the structure is the numbered entry
sequence (`[1]`, `[2]`, …) and its headings (`Casos.`, `1ª classe…`,
`C. Collegio…`). Add, alongside `entry_exact`:
- **entry-sequence LCS F1** in reading order (expected vs found entries);
- **entries: expected / found / omitted / inserted / misordered**;
- count-based F1 on the numeric counts the catalogue prints;
- optionally a per-heading recall.

### F5 — stability: repeated runs (`--repeat N`)

Levchenko 2025 re-evaluates 20 documents daily for 7 days and reports the
coefficient of variation (CV) of word accuracy. Add `pha bench run
--repeat N` (or `pha bench stability`) that repeats the same reader on the
same page(s) N times, then report mean / sd / CV per metric. Even at
temperature 0 the output varies (Levchenko: minor, but real); the bench
currently cannot see it. This is cheap for the 1577 corpus (a handful of
pages), and the local 35B showed why one run may time out while another
completes.

### F6 — prompt and multi-page context variants

- **Prompt context** (Levchenko): baseline vs context-enhanced prompt
  (period, document description, character list), and prompt language.
  Let a reader carry a prompt/rules override in `bench.yaml` (or a
  `prompt:`/`rules:` field per reader) so prompt A/B lives in the same corpus.
- **Multi-page context** (Chen et al. 2026): `OCR+PAGE1` / `OCR+PAGEN` —
  give the MLLM the page image plus the document's OCR/reading text as
  context. Our readings are page-by-page and throw away the same-hand /
  same-catalogue context across pages. Add an optional `context:` per reader
  or run (`none` | `prev-page` | `first-page` | `full-doc`). For the 1577:
  the same catalogue, same hand, 8 consecutive pages — a natural test.

### F7 — OCR-engine baseline readers

Levchenko, Greif and CHURRO all compare LLMs against conventional OCR
(Tesseract 21.55% CER, PyLaia 26.93%, Surya 45.96% in Levchenko's Table 1).
The bench should let a reader be an **engine** (Tesseract/LiteParse) — the
archive already has engine model sheets (`tesseract-deu`,
`tesseract-fra-lat-psm3`, …). Today `r.model` is passed as a model interface
id and the reading goes through `pha test`'s palaeographer; confirm/support a
`model:` pointing at an engine sheet and a reader row labelled as the
baseline. The table then says whether the LLM is actually worth it.

### F8 — robust reading extraction (the 510v bug)

`extract_transcription` must take the **first fenced block** after
`## Transcription` without splitting at a `^## ` line inside the fence, and
should accept a repeated heading as the first line (a common model echo).
Regression test: the 1577 `510v` reading (heading echoed) must count as a
valid reading (8/8, not 7/8). Also, a `partial` reading should say *why* it
was dropped (missing file vs invalid/empty body vs ERROR block).

### F9 — cost and time per reading

CHURRO reports cost-efficiency; Humphries reports time. Record per reading:
wall seconds, prompt/completion tokens (if the API returns usage), model.
Report `s/pp` and `tokens/pp` (and cost if a price is configured). The bench
currently discards the usage. This is what turns "which model is best" into
"which model is best per euro".

### F10 — contamination note/probe (lower priority)

Levchenko's dataset is unpublished/offline, so it cannot be in a training set.
For our 1577 corpus the provenance is **not recorded**: the archive has no
bibliographic reference or sidecar for these catalogues (the archive
description says dates and shelf marks come from the file names), `bench.yaml`
has no source field, and the image EXIF is a Nikon E8700 photograph of 2004 —
a photograph of a sixteenth-century **manuscript** catalogue, not a known
digital publication. The risk is therefore **unknown**, not established; this
draft previously said the scans "come from a published digitisation" without
a source, and that is not supported.

Add a corpus-level `provenance:` field (`published` / `unpublished` /
`unknown`, default `unknown`) shown in the report — filled in by whoever
knows where the images came from — and optionally a no-image "memorisation
probe" (ask the model for the page text without the image). Document the
limitation; no scoring change.

## 4. Acceptance

- With no `metrics:` configuration: `pha bench score` output/`results.json`
  unchanged (except the added fields default to null and the F8 fix).
- 1577 corpus: WER per reader reproduces the numbers above (within rounding)
  and is shown in the table; `CaseER`; `HCPR`/`AIR` from the 1577 inventory.
- F8: the 510v reading with the echoed heading counts as 8/8; a real empty
  reading still counts as missing; a test asserts both.
- F5: `--repeat 2` on one page yields two readings tagged by repeat, mean/sd
  in `results.json`.
- Tests in `tests/test_bench.py` for WER, CaseER, HCPR/AIR, S/D/I, entry LCS
  F1, and the extraction bug.
- Docs: `skills/palaeographers-compare/SKILL.md` §8 and
  `BENCHMARK_TOOL_PLAN.md`; `bench.yaml` schema.

## 5. Non-goals

- Do not change the existing `entry_exact` / `names` / `CER` numbers or the
  gold rules.
- Do not turn the bench into the training pipeline (YOLO+TrOCR gold, synthetic
  TEI/XML corpora — Angleraud's D2 approach) — our gold is the owner's.
- Do not add the 1,029-page-scale features: with 8 pages the feature
  sensitivity analysis (Levchenko §5) is only indicative and not worth code.
- The archive's `editor` stage (e.g. `latin-to-english-ocr`) is a different
  task from the papers' post-OCR correction; no change requested there.

## 6. References

- M. Levchenko, *Evaluating LLMs for Historical Document OCR: A
  Methodological Framework for Digital Humanities*, arXiv:2510.06743 (LM4DH
  2025). Zotero `AC86E6IL` (PDF) / `KB4LWVU4` (duplicate record, wrong
  creator). Metrics: CER/WER, CI-CER/CI-WER, HCPR, AIR, CaseER; 3 input modes,
  3 prompts, 7-day stability; "modernization trap" / "over-historicization".
- M. Levchenko, *Building Historical Corpora with Multimodal LLMs: Epistemic
  Gaps and Misreadings in 18th-Century Russian Books*, ACH vol. 3 (2025).
  Zotero `AXEQFMAN`.
- N. Angleraud, A. Karamolegkou, B. Sagot, T. Clérice, *Structure-Aware Text
  Recognition for Ancient Greek Critical Editions*, arXiv:2603.02803 (2026).
  Zotero `K22LQQ7Z`. LCS-F1 over `<ref>`/`<note>`, count-F1 headers,
  indentation recall/specificity, per-100-unit S/I/D, substitution classes.
- G. Greif, N. Griesshaber, R. Greif, *Multimodal LLMs for OCR, OCR
  Post-Correction, and Named Entity Recognition in Historical Documents*,
  arXiv:2504.00414 (2025). Zotero `DHQ5FLNV`. Non-normalised + normalised
  CER/WER; image+OCR post-correction; NER.
- B. Gutteridge et al., *Judge a Book by Its Cover: Investigating Multi-Modal
  LLMs for Multi-Page Handwritten Document Transcription*, COLM 2026,
  arXiv:2502.20295. Zotero `B6EN3HZV`. `OCR+PAGE1` / `OCR+PAGEN` multi-page
  context.
- S. J. Semnani et al., *CHURRO: Making History Readable with an Open-Weight
  Large Vision-Language Model…*, EMNLP 2025. Zotero `86ZU22NZ`. Normalised
  Levenshtein similarity in [0,1]; cost-efficiency.
- D. Wang, D. Zhu, *Benchmarking the ancient books capability of multimodal
  large language models* (BABMLLM), npj Heritage Science 2025. Zotero
  `LWB9CLJ9`. Four tasks: translation, text recognition, captioning,
  image-text consistency.
- M. Humphries et al., *Unlocking the Archives: Using LLMs to Transcribe
  Handwritten Historical Documents*, arXiv:2411.03340 (2024). Zotero
  `G7KV8J5A`. Transcription Pearl; prompt; time/cost.
- Y. Liu et al., *OCRBench* (2023), Zotero `WRCFUGW5`; C. Ma et al.,
  *MMLongBench-Doc* (2024), Zotero `P6LSN3XW` — general OCR and long-context
  baselines, no direct change requested.
