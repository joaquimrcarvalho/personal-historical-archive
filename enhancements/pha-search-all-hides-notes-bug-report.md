# Bug report — a default search returns no notes once pages and records fill the limit

**Status:** OPEN. **Found:** 2026-12-25, by reading `search.py` and reproducing
it on small synthetic archives.
**Severity:** high — silent. In the default mode (`hybrid`, `--source all`) an
archive with at least `limit` embedded page chunks returns no note hits, even
when a note is the only thing that matches the query's words.
**Written against:** pha 0.56.3 (`6132848`). **Introduced in:** 0.55.1
(`e5894a0`).

## 1. Summary

`search()` merges pages and records first, then appends the notes, "capped at a
quarter of the result set". The cap is only a maximum: no places are kept for
the notes. Pages and records are merged up to the full `limit`, so when they
fill it there is no room left and every note hit is discarded. Nothing in the
result says so.

## 2. Cause

`src/personal_historical_archive/search.py`, end of `search()`:

```python
notes_cap = max(1, limit // 4) if limit >= 4 else 0
merged = (_rrf_merge_many(primary, limit) if len(primary) > 1
          else list(primary[0][:limit]))      # may already hold `limit` hits
...
room = max(0, limit - len(merged))            # 0 when it does
merged = merged + note_hits[:room]
```

In `hybrid` and `semantic` mode this is the normal case, not an edge case.
`semantic_search()` returns the nearest chunks with no minimum score, so the
page arm returns `limit` hits for any query once the archive has that many
embedded chunks, whether or not they are relevant. In `keyword` mode it happens
only when enough pages or records contain the words.

Raising `--limit` does not help in `hybrid` mode, because the page arm grows
with it.

## 3. Reproduction

Synthetic archives with one note containing the query word, `limit=10`,
`source="all"` unless stated:

| pages | mode | results |
|---|---|---|
| 2, both containing the word | keyword | 2 pages, 1 note |
| 12, all containing the word | keyword | 10 pages, **0 notes** |
| 5 embedded, none containing the word | hybrid | 5 pages, 1 note |
| 12 embedded, none containing the word | hybrid | 10 pages, **0 notes** |
| the same 12 | hybrid, `source="notes"` | 1 note |

The hybrid rows used a stub embedding client returning fixed vectors. In every
row the result's `note` field was silent about the discarded hits.

## 4. Why the tests pass

`tests/test_search_scope.py` seeds two matching pages, so the limit is never
filled at `limit=10`. `test_pages_come_before_notes_and_notes_are_capped`
accepts zero notes: it asserts `count("note") <= 1` and checks the position only
`if "note" in kinds`.

## 5. Effect

- The bundled `pha-search-context` skill says that a normal search "already
  includes the notes". An agent relying on that concludes the archive holds no
  earlier work on the subject.
- `pha search` and the MCP tool `pha_search` share this function, so both are
  affected.

**Workaround:** search the notes separately, with `pha search "…" --source
notes` or `pha_search(source="notes")`.

## 6. Proposed fix

1. Reserve the places: work out the note hits first (at most `notes_cap`), then
   cut pages and records to `limit - len(note_hits)`. Evidence still comes
   first, and unused note places go back to the pages.
2. Decide whether a note matched by meaning alone may take a reserved place. The
   notes' semantic arm would otherwise fill the quota for any query, as the page
   arm does today. Reserving places for keyword-matched notes only is the
   cautious choice.
3. If note hits are still left out, say so in the result's `note` field.

## 7. Acceptance

- With at least `limit` matching pages and one note containing the query word, a
  default search returns that note, after the evidence, in `keyword` and
  `hybrid` mode.
- The total never exceeds `limit`, and notes never exceed `limit // 4`.
- With no note hits, pages and records still fill the whole `limit`.
- A collection scope still returns no notes, and a limit below four still keeps
  only pages and records.

## 8. Related, same function

In the `source="all"` path `record_note` is assigned but never added to the
returned `note`, so messages from the record arm are lost. Found by reading; not
reproduced.
