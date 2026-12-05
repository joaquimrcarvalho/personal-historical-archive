# Enhancement request — navigating the PHA view's left pane

**Status:** IMPLEMENTED (working tree, unreleased) — 2026-12-02.
**Relates to:** the PHA view in `dsh-pha/` (`src/client/index.js`, `navtree.js`); its
reference is `dsh-pha/README.md` § *Navigating a large archive*. Not the served
`pha serve` viewer (`pha-page-navigation-enhancement-request.md`) and not the web
dashboard proposed in `WEB_INTERFACE_PLAN.md` — those are different reading surfaces.

## 1. Motivation, measured

The archive this was written against (`jesuit-archive`) holds **309 documents /
149 709 pages** spread over **121 folder paths** in 30 top-level collections. The left
pane rendered one `.pha-group` per leaf `dir_path`, every group expanded:

- the pane was ~105 group headings plus ~309 rows before the notes and definition
  sections even started — a single scroll column with no map;
- nesting was invisible: `collections/reference-works` and
  `collections/reference-works/backer-sommervogel-bibliotheque-compagnie-jesus` were
  visually siblings, so a reader could not see that one contained the other;
- every heading repeated the `collections/` / `collections/academic-works/` prefix, and
  the distinguishing part of the name came last;
- counts were per folder, never per collection branch;
- there was no way to narrow the document list — the search box searches archive *text*,
  so finding a known work meant scrolling;
- the selected document was not kept in view, and notes/definitions/rules were always
  expanded.

## 2. What the pane does now

### 2.1 The collection tree

`/pha/documents` is flat; `src/client/navtree.js` (pure, unit-tested by
`scripts/check-view.mjs`) turns its `dir_path` values into a tree:

- **the single `collections/` root is dropped** from labels and levels, so the visible
  top level is the collection itself (`academic-works`, `documenta-indica`, …) and the
  full path stays the node's stable key;
- **branches sort before their documents**, both case-insensitively by name, so the same
  archive always renders the same order;
- **`count`/`pages` aggregate the whole subtree** — a branch header says how much is
  inside it even while closed (the tooltip carries the page total);
- **a folder holding exactly one document is rendered as that document** (no children, one
  document): the row is labelled with the collection's curated name, the scan's file name
  is in the tooltip, and one click opens it. Most of this archive is one-work collections,
  so this removes two clicks per work;
- **branches start collapsed**; `expand` / `collapse` above the list act on the whole tree.
  The map is the default, not the wall;
- **the open document's branch opens by itself** and the row is scrolled into view once per
  selection — a restored reading position is never hidden inside a closed folder. The
  reader can close that branch afterwards; the pane does not force it open again.

### 2.2 The list filter

A filter box above the tree narrows the list without touching the index:

- case-insensitive over the file name and the collection path;
- `#18` matches one document number (the same rule as the search box, `query.js`);
- a branch whose name or path matches is kept **whole** (`reference-works` shows that
  collection's 80 documents), while a document match keeps only the matching documents and
  the path to them;
- matching branches are forced open; the header shows `N / total` and there is a ✕ clear;
- it is navigation only — the search box above still searches page text, records and notes.

### 2.3 The side sections

Every side section uses one disclosure header: notes, `new in dropbox`, the inbox,
palaeographers / editors / encoders, models, and collection-local encoders. Notes and the
actionable lists start open; the rule and model sections start closed (configuration, not
reading). Opening a note or a definition from a link opens its section. Open branches and
section states are stored with the reading position in `viewmemory.js`, keyed by session —
a tab switch back restores the shape the reader left; a reload starts from the map.

## 3. Rejected alternatives

| Alternative | Why not |
| --- | --- |
| Keep the flat list, add a "tree/flat" toggle | Two navigations to maintain and test; the filter plus a one-click collapse covers the flat use case. |
| Clicking a branch name opens its first document, caret only expands | A destructive-feeling overloaded click for folders that really do contain several documents; flattened one-document folders already give the quick path. |
| Collapse pass-through folders (one child, no documents) into `parent/child` labels | Only two such paths exist (`jesuit-cat-type1/portugal`, `jesuit-cat-type4/portugal`); a joined label reads worse than the intermediate folder. |
| Put definitions/models in a second tab of the left pane | A tab switch for something read rarely is worse than a closed section that remembers its state. |
| Persist expansion in `localStorage` | The rest of the reading position is session memory (`viewMemory`); mixing the two lifetimes makes "why is this open?" unpredictable. A reload deliberately starts from the map. |
| Reuse the search box as the filter (type to narrow, Enter to search) | Overloading would make Enter guess the user's intent; they are different questions (what is in my archive vs what does it say). |
| Show thumbnails or page counts per document in the tree | The left pane is narrow and already carries status/bib/records chips; page counts stay in the branch tooltip and the document row. |

## 4. Implementation

| File | Change |
| --- | --- |
| `dsh-pha/src/client/navtree.js` | new: tree build, aggregate counts, branch chain, expand-all paths, filter |
| `dsh-pha/src/client/index.js` | tree/section rendering, filter state, auto-reveal, side-section toggles, CSS |
| `dsh-pha/src/client/viewmemory.js` | `snapshotNav` / `seedNav`, `snapshotView(state, ui, nav)` |
| `dsh-pha/scripts/build-client.mjs` | inlines `navtree.js` into `lib/client.js` |
| `dsh-pha/scripts/check-view.mjs` | unit tests for the tree, filter and nav memory |
| `dsh-pha/scripts/check-render.mjs` | render checks: collapsed map, counts, flattening, expand, filter, section default |

Verified with `node scripts/check-view.mjs`, `check-render.mjs`, `check-links.mjs`,
`smoke.mjs` (all passing) and by rendering the real 309-document list through the
component with a stubbed React: 30 top-level entries collapsed (25 branches + 5
one-document collections), 309 documents accounted for, and the filters behaving as
described.

## 5. Limits / possible follow-ups

- The filter is not keyboard-navigable as a tree (arrow keys, type-ahead, Enter on the
  first match). A reader with many same-looking collections may ask for it.
- Expansion is per session; a harness restart starts from the map. Persisting it per
  archive would need a deliberate decision (see the rejected alternative).
- Branch ordering is by name only. A "recently read" or "hand-over" pin at the top is a
  possible later addition, not part of this change.
