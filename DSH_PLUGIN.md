# DeepSeek Harness plugin for pha — `dsh-pha/`

This repository ships a **DeepSeek Harness plugin** (`dsh-pha/`) that lets a Harness agent
drive the **personal-historical-archive** tool from chat, on any machine that has both
`pha` and a Harness install (download: <https://www.deepseek.com/en/harness/>).

## What you get

- **`pha_*` model tools** (host): `pha_status`, `pha_documents`, `pha_document`,
  `pha_page`, `pha_bib` (one document's bibliographic reference), `pha_search`,
  `pha_records` (browse encoder records with no text query — document/encoder/
  kind/exact-field filters and paging),
  `pha_open` (open a page in the OS-default app so a human can correct the
  library file), `pha_pending` (library corrections not yet imported), `pha_archive`,
  `pha_job_start`, `pha_job_status`, `pha_job_kill` — plus a
  read-only archive accessor (opens `archive.db` with `immutable=1`, the one mode that opens
  this WAL database without `-wal`/`-shm`) and a background job runner for
  `scan/edit/encode/reindex/review/inbox`.
- **A durable data API** for the GUI: same-origin read-only `/pha/*` JSON routes
  (`/pha/documents`, `/pha/document`, `/pha/page`, `/pha/search`, `/pha/records`,
  `/pha/recordcounts`, `/pha/pageImage`,
  `/pha/status`, `/pha/archive`), plus `/pha/source`, which opens a document's original
  PDF / image folder through `pha open --source` — all registered on the harness
  `webServer` service.
- **A PHA conversation view** (a collapsible **collection tree** of the archive with aggregate counts and a list filter, + search, a per-document **Pages / Records** switch in a height-resizable page-list panel
  (browse by page or by encoder rows; selecting a record opens its page and shows
  the record(s) for that page as a third reading view beside raw and edited, with
  every record that starts on the page shown) and an archive-wide Records mode with filters and
  paging, page reader raw/edited, side-by-side
  page image with a link to the same page in the `pha serve` viewer, markdown rendering,
  draggable splitter, an **open** button on every document row that launches the original
  file) as a client module source at `dsh-pha/src/client/index.js`. It is registered into
  `conversation.view` and fetches `/pha/*`.

## Install on a Harness machine

If you do not have the Harness yet, install DeepSeek Harness Desktop (DSH Desktop) first —
<https://www.deepseek.com/en/harness/> (**Download Desktop**) — then restart it once after
this plugin is installed.

See the full step-by-step in [`dsh-pha/README.md`](dsh-pha/README.md). In short:

```sh
# 1. install/update the bundled plugin into the DSH profile(s)
pha view install --profile web
#    omit --profile to update profiles that already have the dsh-pha row

# `pha update` runs this step automatically after updating pha, so normally
# you only need to restart DSH after an update.

# 2. (fallback) manual install into a profile:
# pnpm add /path/to/repo/dsh-pha
# add the composition row (see dsh-pha/cordis.patch.example.yml)

# 3. restart the harness profile
```

The `pha_*` tools and the `/pha/*` API are active straight after install. The **PHA view**
ships self-contained: `dsh-pha/lib/client.js` is the already-built browser bundle, committed
in the repo, so after install + restart the harness serves it (via its `dsh.client` →
`./client` module) and the **PHA** tab appears in the conversation header — no `dev:web`
build needed on the end-user machine. To rebuild it after editing the source, run
`node dsh-pha/scripts/build-client.mjs` and commit `lib/client.js`.

Both documents ship with pha, so an install can read them without this repository:
`pha help view` prints the path of this quick start and names which copy it found
(the archive's, the checkout's, or the installed package's).

## Caveats

- Requires `pha` on PATH (or at `~/.local/bin/pha`, `/usr/local/bin/pha`, `/opt/homebrew/bin/pha`)
  and an archive configured (`pha set archive-dir <path>` or `PHA_ARCHIVE_DIR`). The plugin
  discovers the archive from `pha info --json` at runtime (falling back to
  `pha doctor --json`, then `pha status`).
- Tell the plugin where the **pha project root** is: set `projectRoot` in the row's `config`
  (directory holding `config.yaml` — not the archive data root) or `PHA_HOME` in the harness
  environment. The plugin runs `pha` with that cwd and exports `PHA_HOME` to the child.
  Without it, a built/installed `pha` launched from the harness's empty cwd cannot find
  `config.yaml`, so the PHA view reports no archive. `pha info`'s `configured: false` is
  treated as "no archive" rather than silently accepting the project-root fallback.
- The `dsh.client.inject` list in `dsh-pha/package.json` is a best-effort guess against the
  installed client-module contract; if the view doesn't mount, adjust it. The host tools and
  `/pha/*` API are independent of it.
- `immutable=1` reads the main DB file and ignores any still-uncheckpointed WAL, so during an
  active `pha scan` brand-new pages may appear a moment late; `pha_search` is always current.

See also: `WEB_INTERFACE_PLAN.md` (web UI plan) and `VSCODE_EXTENSION_SPEC.md` (the VS Code
extension equivalent) for the broader interface design.
