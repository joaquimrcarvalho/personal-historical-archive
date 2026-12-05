# dsh-pha — DeepSeek Harness plugin for personal-historical-archive (pha)

> [!TIP]
> Quick-start and what-you-get: see [`DSH_PLUGIN.md`](../DSH_PLUGIN.md) at the repo root.
> This file is the full install/development reference.
>
> Both documents ship with pha, so both can be read without this repository:
> `pha help view` prints the path of the quick start (and which copy it found —
> the archive's, the checkout's, or the installed package's), and this full
> reference sits in the `dsh-pha/` folder beside it.

A [DeepSeek Harness](https://www.deepseek.com/en/harness/) **host plugin** that
exposes the `pha_*` model tools and the archive runner, so any agent session on a machine
that has `pha` + an archive can drive it from chat.

It is intended to live **inside this repository** and be installed by anyone who has both
the `personal-historical-archive` tool and a DeepSeek Harness install, so that *other
machines / other harnesses pick it up* by installing this package (or referencing this
directory) as a plugin in their harness profile.

## What it provides

Model tools (registered globally, so they are available to the agent in **every** session):

| tool | purpose |
| --- | --- |
| `pha_status` | `pha status` text report |
| `pha_documents` | structured document list (id, filename, dir_path, kind, page_count, status, palaeographer, editor, models) |
| `pha_document` | one document's pages + per-page editor entries |
| `pha_page` | one page's text (raw / `--edited`) |
| `pha_bib` | one document's bibliographic reference — its sidecar parsed into one record (presence-only; never inherited) |
| `pha_open` | open a page in the OS-default app so a human can correct the library file (pha never edits the text) |
| `pha_pending` | library page files a human edited but that are not yet imported, and which pass brings them back in sync |
| `pha_search` | full-text search (hybrid) → structured hits, including the archive's notes (`kind: "note"`) |
| `pha_records` | browse encoder records with no text query — filter by document/encoder/kind/collection/exact `NAME=VALUE` field, page with `limit`/`offset`; returns parsed record `data` |
| `pha_archive` | archive dir + engine health (`pha doctor`) |
| `pha_job_start` / `pha_job_status` / `pha_job_kill` | run `pha scan/edit/encode/reindex/review/inbox` as background jobs (`scan` + `page` = single-page rescan, with `palaeographer`/`model`/`dry_run`/`unpin`/`no_pin`) |

All reads go through `pha` (any where a structured/JSON surface exists) or a **read-only,
`immutable=1`** sqlite open of `archive.db` — which is the one mode that opens this WAL
database without `-wal`/`-shm`. Mutations always go through the real `pha` CLI, so pha's own
single-model lock, staleness, and review round-trip semantics are respected.

## Requirements

- A DeepSeek Harness install (`dsh` on PATH) and the profile you want to attach this to
  (the Desktop/`web` profile, or a custom one). Get it from the official page:
  <https://www.deepseek.com/en/harness/>.
- The `personal-historical-archive` package installed and its CLI on PATH (`pha`), with an
  archive configured (`pha set archive-dir <path>` or `PHA_ARCHIVE_DIR`). The plugin
  discovers the archive from `pha info --json` at runtime (falling back to
  `pha doctor --json`, then `pha status`), and treats `configured: false` as "no archive"
  rather than accepting pha's project-root fallback.
- The **pha project root** — the directory holding `config.yaml`, not the archive data root.
  The harness starts plugins with an arbitrary/empty cwd, so set `projectRoot` on the
  composition row (below) or `PHA_HOME` in the harness environment. The plugin runs every
  `pha` child with that as cwd and with `PHA_HOME` pinned to it; without one, a
  built/installed `pha` cannot find `config.yaml` and the PHA view reports no archive.

## Install (per machine / per harness)

The harness composes plugins from **profiles** of `cordis` patch layers. To attach this
plugin to a profile there are two parts: make the package resolvable, and add one row.

### 0. Recommended: let pha install it

If the `pha` CLI is installed (and this is a source checkout or a wheel that
carries the plugin payload), use the command that `pha update` also runs after
every tool update:

```sh
pha view install --profile web
# omit --profile to update every profile that already has the dsh-pha row
pha view status                # show what each profile has
```

`pha view install` links the bundled payload into the profile, writes or updates
the `cordis.patch.yml` row (including `projectRoot` and/or `archiveDir`), and
tells you to restart DSH. The manual steps below are the fallback for a source
checkout or a profile the CLI cannot find.

### 1. Make the package resolvable in the profile

The profile's workspace lives under `$DSH_HOME/profiles/<name>/` (e.g. `desktop`). Add this
package as a dependency (pnpm, since that is how the bundled profiles are laid out):

```sh
# from inside the profile's workspace (where its package.json / pnpm-workspace.yaml live)
pnpm add /path/to/this/repo/dsh-pha
```

If the profile uses a lockfile/workspace layout you prefer not to touch, an alternative is to
copy/symlink the package into the profile's `node_modules`:

```sh
mkdir -p "$DSH_HOME/profiles/<name>/node_modules/@personal-historical-archive"
ln -s /path/to/repo/dsh-pha "$DSH_HOME/profiles/<name>/node_modules/@personal-historical-archive/dsh-pha"
```

> [!NOTE]
> The plugin has **no dependencies** and imports nothing, on purpose: a linked install is
> resolved to this repository, so a bare import of a harness package would be looked up here
> — outside the profile's `node_modules` — and fail. Since one unloadable row makes the whole
> harness refuse to start, the host half builds its tool definitions itself (the same raw JSON
> Schema the registry validates) instead of importing `@deepseek-ai/dsh-tools`. `npm run smoke`
> checks that invariant, the thirteen tool definitions and the routes offline.

### 2. Add a composition row to the profile

Append to the profile's `cordis.patch.yml` (see `cordis.patch.example.yml` in this folder):

```yaml
- insert:
    - id: dsh-pha
      name: '@personal-historical-archive/dsh-pha'
      config:
        projectRoot: /path/to/personal-historical-archive   # dir holding config.yaml
```

`projectRoot` is the pha checkout (where `config.yaml` and, typically, the gitignored `.env`
live) — **not** the archive data root. pha still resolves the archive from that project:
`PHA_ARCHIVE_DIR` in its environment > `.env` > `paths.archive_dir` > default. Set
`PHA_HOME` in the harness environment instead if you prefer not to touch the row; an explicit
`config.projectRoot` wins over `PHA_HOME`.

If the file is the stock empty flow array `[]`, replace that `[]` with the block sequence
above instead of appending after it — a patch file is a single top-level YAML array, and
adding a second one there makes the profile fail to load.

### 3. Restart the harness profile

```sh
dsh --profile <name> --help   # confirm it boots; then start the app as you normally do
```

**Which profile?** The one your app actually runs — `install.sh` with no argument picks it
from a running harness process, and prints the choice:

```sh
./install.sh          # detects the running profile (e.g. `web` for DSH Desktop)
./install.sh web      # …or name it explicitly
```

DSH Desktop and `dsh web` run the **`web`** profile. Installing into `desktop` while the app
runs `web` looks successful and does nothing: the plugin is only ever composed from the
profile the process booted.

A patch-layer change needs that restart. A profile may set `dsh.profile.patchReload: "live"`
(the `web` profile does), but the live reload is driven by the Cordis HMR service, which a
packaged app does not compose — so inserted rows land at the next profile start. Rebuilt
*client* bundles are different: the running app stat-polls them and reloads the view without
a restart.

After the profile starts, the thirteen `pha_*` tools are registered in the host `tools`
registry and appear in every session's tool catalog. Trigger them like any tool, e.g. ask the
agent: `list the documents`, `show document 1 page 2`, `search for missão`. Mutating actions
(`pha scan/edit/encode/reindex/review/inbox`) can be started with `pha_job_start` and polled
with `pha_job_status`; pha's own lock prevents overlapping local-model jobs. For `scan`,
`pha_job_start` also takes `page` (re-read that one page of one document), together with
`palaeographer`/`model`, `dry_run`, `unpin` and `no_pin` — the single-page rescan. It records
the page's provenance and pins the reading so a later bulk scan keeps it; use `dry_run: true`
first to see the plan without a model call.

To confirm the host half is live, ask the agent for `pha_status` — the `pha_*` tools exist only
while the row is active. The same-origin routes answer on the instance's own port (`DSH_WEB_URL`):

```sh
curl -s "$DSH_WEB_URL/pha/documents"
```

A JSON body means the row activated. `404` means it did not (wrong profile, or no restart since the
row was added). `403` means the route exists but that instance requires its session credentials —
not a plugin problem; use the tool call instead. The port differs per launch, so never hard-code it.

### Bibliographic references (sidecars)

A document's reference (`<stem>.dc.json`, `<stem>.bib` or `<stem>.mods.xml`, parsed into one
record by pha) is part of the view:

- the **document header** shows the formatted reference exactly as `pha bib` / `pha cite`
  render it, under the filename;
- a **`bib` chip** marks every document that carries a sidecar — read from *disk*, so it is
  right even on an archive whose DB snapshot has not been refreshed since the sidecar was
  added — amber when the record's own `record_origin` says it is unverified
  (`agent-drafted-unverified`, `fetched-from-zotero-unverified`);
- **Reference** opens the record: every field with content, the sidecar path and format,
  the origin, and an **Edit sidecar** button that opens the sidecar in your editor. MODS is
  never offered for editing (interchange only) — the pane prints the
  `pha bib <doc> --to-json --write` conversion instead;
- `GET /pha/bib?doc=N` is the live read (`pha bib <doc> --json`, which writes nothing), so a
  sidecar added since the last scan shows up immediately. Presence-only, exactly as pha
  defines it: a document without a sidecar shows none, and a reference is never inherited
  from a neighbour.

The document list and the single-document read also carry the stored snapshot
(`document_bibliography`) when an archive has one. That table only exists once a `pha` run
has migrated the archive, and the plugin **never migrates**: it joins the table when it is
present and reports no stored references when it is not, rather than failing the whole
read. `tests/test_dsh_pha_sql.py` runs the plugin's embedded SQL program against both
schemas — the unmigrated one is what a real archive looked like when this was added.

### What is not in the archive yet

The left pane distinguishes three things a reader needs to keep apart, and all of them come
from **one `pha status --json` call** (the CLI's own answer, so the view applies no rules of
its own — a directory-of-images is one document, a sidecar is not a document, the inbox is
excluded from the dropbox walk):

- **documents** — rows in the archive, in a collapsible collection tree (see
  [Navigating a large archive](#navigating-a-large-archive));
- **`new in dropbox — not scanned`** — in the dropbox but with no row yet. Not selectable
  (there is nothing to read yet), with a count per collection and an **Ask to scan** button
  that drafts *"Scan the dropbox items that are not in the archive yet — 6 document(s):
  inacio-loyola (2), …"* into the message box. The view never starts a scan itself: scanning
  takes a model-server lock;
- **`inbox — on hold`** — parked documents, selectable, with the **Move to Dropbox** action
  (`pha inbox --plan`/`--move` still own that).

Before this, the inbox was read with its own walk and un-scanned dropbox items were invisible
entirely — so a collection that had never been scanned simply did not exist as far as the
view was concerned, which is exactly what made `tacchi-venturi` and `inacio-loyola` impossible
to find.

### Opening the original document

A transcription is only useful if the reader can check it against the page. Every row in
the view's document list therefore carries a small **open** button, and the selected
document's header has **Open source**:

- for an **archived document** (`/pha/source?doc=N`) pha resolves the stored source path,
  so a PDF opens in the PDF viewer and a directory-of-images document opens as a folder;
- for an item that is **only in the dropbox** or **parked in the inbox** — no DB row yet —
  the button sends its relative path (`under=dropbox|inbox&rel=…`), resolved against the
  discovered archive dir. The route refuses a `rel` that escapes its tree, and pha checks
  containment again;
- the OS-default app is launched **on the archive machine** (the same rule as **Edit** for
  library pages), and the view shows the opened path — or the CLI's error when nothing
  could be opened (a source moved or deleted, a headless run with no opener).

The CLI half is `pha open --source DOC|PATH`: `DOC` is a document id or filename substring,
`PATH` an absolute or relative path inside the archive (a file *or* a directory of page
images). It never edits anything; like every other `pha open` form, it only hands a
validated path to the OS.

`--source` needs **pha 0.47.0 or newer**, and a profile can link a newer view beside an
older installed CLI (the view is linked separately from the tool). When that happens the
route does not hand back argparse's usage wall: it probes `pha open --help` once and
answers *"`pha open --source` needs pha 0.47.0 or newer … run `pha update`"*. The cure is
`pha update` (or `pha view install`, to link the view that matches the installed CLI), then
a harness restart.

### The inbox (parked documents)

The left pane lists the archive's `inbox/` — the sibling of `dropbox/` where documents
wait on hold — directly after the dropbox groups. Each entry (a collection directory, or a
single document inside one) is selectable, and selecting it opens a pane with a **Move to
Dropbox** button:

1. the button first asks the CLI for the plan (`pha inbox --dry-run --json`), so the
   confirm step states the real file count and the destination;
2. **Confirm move** performs it (`pha inbox --move [PATH]`), preserving the relative
   layout — `inbox/collections/CAT` becomes `dropbox/collections/CAT`, merging into an
   existing directory rather than nesting — and then re-reads the inbox;
3. the pane reminds you that `pha scan` is what ingests the moved documents.

This is the plugin's **only mutating route** (`POST /pha/inbox/move`, or `?confirm=1` for a
carrier that routes only GET): it moves things *out of the inbox into the dropbox* and
nothing else. The CLI re-validates the path, so it can never reach outside `inbox/` — a
`../` path, an absolute path or a dot-path is refused before anything moves, and a bare GET
is rejected without an explicit confirmation.

### Navigating a large archive

The left pane's document list is a **tree of the archive's collections**, not one flat
group per folder. A document's `dir_path` breaks into segments, the single redundant
`collections/` root is dropped from the labels, and every folder is a branch that opens
and closes:

- **collapsed by default** — the pane opens as a map of the archive's collections, with an
  aggregate document count on each branch (a branch counts everything below it). The
  `expand` / `collapse` buttons above the list act on the whole tree;
- **a folder holding exactly one document is shown as that document** — this archive is
  built largely of one-work collections, so the collection's own name is the row and one
  click opens it (the scan's file name is in the tooltip). This removes the
  expand-folder → expand-work → click-file triple click for most of the archive;
- **the open document's branch opens by itself** and its row is scrolled into view, so a
  restored reading position is never hidden inside a closed folder. Closing that branch
  afterwards is left to the reader;
- **the filter box** above the tree narrows it as you type: case-insensitive over the file
  name and the collection path, plus `#18` for one document number. Naming a collection
  (`reference-works`) shows that whole collection; naming a file keeps only the matching
  documents, with the path to them open. It only narrows the list — the search box at the
  top of the pane is what searches the archive's text;
- the open branches are remembered **per session** with the reading position, so switching
  to Chat and back restores the shape you left.

The side sections use the same disclosure header: notes, `new in dropbox`, the inbox,
palaeographers/editors/encoders, models, and collection-local encoders. The rule and model
sections start closed (they are configuration, not reading) and the actionable lists stay
open; a note or a definition opened from a link opens its own section.

### Finding a document by number

Every pha command — and most archive feedback — names a document by its number
(`pha page 18 74`, "doc #18"). The view therefore shows that number on every row of the
document list and of the search results (`#18  [status]  name`, the collection's own name
for a one-document folder), and the search box
accepts it directly: typing **`#18`** opens document 18 instead of searching. A number that
does not exist says so in the list rather than silently searching.

Bare digits remain a full-text search on purpose — `1553` is a year and a perfectly good
query — so only the explicit `#` form means "this document". (`src/client/query.js`,
unit-tested by `node scripts/check-view.mjs`.)

### Ask about what you are reading

The harness's **composer belongs to the session shell**, so the message box is already there
while the PHA view is active — you can ask a question without leaving the reading pane. What
was missing was the context, which the view now supplies itself: a conversation target
receives the input shell's `inputActions` and `useInput` as standard props, and
`inputActions.setDraft(...)` is the same call the shell uses to restore a stored draft.

**Ask in Chat** drafts a citation-accurate header for what is on screen —
`Context: DOCUMENTA-INDICA-1550-1553.pdf (doc 19), page 496 — edited (latin-to-english@…) variant`,
plus the document's reference (marked `[unverified reference…]` when the sidecar says so) and
the `pha page`/`pha document` command to recover the full text. It **drafts rather than
sends**, appending below anything you have already typed, so you can edit it first.

It stays a *pointer* deliberately: the agent has the `pha_page` tool and the archive's own
rule is to recover the full page before answering, so naming the exact page and variant beats
pasting text that goes stale when a historian corrects the page. If a future harness stops
handing views the input props, the button falls back to putting the same text on the
clipboard instead of failing silently (`src/client/askcontext.js`, unit-tested by
`node scripts/check-view.mjs`).

### Reading the page image

The image **fills the width it is given** — the whole pane when the text is off, the divider's
share when both are shown — instead of sitting at its natural size. Width is the layout's
decision and the image obeys it exactly: `width:100%`, `height:auto`, and deliberately **no**
`max-height`/`object-fit`, because either one gives the element a second, shorter box that
letterboxes the page inside it (dark bands either side) and quietly overrides the divider. A
tall page simply scrolls. Text-only and image-only modes are unchanged; the image is a toggle
beside the text, never a replacement for it.

**The image is fetched as a binary URL, `/pha/render?doc=<id>&page=<n>`** — not as a base64
data URL in a JSON body. The old form went through a Python child whose stdout is capped at
4 MB; past the cap the collector returns only the retained *tail* (the head, carrying the
`data:` prefix, is dropped) and the `<img>` silently showed nothing. A rendered map page can
be 8 MB, so `/pha/render` streams the file from `renders/<sha256>/` instead: no cap, no
base64 overhead, and the browser can cache it. A missing render is a clean 404, which the
view shows as "No render image" rather than a broken-image glyph.

**The page image also carries the `pha serve` link.** Under it the view shows *Open in pha
serve ↗* plus the condition *pha serve must be running*: a new browser tab at the exact
stable viewer URL for this page. That URL is `page_url` from `pha page --json` (slug +
printed page number, computed by pha's own address rules), never rebuilt here. It is a
convenience for reading a page at a roomier width; the view itself never needs `pha serve`,
so when it is not running the tab simply fails to load and the hint says why. A page JSON
without `page_url` (a pha older than the served-viewer addresses) renders no link.

When both are visible a **vertical divider** between them resizes the image (drag it, 15–85% of
the pane — it works like the pane splitter, including refusing to move on a hover), and that
share is part of the remembered reading position, so a tab switch brings back the width you
chose.

**Embedded pictures in notes** (`![](http://127.0.0.1:8765/doc/<slug>/p437.jpg)`, the form
`notes/README.md` documents) render as `<img class="pha-md-img">`. When the slug resolves in
the archive being browsed, the view rewrites the picture to its own `/pha/render` route, so a
note's embed shows **without `pha serve`** — the same rule as ⌘-clicking a citation. An
external or local image keeps the `src` it was written with.

### The reading position survives a tab switch

The harness renders one conversation view at a time, so switching to Chat **unmounts** the
PHA view and React state dies with it — the document and page you were reading used to be
forgotten. The client now keeps one snapshot per session in module memory (`src/client/viewmemory.js`,
unit-tested by `node scripts/check-view.mjs`): the document + page + raw/edited variant, an
open note, a definition, an inbox item, search results, the txt/md override, the image/text
toggles and the splitter width.

On the way back the *selection* is seeded synchronously (so nothing flashes empty) while the
*content* is re-fetched — never cached — so a restored page always shows current text. The
snapshot lives for the life of the page: a full reload starts fresh, and two sessions in the
same page remember their own positions.

### Links in the notes view

`notes/` files are read as Obsidian-compatible markdown, and every link shape the
archive's own conventions produce is routed deliberately:

| in a note | in the viewer |
|---|---|
| `[[Note]]`, `[[Note|alias]]`, `[[Note.md]]` | opens that note; matching is case-, space- and accent-insensitive (`[[the strait]]` finds `The-Strait.md`) |
| `[[Note#Heading]]`, `[text](#id)` | opens the note (if needed) and scrolls to the heading |
| `[[missing-note]]` | rendered as an *unresolved* (amber, dotted) link instead of failing silently |
| `[p. 437](http://127.0.0.1:8765/doc/<slug>/p437)` — a `pha cite` footnote | **follows the URL** (a new tab on the `pha serve` viewer — the same thing Obsidian does with that note); **⌘/Ctrl-click** opens that page *in this view* instead (image + text, no server needed). Middle-click follows the URL natively, and the tooltip states both |
| `![](http://127.0.0.1:8765/doc/<slug>/p437.jpg)` — an image embed | rendered as an `<img class="pha-md-img">` (not a literal `!` plus a link); when the slug is in this archive the picture comes from the plugin's own `/pha/render` route, so it shows **without `pha serve`** |
| `[other](other-note.md)` | opens `other` in the notes viewer |
| any other `http(s)://`, `mailto:` | a new tab, so the harness page (and the conversation) stays put |

Footnote references (`[^n]`) jump to their note and each footnote has a `↩` back to its
reference. The rules live in `src/client/links.js` — dependency-free, unit-tested by
`node scripts/check-links.mjs`, and inlined into `lib/client.js` by the build, so the
served bundle stays one self-contained module. `node scripts/check-render.mjs` renders a
note containing every link shape against a stubbed React and walks the result, which is
what catches a *runtime* mistake in this glue (`node --check` only sees syntax — an
undefined identifier there once blanked the whole view); `npm run check` runs all three
checks.

## GUI (conversation) view

The graphical **PHA view** is preserved in this package as:

- **Host data layer** (`lib/index.js`): same-origin read-only routes under `/pha/*`
  (`/pha/documents`, `/pha/document`, `/pha/page`, `/pha/search`, `/pha/records`,
  `/pha/recordcounts`, `/pha/status`, `/pha/archive`), plus the page image as **binary**
  at `/pha/render` (`/pha/pageImage`,
  the older base64 data-URL form, is kept for a client bundle cached before it), and
  `/pha/source`, which launches a document's **original** (PDF / image / folder of page
  images) in the OS-default app through `pha open --source`.
- **Client module source** (`src/client/index.js`): the PHA conversation view (document
  list + search, a per-document **Pages / Records** switch in a height-resizable page-list panel
  (browse by page or by encoder rows; selecting a record opens its page and shows
  the record(s) for that page as a third reading view beside raw and edited, with
  every record that starts on the page shown) plus an archive-wide **Records** mode with encoder/kind/field filters
  and paging — page reader with raw/edited, side-by-side page image, markdown rendering, draggable splitter, an
  **open the original** button on every document row), registered into
  `conversation.view`, fetching `/pha/*`.

`package.json` already declares the module (`dsh.client` → `./client`) and the `dsh.client`
inject list. The view ships **self-contained**: the browser bundle `lib/client.js` is
committed in this repo, so after install + restart the PHA view appears in the conversation
header (labelled **PHA**), alongside the `pha_*` tools — no harness client build needed on
the end-user machine.

Install + compose + restart (as above), and the harness's `dsh-client-modules` head half
reads `exports["./client"]` → `lib/client.js` and serves it to the browser.

To rebuild the bundle after editing `src/client/index.js` (packaged as
`dsh-pha/scripts/build-client.mjs`, which compiles the module into the harness client
bundle format that calls `window.__ModuleLoader__.load({ id, factory })`):

```sh
node dsh-pha/scripts/build-client.mjs   # -> lib/client.js
```

then commit `lib/client.js` so the change ships.

> [!WARNING]
> The `dsh.client.inject` list is a best-effort guess against the installed version's
> client module contract (`@deepseek-ai/dsh-client-ui-slots`). If the view doesn't mount,
> adjust that inject list to the client APIs the module actually uses; the host data layer
> and tools are independent of it and work regardless.

## Development

- `lib/index.js` is the host plugin (`export { apply, inject, name }`), ESM, no build step.
- `src/client/index.js` is the client module source; it is compiled to `lib/client.js` by
  `scripts/build-client.mjs` (the harness reads the built bundle, not the source). Keep the
  source using a **named** `export const apply`, and edit `src/client/index.js` then re-run
  the script + commit `lib/client.js`.
- The tool bodies mirror the logic proven in the session-scoped prototype; keep the same
  read-only `immutable=1` DB open and the same pha-CLI mutation path.

## Notes / caveats

- `immutable=1` reads the main DB file and ignores any still-uncheckpointed WAL, so during an
  *active* `pha scan` brand-new pages may not appear until pha checkpoints; `pha_search` is
  always current.
- The plugin assumes `pha` is on the harness process's PATH or at a common install location
  (`~/.local/bin/pha`, `/usr/local/bin/pha`, `/opt/homebrew/bin/pha`); adjust the candidate
  list in `lib/index.js` if needed.
