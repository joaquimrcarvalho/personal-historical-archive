window.__ModuleLoader__.load({
	id: "@personal-historical-archive/dsh-pha",
	factory: (require) => {
		var module = { exports: {} };
		var exports = module.exports;
		Object.defineProperty(exports, Symbol.toStringTag, { value: "Module" });
let __create = Object.create;
let __defProp = Object.defineProperty;
let __getOwnPropDesc = Object.getOwnPropertyDescriptor;
let __getOwnPropNames = Object.getOwnPropertyNames;
let __getProtoOf = Object.getPrototypeOf;
let __hasOwnProp = Object.prototype.hasOwnProperty;
let __copyProps = (to, from, except, desc) => {
	if (from && (typeof from === "object" || typeof from === "function"))
		for (let keys = __getOwnPropNames(from), i = 0, n = keys.length, key; i < n; i++) {
			key = keys[i];
			if (!__hasOwnProp.call(to, key) && key !== except)
				__defProp(to, key, { get: ((k) => from[k]).bind(null, key), enumerable: !(desc = __getOwnPropDesc(from, key)) || desc.enumerable });
		}
	return to;
};
let __toESM = (mod, isNodeMode, target) => (target = mod != null ? __create(__getProtoOf(mod)) : {}, __copyProps(isNodeMode || !mod || !mod.__esModule ? __defProp(target, "default", { value: mod, enumerable: true }) : target, mod));

let React = require("react");
React = __toESM(React, 1);

// dsh-pha client module — the PHA conversation view.
//
// SOURCE. The deployment's `dev:web` client build bundles this into `lib/client.js`
// (discovered via the package.json `dsh.client` block). Data comes from the same-origin
// `/pha/*` JSON endpoints registered by the host half (lib/index.js).
// Pure link logic for the PHA notes viewer — no imports, no DOM.
//
// Two consumers keep this file honest:
//   * src/client/index.js imports it (scripts/build-client.mjs inlines it into
//     lib/client.js, so the served bundle stays a single dependency-free module);
//   * scripts/check-links.mjs imports it directly and unit-tests every rule.
//
// The rules it encodes are the ones the archive's own documentation promises:
// `[[wikilinks]]`, `[^n]` footnote references, note-relative `.md` links, and the
// `pha cite` viewer URLs (`/doc/<slug>/p<NNN>`) that notes carry as citations.

/** pha's `addresses.doc_slug` rule, reimplemented for the browser.
 *
 *  Mechanical by contract (the Python docstring says so explicitly): drop a
 *  leading `collections/`, drop the file extension, lowercase, fold accents to
 *  ASCII, collapse every run of non-alphanumerics to `-`, trim `-`. No date and
 *  no hash, so a slug survives re-processing. */
function slugifyPath(relPath) {
  const parts = String(relPath == null ? '' : relPath)
    .split('/')
    .filter((p) => p !== '' && p !== '.')
  if (parts.length > 0 && parts[0] === 'collections') parts.shift()
  if (parts.length === 0) return ''
  const last = parts[parts.length - 1]
  const dot = last.lastIndexOf('.')
  if (dot > 0) parts[parts.length - 1] = last.slice(0, dot)
  const text = parts.join('/').toLowerCase().normalize('NFKD').replace(/[\u0300-\u036f]/g, '')
  return text.replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '')
}

/** Slug of one `/pha/documents` row: `dir_path` + `filename`, dropbox-relative. */
function docSlugFor(doc) {
  if (!doc) return ''
  const dir = String(doc.dir_path || '')
  const file = String(doc.filename || '')
  return slugifyPath(dir ? dir + '/' + file : file)
}

/** `[[target#anchor|label]]` -> `{ target, anchor, label }`.
 *
 *  Handles Obsidian's alias (`|`), heading anchor (`#`) and an explicit `.md`
 *  suffix; the viewer addresses notes by name, so the suffix is dropped. */
function parseWikilink(raw) {
  let body = String(raw == null ? '' : raw).trim()
  let label = null
  const bar = body.indexOf('|')
  if (bar >= 0) {
    label = body.slice(bar + 1).trim()
    body = body.slice(0, bar).trim()
  }
  let anchor = null
  const hash = body.indexOf('#')
  if (hash >= 0) {
    anchor = body.slice(hash + 1).trim() || null
    body = body.slice(0, hash).trim()
  }
  body = body.replace(/\.md$/i, '')
  const text = label && label.length > 0 ? label : body
  return { target: body, anchor, label: text || String(raw == null ? '' : raw) }
}

/** Matching key for a note name or wikilink target: case-insensitive, and
 *  spaces/underscores/hyphens all become one `-`, so `[[the strait]]`,
 *  `[[The_Strait]]` and `the-strait` resolve to the same note. */
function foldNoteKey(name) {
  return String(name == null ? '' : name)
    .trim()
    .replace(/\.md$/i, '')
    .toLowerCase()
    .normalize('NFKD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[\s_]+/g, '-')
    .replace(/-+/g, '-')
}

/** Resolve a wikilink target against the known note names (null = unresolved).
 *
 *  Three passes: exact, folded (case/spacing), then slug-equal — which is what
 *  makes `[[malaca trade]]` find `malaca-trade.md`. */
function resolveNoteName(target, names) {
  const key = foldNoteKey(target)
  if (key === '') return null
  const list = names || []
  for (const n of list) if (String(n) === String(target)) return n
  for (const n of list) if (foldNoteKey(n) === key) return n
  for (const n of list) if (slugifyPath(String(n)) === key) return n
  return null
}

/** Classify a markdown link destination.
 *
 *  - `anchor`   → `#id`, scroll inside the current note
 *  - `citation` → `/doc/<slug>/p<NNN>` (or the `/doc/<slug>/` overview): the page
 *                 can be opened INSIDE this view instead of leaving the harness
 *  - `note`     → a relative `….md` link: open that note in the notes viewer
 *  - `external` → anything else (http(s), mailto:, unknown paths): new tab, so
 *                 the harness page is never navigated away from
 */
function classifyLink(url) {
  const raw = String(url == null ? '' : url).trim()
  if (raw === '') return { kind: 'external', href: raw }
  if (raw.charAt(0) === '#') return { kind: 'anchor', id: raw.slice(1) }
  const cite = /(?:^|\/\/[^/]+)?\/doc\/(.+?)(?:\/p(\d+)(\.jpe?g)?)?\/?$/i.exec(raw)
  if (cite && cite[1]) {
    return {
      kind: 'citation',
      slug: cite[1].replace(/\/+$/, ''),
      page: cite[2] === undefined ? null : Number(cite[2]),
      image: cite[3] !== undefined,
      href: raw,
    }
  }
  if (/^[a-z][a-z0-9+.-]*:/i.test(raw) || raw.startsWith('//')) return { kind: 'external', href: raw }
  const md = /^(?:.*\/)?([^/]+)\.md$/i.exec(raw)
  if (md) return { kind: 'note', name: md[1], href: raw }
  return { kind: 'external', href: raw }
}
// Reading-position memory for the PHA view — pure, dependency-free, DOM-free.
//
// The conversation view is unmounted when the reader switches to the Chat tab, and
// React state dies with the component, so the document and page they were reading were
// forgotten. The client keeps a snapshot per session in module memory (page lifetime,
// fresh on reload) and this module owns the two halves of that: what to remember, and
// what to load again when the view comes back. The data itself is never cached here —
// only the selection, so a restored view always reads current text.
//
// scripts/check-view.mjs unit-tests these rules; scripts/build-client.mjs inlines the
// file into lib/client.js (the served bundle stays one dependency-free module).

/** What to remember: the selection (document + page + variant, note, definition, inbox
 *  item, search results), the view preferences, and which branches/sections the reader
 *  opened. The archive-wide Records mode is a reading *position* too, so its mode +
 *  filters come back; its fetched rows never do (they are re-read from the archive,
 *  like every other piece of content). */
function snapshotView(state, ui, nav) {
  const s = state || {}
  const u = ui || {}
  const doc = (s.selectedId === null || s.selectedId === undefined)
    ? null
    : {
        id: s.selectedId,
        page: s.pageReq ? s.pageReq.page : null,
        edited: !!(s.pageReq && s.pageReq.edited),
      }
  return {
    doc: doc,
    note: s.selectedNote ? s.selectedNote.name : null,
    def: s.selectedDef ? { path: s.selectedDef.path } : null,
    inbox: s.inboxSel || null,
    search: (s.searchMode && s.hits) ? { query: s.query || '', hits: s.hits, pageVariant: s.searchPageVariant || null } : null,
    // Only the mode and the filter VALUES: the record rows themselves are content and
    // are out of date the moment an encoder runs again.
    recordsMode: s.recordMode ? { filters: Object.assign({ encoder: '', kind: '', field: '', ignoreCase: false }, s.recordFilters || {}) } : null,
    plain: s.plainOverride === undefined ? null : s.plainOverride,
    ui: {
      textOn: u.textOn !== false,
      showImg: !!u.showImg,
      leftPct: Number(u.leftPct) > 0 ? Number(u.leftPct) : 38,
      mediaPct: Number(u.mediaPct) > 0 ? Number(u.mediaPct) : 45,
      indexPct: Number(u.indexPct) > 0 ? Number(u.indexPct) : 30,
    },
    nav: snapshotNav(nav),
  }
}

/** The left pane's own state: which collection branches are open and which side
 *  sections (notes, definitions, inbox…) the reader expanded. Stored as a sorted path
 *  list so a snapshot compares equal from one render to the next. */
function snapshotNav(nav) {
  const n = nav || {}
  const expanded = Object.keys(n.expanded || {}).filter((path) => !!n.expanded[path]).sort()
  return { expanded: expanded, sections: Object.assign({}, n.sections || {}) }
}

/** Seed the left pane's state from a snapshot: a branch list becomes the lookup the
 *  renderer and the toggles use, and an unknown/legacy snapshot means "all collapsed". */
function seedNav(memory) {
  const n = (memory && memory.nav) || {}
  const expanded = {}
  for (const path of (n.expanded || [])) {
    if (typeof path === 'string' && path) expanded[path] = true
  }
  return { expanded: expanded, sections: Object.assign({}, n.sections || {}) }
}

/** Seed a fresh component state from a snapshot: the *identity* of the selection comes
 *  back synchronously (so nothing flashes empty), while its content is re-fetched by
 *  `restorePlan`. A document opened from search results keeps both. */
function seedState(defaults, memory) {
  const s = Object.assign({}, defaults)
  const m = memory || {}
  if (m.search) {
    s.searchMode = true
    s.hits = m.search.hits || null
    s.query = m.search.query || ''
    s.searchPageVariant = m.search.pageVariant || null
  }
  if (m.doc) {
    s.selectedId = m.doc.id
    s.pageReq = m.doc.page ? { doc: m.doc.id, page: m.doc.page, edited: !!m.doc.edited } : null
  }
  if (m.plain === true || m.plain === false) s.plainOverride = m.plain
  if (m.note) s.noteMode = true
  if (m.def) s.defMode = true
  if (m.inbox) s.inboxSel = m.inbox
  if (m.recordsMode) {
    s.recordMode = true
    s.recordFilters = Object.assign({ encoder: '', kind: '', field: '', ignoreCase: false }, m.recordsMode.filters || {})
    // The rows are reloaded by the view's boot effect; a snapshot never carries them.
    s.records = null
  }
  return s
}

/** Seed the view toggles (they are separate React states). */
function seedUi(memory) {
  const u = (memory && memory.ui) || {}
  return {
    textOn: u.textOn !== false,
    showImg: !!u.showImg,
    leftPct: Number(u.leftPct) > 0 ? Number(u.leftPct) : 38,
    mediaPct: Number(u.mediaPct) > 0 ? Number(u.mediaPct) : 45,
    indexPct: Number(u.indexPct) > 0 ? Number(u.indexPct) : 30,
  }
}

/** What still has to be LOADED for a seeded state; null when nothing does (a restored
 *  search already carries its hits). Only one of these can be the current reading
 *  position, so a document wins over a note or a definition. */
function restorePlan(memory) {
  const m = memory || {}
  if (m.doc) return { kind: 'document', id: m.doc.id, page: m.doc.page, edited: !!m.doc.edited }
  if (m.note) return { kind: 'note', name: m.note }
  if (m.def) return { kind: 'definition', path: m.def.path }
  if (m.inbox) return { kind: 'inbox', sel: m.inbox }
  return null
}
// "Ask about this page" — the context a question carries, as pure text.
//
// The PHA view is a conversation target, so the harness hands it `inputActions` (the
// input shell's actions — the shell itself calls `inputActions.setDraft(draft)`) and
// `useInput` (the input state, with `.draft`). That is enough to put an accurate
// citation of what is on screen into the composer, without any host-side change.
//
// The text is deliberately a *pointer*, not a transcript: the agent has the `pha_page`
// tool (and the citation discipline in AGENTS.md says to recover the full page before
// answering), so naming the exact page and variant is better than pasting text that can
// go stale the moment a historian corrects the page.
//
// scripts/check-view.mjs unit-tests these rules; scripts/build-client.mjs inlines the
// file into lib/client.js.

/** A compact, citation-accurate context header for a question about one page (or one
 *  document when no page is on screen). */
function askContext(info) {
  const i = info || {}
  const hasDoc = i.docId !== null && i.docId !== undefined && i.docId !== ''
  const who = i.filename
    ? String(i.filename) + (hasDoc ? ' (doc ' + i.docId + ')' : '')
    : (hasDoc ? 'doc ' + i.docId : 'the archive')
  const variant = i.variant
    ? ' — ' + i.variant + (i.editor ? ' (' + i.editor + ')' : '') + ' variant'
    : ''
  const lines = ['Context: ' + who + (i.page ? ', page ' + i.page : '') + variant]
  if (i.reference) {
    lines.push('Reference: ' + String(i.reference).trim()
      + (i.unverified ? ' [unverified reference — confirm it before citing]' : ''))
  }
  if (i.page && hasDoc) {
    lines.push('Read the full page with `pha page ' + i.docId + ' ' + i.page
      + (i.variant === 'edited' ? ' --edited' : '') + '` (or the pha_page tool).')
  } else if (hasDoc) {
    lines.push('Read the document with `pha document ' + i.docId + '` (or the pha_document tool).')
  }
  return lines.join('\n')
}

/** Draft text: the context above an empty draft, or appended below what the reader has
 *  already typed (never clobbering it), with room to keep typing either way. */
function mergeDraft(existing, context) {
  const e = String(existing == null ? '' : existing)
  if (e.trim() === '') return context + '\n\n'
  return e.replace(/\s+$/, '') + '\n\n' + context + '\n\n'
}
// What the PHA view's search box means — pure, dependency-free.
//
// Archive feedback and notes name documents by NUMBER ("doc #18", "pha page 18 74"), and
// that number is the primary key in every pha command, so the view accepts it directly:
// `#18` addresses a document instead of running a full-text search. Bare digits stay a
// search — a year like `1553` or a page count is a perfectly good query.
//
// scripts/check-view.mjs unit-tests the rule; scripts/build-client.mjs inlines this file
// into lib/client.js.

/** The document number a query addresses, or null when it is an ordinary search.
 *  Accepts `#18`, `# 18` and surrounding whitespace; nothing else. */
function parseNumberQuery(text) {
  const m = /^#\s*(\d+)$/.exec(String(text == null ? '' : text).trim())
  if (m === null) return null
  const n = Number(m[1])
  return Number.isSafeInteger(n) && n > 0 ? n : null
}

/** The badge a document row shows — the number every pha command and every piece of
 *  feedback uses to name it. */
function docNumberLabel(id) {
  const n = Number(id)
  return Number.isSafeInteger(n) && n > 0 ? '#' + n : ''
}
// The left pane's collection tree — pure, dependency-free, DOM-free.
//
// A document's `dir_path` is the dropbox-relative folder it lives in
// ("collections/reference-works/backer-sommervogel"). The archive has exactly one
// `collections/` root, so that first segment is dropped from the tree's labels and
// levels: the visible top level is the collection itself. Every folder becomes a
// branch with the documents that sit directly in it, an aggregate count for its whole
// subtree, and a filter that keeps a branch whenever anything under it matches.
//
// The view renders these entries; it never re-derives structure from raw docs.
// scripts/check-view.mjs unit-tests the rules; scripts/build-client.mjs inlines this
// file into lib/client.js.

const COLLECTIONS_ROOT = 'collections'
const ROOT_LABEL = '(archive root)'

function normDir(value) {
  return String(value == null ? '' : value).replace(/\\/g, '/').replace(/^\/+|\/+$/g, '')
}

function segmentsOf(dirPath) {
  const segs = normDir(dirPath).split('/').filter(Boolean)
  if (segs.length && segs[0] === COLLECTIONS_ROOT) segs.shift()
  return segs
}

function isUnderCollections(full) {
  return full === COLLECTIONS_ROOT || full.indexOf(COLLECTIONS_ROOT + '/') === 0
}

const byLabel = (a, b) => String(a.name || '').localeCompare(String(b.name || ''), undefined, { sensitivity: 'base' })
const byFilename = (a, b) => String(a.filename || '').localeCompare(String(b.filename || ''), undefined, { sensitivity: 'base' })

/**
 * Build the branch tree from `/pha/documents` rows.
 *
 * A node is `{ path, name, displayPath, docs, children, count, pages }`:
 * - `path` is the full folder path (`collections/academic-works`) and the stable key;
 * - `name` is the label shown (the last segment, or a root label for loose documents);
 * - `count`/`pages` aggregate the whole subtree, sorted children first.
 *
 * Documents whose folder is the `collections/` root itself (or the dropbox root) hang
 * off a single root node, so they are never silently dropped.
 */
function buildDocTree(docs) {
  const roots = []
  let totalDocs = 0
  let totalPages = 0

  for (const doc of (docs || [])) {
    if (!doc) continue
    const full = normDir(doc.dir_path)
    const segs = segmentsOf(full)
    let level = roots
    let node = null
    let prefix = isUnderCollections(full) ? COLLECTIONS_ROOT : ''

    for (let i = 0; i < segs.length; i++) {
      const seg = segs[i]
      prefix = prefix ? prefix + '/' + seg : seg
      let next = level.find((n) => n.path === prefix)
      if (!next) {
        next = {
          path: prefix,
          name: seg,
          displayPath: segs.slice(0, i + 1).join('/'),
          docs: [],
          children: [],
          count: 0,
          pages: 0,
        }
        level.push(next)
      }
      node = next
      level = next.children
    }

    if (!node) {
      // A document parked directly in `collections/` or in the dropbox root.
      const path = full || ''
      let holder = roots.find((n) => n.path === path)
      if (!holder) {
        holder = {
          path,
          name: full === COLLECTIONS_ROOT ? COLLECTIONS_ROOT : ROOT_LABEL,
          displayPath: '',
          docs: [],
          children: [],
          count: 0,
          pages: 0,
        }
        roots.push(holder)
      }
      node = holder
    }

    node.docs.push(doc)
    totalDocs += 1
    totalPages += Number(doc.page_count) || 0
  }

  const finish = (node) => {
    node.children.sort(byLabel)
    node.docs.sort(byFilename)
    let count = node.docs.length
    let pages = 0
    for (const d of node.docs) pages += Number(d.page_count) || 0
    for (const child of node.children) {
      finish(child)
      count += child.count
      pages += child.pages
    }
    node.count = count
    node.pages = pages
  }
  roots.sort(byLabel)
  roots.forEach(finish)
  return { roots, totalDocs, totalPages }
}

/** The branch paths that must be open to see a document living in `dirPath`, outermost
 *  first. A document directly in a collection needs that collection open; a document at
 *  the dropbox root needs nothing. */
function branchChain(dirPath) {
  const full = normDir(dirPath)
  const segs = segmentsOf(full)
  const chain = []
  let prefix = isUnderCollections(full) ? COLLECTIONS_ROOT : ''
  for (const seg of segs) {
    prefix = prefix ? prefix + '/' + seg : seg
    chain.push(prefix)
  }
  if (!chain.length && full) chain.push(full)
  return chain
}

/** Every branch path under `roots` (for "expand all"). */
function allBranchPaths(roots) {
  const out = []
  const walk = (nodes) => {
    for (const node of (nodes || [])) {
      out.push(node.path)
      walk(node.children)
    }
  }
  walk(roots)
  return out
}

/** Entries for an unfiltered tree: the same shape `filterDocTree` returns, so the
 *  renderer has one code path. */
function treeEntries(roots) {
  return (roots || []).map((node) => ({
    node,
    all: false,
    docs: node.docs,
    children: treeEntries(node.children),
    matchCount: node.count,
  }))
}

/** Keep the branches that lead to a match.
 *
 *  - `opts.docId` (from `#18`) matches one document by number and nothing by name;
 *  - otherwise a branch whose label or display path contains `query` is matched
 *    WHOLE (every document under it), and any other branch keeps only the matching
 *    documents/children below it.
 *
 *  Returns null for an empty filter, so the caller keeps the unfiltered entries.
 */
function filterDocTree(roots, query, opts) {
  const o = opts || {}
  // Accept a path typed with its root ("collections/reference-works"): the prefix is
  // not part of a node's display path, and matching it literally would match everything.
  const q = String(query == null ? '' : query).trim().toLowerCase().replace(/^collections\//, '')
  const docId = Number.isSafeInteger(o.docId) && o.docId > 0 ? o.docId : null
  if (!q && docId === null) return null

  const docMatches = (doc) => (docId !== null
    ? Number(doc.id) === docId
    : String(doc.filename || '').toLowerCase().indexOf(q) !== -1)
  const branchMatches = (node) => docId === null && (
    String(node.name || '').toLowerCase().indexOf(q) !== -1 ||
    String(node.displayPath || '').toLowerCase().indexOf(q) !== -1)

  const walk = (node) => {
    const all = branchMatches(node)
    const docs = all ? node.docs.slice() : node.docs.filter(docMatches)
    const children = node.children.map(walk).filter(Boolean)
    if (!all && !docs.length && !children.length) return null
    const matchCount = all
      ? node.count
      : docs.length + children.reduce((sum, child) => sum + child.matchCount, 0)
    return { node, all, docs, children, matchCount }
  }

  return (roots || []).map(walk).filter(Boolean)
}

/** How many documents a filtered or unfiltered entry list stands for. */
function matchedDocCount(entries) {
  return (entries || []).reduce((sum, entry) => sum + (Number(entry && entry.matchCount) || 0), 0)
}
// The view's sections, derived from `pha status --json` — pure, dependency-free.
//
// `pha status` is the archive's own answer to "what is in the dropbox but not in the
// archive yet" and "what is parked in the inbox": it applies the CLI's rules (a
// directory-of-images counts as ONE document, sidecars are not documents, the inbox is
// excluded from the dropbox walk). The view renders those two lists and must not invent
// a second definition of them, so this module only *shapes* the status payload — no
// filesystem walking, no counting of its own.
//
// scripts/check-view.mjs unit-tests it; scripts/build-client.mjs inlines it.

function shortLabel(dirPath, rootLabel) {
  const dir = String(dirPath == null ? '' : dirPath)
  if (dir === '' || dir === '(root)' || dir === '(inbox root)') return rootLabel
  return dir.replace(/^collections\//, '')
}

function kindOf(name) {
  const m = /\.([A-Za-z0-9]+)$/.exec(String(name || ''))
  return m ? m[1].toLowerCase() : 'file'
}

/** Shape one status group list (`unscanned` / `in_inbox`) for the view: a collection
 *  row with its documents, and the relative path the CLI would act on
 *  (`pha inbox --move <rel_path>`; '' means the whole thing). */
function groups(rows, rootLabel) {
  return (rows || []).map((g) => {
    const dir = String((g && g.dir_path) || '')
    const root = dir === '' || dir === '(root)' || dir === '(inbox root)'
    const base = root ? '' : dir
    const names = (g && g.documents) || []
    return {
      rel_path: base,
      label: shortLabel(dir, rootLabel),
      count: typeof g.count === 'number' ? g.count : names.length,
      units: names.map((name) => ({
        rel_path: base ? base + '/' + name : name,
        name: name,
        kind: kindOf(name),
      })),
    }
  })
}

/** Dropbox items with no database row — "new", never scanned. */
function statusUnscanned(status) {
  return groups(status && status.unscanned, '(dropbox root)')
}

/** Documents parked on hold in the inbox. */
function statusInbox(status) {
  return groups(status && status.in_inbox, '(inbox root)')
}

/** A message asking for the new items to be scanned — drafted into the composer (the
 *  view never starts a scan itself: it takes a model-server lock). */
function scanRequestText(status) {
  const items = statusUnscanned(status)
  const total = items.reduce((n, g) => n + g.count, 0)
  if (total === 0) return ''
  const list = items.map((g) => g.label + ' (' + g.count + ')').join(', ')
  return 'Scan the dropbox items that are not in the archive yet — ' + total
    + ' document(s): ' + list + '.'
}
async function get(path) {
  const res = await fetch(path)
  return await res.json()
}

// The inbox move is the one mutating call; the host route only accepts POST.
async function post(path) {
  const res = await fetch(path, { method: 'POST' })
  return await res.json()
}

// A bibliography record is a dataclass dump: scalars, lists of {name, role} and nested
// objects. Flatten one field to a display string (null when it says nothing).
function bibFieldValue(v) {
  if (v === null || v === undefined || v === '') return null
  if (Array.isArray(v)) {
    const parts = v.map((x) => (x && typeof x === 'object')
      ? [x.name || x.value || x.title, x.role || x.type].filter(Boolean).join(' ')
      : String(x)).filter(Boolean)
    return parts.length ? parts.join('; ') : null
  }
  if (typeof v === 'object') {
    const parts = Object.keys(v)
      .map((k) => (v[k] === null || v[k] === undefined || v[k] === '' ? null : k + ': ' + v[k]))
      .filter(Boolean)
    return parts.length ? parts.join(', ') : null
  }
  return String(v)
}

function fmtBytes(n) {
  const v = Number(n) || 0
  if (v < 1024) return v + ' B'
  if (v < 1024 * 1024) return (v / 1024).toFixed(v < 10240 ? 1 : 0) + ' kB'
  return (v / (1024 * 1024)).toFixed(1) + ' MB'
}

// ---- compact markdown -> React (headings, lists, tables, footnotes w/ caret, wikilinks)
function inline(t, o) {
  const out = []
  // Normalize LaTeX-style \\(^{n}\\) / \\(_{n}\\) to $^{n}$ / $_{n}$ so they render as sup/sub.
  let s = String(t == null ? '' : t)
  s = s.split('\\(').join('$')
  s = s.split('\\)').join('$')
  t = s
  const re = /(!\[([^\]]*)\]\(([^)\s]+)\)|\*\*[^*]+\*\*|__[^_]+__|\*[^*\n]+\*|_[^_\n]+_|`[^`\n]+`|~~[^~\n]+~~|\[\[([^\]]+)\]\]|\[\^(\d+)\]|\[([^\]]+)\]\(([^)]+)\)|\$[\^_]\{[^}]*\}\$)/g
  let last = 0
  let m
  while ((m = re.exec(t))) {
    if (m.index > last) out.push(t.slice(last, m.index))
    const tok = m[0]
    if (tok.startsWith('**') && tok.endsWith('**')) out.push(React.createElement('strong', null, tok.slice(2, -2)))
    else if (tok.startsWith('__') && tok.endsWith('__')) out.push(React.createElement('strong', null, tok.slice(2, -2)))
    else if (tok.startsWith('`') && tok.endsWith('`')) out.push(React.createElement('code', null, tok.slice(1, -1)))
    else if (tok.startsWith('~~') && tok.endsWith('~~')) out.push(React.createElement('del', null, tok.slice(2, -2)))
    else if (tok.startsWith('![')) {
      // A markdown image embed — `![](http://127.0.0.1:8765/doc/<slug>/p437.jpg)`, the
      // form notes/README.md tells the owner to use for a picture that belongs inline.
      // Without this branch the `!` stayed as literal text and the rest rendered as a
      // plain link, so an embedded picture showed up as "!" followed by a link.
      const im = tok.match(/^!\[([^\]]*)\]\(([^)\s]+)\)$/)
      const local = im && o.imageSrc ? o.imageSrc(classifyLink(im[2])) : null
      out.push(im
        ? React.createElement('img', {
            className: 'pha-md-img',
            src: local || im[2],
            alt: im[1] || '',
            loading: 'lazy',
            key: 'imd' + m.index,
          })
        : tok)
    } else if (tok.startsWith('[[')) {
      // [[Note]] · [[Note|label]] · [[Note#Heading]] · [[Note.md]] — resolved against
      // the note list when we have it, so a miss renders as a dangling link instead of
      // failing silently on click.
      const w = parseWikilink(tok.slice(2, -2))
      const known = o.noteNames
      const resolved = known && known.length ? resolveNoteName(w.target, known) : null
      const dangling = !!(known && known.length && !resolved)
      const target = resolved || w.target
      const title = (dangling ? 'no note named ' + w.target + ' — click to look for it' : 'note: ' + target)
        + (w.anchor ? ' #' + w.anchor : '')
      // Outside the notes viewer (a definition body, a page's edited text) there is no
      // note context to open: show the wikilink as text rather than a dead link.
      out.push(o.onNote
        ? React.createElement('a', {
            className: 'pha-note-link' + (dangling ? ' dangling' : ''),
            title,
            key: 'wl' + m.index,
            onClick: (ev) => { if (ev && ev.preventDefault) ev.preventDefault(); o.onNote(target, w.anchor) },
          }, w.label)
        : React.createElement('span', { className: 'pha-note-link', title, key: 'wl' + m.index }, w.label))
    } else if (tok.startsWith('[^')) {
      const n = tok.slice(2, -1)
      out.push(React.createElement('sup', { id: 'fnref-' + n, key: 'fnr' + n },
        React.createElement('a', {
          href: '#fn-' + n,
          onClick: (ev) => { if (o.onAnchor) { ev.preventDefault(); o.onAnchor('fn-' + n) } },
        }, n)))
    } else if (tok.startsWith('[')) {
      const nm = tok.match(/^\[([^\]]+)\]\(([^)]+)\)$/)
      if (!nm) out.push(tok)
      else {
        const label = nm[1]
        const href = nm[2].trim()
        const c = classifyLink(href)
        const key = 'md' + m.index
        if (c.kind === 'anchor') {
          // Same-page jumps never leave the harness, with or without a scroll handler.
          out.push(React.createElement('a', {
            href,
            key,
            onClick: o.onAnchor ? (ev) => { ev.preventDefault(); o.onAnchor(c.id) } : undefined,
          }, label))
        } else if (c.kind === 'citation') {
          // A `pha cite` footnote carries a real address: the page on the pha serve viewer.
          // A plain click follows it (a new tab, exactly what Obsidian does with the same
          // note) and ⌘/Ctrl-click opens the page in THIS view instead — image + text, and
          // no server needed. The href is always the honest URL, so middle-click works too.
          const pageTag = c.page === null ? 'the document' : 'p.' + c.page
          out.push(React.createElement('a', {
            className: 'pha-page-link',
            href,
            target: '_blank',
            rel: 'noopener noreferrer',
            key,
            title: pageTag + ' — opens ' + href
              + (o.onCitation ? ' · ⌘/Ctrl-click to read it in this view' : ''),
            onClick: o.onCitation
              ? (ev) => { if (ev.metaKey || ev.ctrlKey) { ev.preventDefault(); o.onCitation(c) } }
              : undefined,
          }, label, c.page === null ? null : React.createElement('span', { className: 'pha-link-tag' }, 'p.' + c.page)))
        } else if (c.kind === 'note' && o.onNote) {
          out.push(React.createElement('a', {
            className: 'pha-note-link',
            href,
            key,
            title: 'note: ' + c.name,
            onClick: (ev) => { ev.preventDefault(); o.onNote(c.name, null) },
          }, label))
        } else {
          // Everything else leaves the app: a new tab keeps the harness page — and this
          // conversation — exactly where it is.
          out.push(React.createElement('a', {
            className: 'pha-ext-link',
            href: c.href,
            target: '_blank',
            rel: 'noopener noreferrer',
            title: c.href,
            key,
          }, label, React.createElement('span', { className: 'pha-ext-mark' }, '↗')))
        }
      }
    } else if (tok.startsWith('$')) {
      const sc = tok.match(/^\$([\^_])\{(.*)\}\$$/)
      out.push(sc ? React.createElement(sc[1] === '^' ? 'sup' : 'sub', null, sc[2]) : tok)
    } else if ((tok.startsWith('*') && tok.endsWith('*')) || (tok.startsWith('_') && tok.endsWith('_'))) {
      out.push(React.createElement('em', null, tok.slice(1, -1)))
    } else out.push(tok)
    last = re.lastIndex
  }
  if (last < t.length) out.push(t.slice(last))
  return out
}

function renderMd(text, opts) {
  const o = opts || {}
  if (o.renderFootnotes === undefined) o.renderFootnotes = true
  if (o.footnotes === undefined) o.footnotes = {}
  const lines = String(text || '').replace(/\r\n?/g, '\n').split('\n')
  const blocks = []
  const headingIds = {}
  // Headings carry a stable id so `[[Note#Heading]]` and `[text](#Heading)` can land
  // on a section; duplicates get a numeric suffix.
  const headingIdFor = (text) => {
    const base = 'h-' + (slugifyPath(text) || 'section')
    if (headingIds[base] === undefined) { headingIds[base] = 1; return base }
    headingIds[base] += 1
    return base + '-' + headingIds[base]
  }
  let i = 0
  let para = []
  const flushPara = () => { if (para.length) { blocks.push(React.createElement('p', null, inline(para.join(' '), o))); para = [] } }
  let footnotesFlushed = false
  const flushFootnotes = () => {
    if (footnotesFlushed) return
    footnotesFlushed = true
    const fids = Object.keys(o.footnotes)
    if (!fids.length || !o.renderFootnotes) return
    const kids = [React.createElement('div', { className: 'pha-fn-h' }, 'Footnotes')]
    for (const id of fids) {
      kids.push(React.createElement('p', { className: 'pha-fn', key: id, id: 'fn-' + id },
        React.createElement('span', { className: 'pha-fn-num' }, '[' + id + '] '),
        ...inline(o.footnotes[id], o),
        React.createElement('a', {
          className: 'pha-fn-back',
          href: '#fnref-' + id,
          title: 'back to the reference',
          onClick: (ev) => { if (o.onAnchor) { ev.preventDefault(); o.onAnchor('fnref-' + id) } },
        }, '↩'),
      ))
    }
    blocks.push(React.createElement('section', { className: 'pha-footnotes' }, kids))
  }
  while (i < lines.length) {
    const line = lines[i]
    const trimmed = line.trim()
    if (trimmed === '') { flushPara(); if (Object.keys(o.footnotes).length) flushFootnotes(); i++; continue }
    const fn = trimmed.match(/^\[\^(\d+)\]\s*:\s*(.*)$/)
    if (fn && !trimmed.startsWith('|')) { o.footnotes[fn[1]] = fn[2]; i++; continue }
    const BS = String.fromCharCode(92)
    if (trimmed.charAt(0) === BS && trimmed.charAt(1) === '(' && trimmed.charAt(2) === '^') {
      const restIn = trimmed.slice(3)
      if (restIn.charAt(0) === '{') {
        const close = restIn.indexOf('}')
        if (close > 0) {
          const num = restIn.slice(1, close)
          const after = restIn.slice(close + 1)
          if (after.charAt(0) === BS && after.charAt(1) === ')') {
            o.footnotes[num] = after.slice(2).trim()
            i++
            continue
          }
        }
      }
    }
    if (trimmed.startsWith('```')) {
      flushPara(); const code = []; i++
      while (i < lines.length && !lines[i].trim().startsWith('```')) { code.push(lines[i]); i++ }
      i++
      blocks.push(React.createElement('pre', { className: 'pha-md-code' }, code.join('\n')))
      continue
    }
    if (/^(-{3,}|\*{3,}|_{3,})$/.test(trimmed)) { flushPara(); blocks.push(React.createElement('hr')); i++; continue }
    const h = trimmed.match(/^(#{1,6})\s+(.*)$/)
    if (h) {
      flushPara()
      blocks.push(React.createElement('h' + Math.min(6, h[1].length), { id: headingIdFor(h[2]) }, inline(h[2], o)))
      i++
      continue
    }
    const bq = trimmed.match(/^>\s?(.*)$/)
    if (bq) { flushPara(); blocks.push(React.createElement('blockquote', null, inline(bq[1], o))); i++; continue }
    if (trimmed.startsWith('|') && lines[i + 1] && lines[i + 1].trim().match(/^\|[\s:|\-]+\|$/)) {
      flushPara(); const rows = []
      while (i < lines.length && lines[i].trim().startsWith('|')) { rows.push(lines[i]); i++ }
      const parseRow = (r) => r.trim().replace(/^\||\|$/g, '').split('|').map((c) => c.trim())
      const header = parseRow(rows[0])
      const bodyRows = rows.slice(1).filter((r) => !/^\|[\s:|\-]+\|$/.test(r.trim())).map((r) => parseRow(r))
      blocks.push(React.createElement('table', { className: 'pha-md-table' },
        React.createElement('thead', null, React.createElement('tr', null, header.map((c, k) => React.createElement('th', { key: k }, inline(c, o))))),
        React.createElement('tbody', null, bodyRows.map((r, ri) => React.createElement('tr', { key: ri }, r.map((c, ci) => React.createElement('td', { key: ci }, inline(c, o)))))),
      ))
      continue
    }
    const ul = trimmed.match(/^([-*+])\s+(.*)$/)
    const ol = trimmed.match(/^(\d+)[.)]\s+(.*)$/)
    if (ul || ol) {
      flushPara(); const isOl = !ul; const items = []
      while (i < lines.length) {
        const ln = lines[i].trim()
        const m1 = ln.match(/^([-*+])\s+(.*)$/)
        const m2 = ln.match(/^(\d+)[.)]\s+(.*)$/)
        if (isOl && m2) { items.push(m2[2]); i++; continue }
        if (!isOl && m1) { items.push(m1[2]); i++; continue }
        break
      }
      blocks.push(React.createElement(isOl ? 'ol' : 'ul', null, items.map((it, k) => React.createElement('li', { key: k }, inline(it, o)))))
      continue
    }
    para.push(trimmed)
    i++
  }
  flushPara()
  flushFootnotes()
  return blocks
}

// Split a definition file into its YAML front matter (the interface/config keys)
// and its markdown body, so the view can show the config verbatim and render the
// prose (palaeographer / editor rules are markdown).
function splitFront(text) {
  const m = String(text || '').match(/^---\n([\s\S]*?)\n---\n?/)
  return m
    ? { front: m[1], body: String(text).slice(m[0].length) }
    : { front: null, body: String(text || '') }
}

function renderNote(content, linkOpts) {
  const o = Object.assign({ footnotes: {}, renderFootnotes: true }, linkOpts || {})
  let body = String(content || '')
  let title = null
  const fm = body.match(/^---\n([\s\S]*?)\n---\n?/)
  if (fm) {
    const t = fm[1].match(/^title:\s*(.+)$/m)
    if (t) title = t[1].replace(/^["']|["']$/g, '')
    body = body.slice(fm[0].length)
  }
  return React.createElement('div', { className: 'pha-md' },
    title ? React.createElement('h1', null, title) : null,
    renderMd(body, o),
  )
}

const CSS = [
  '.pha-root{display:flex;flex-direction:column;flex:1 1 auto;min-height:0;overflow:hidden;font-size:13px;color:var(--dsw-alias-label-primary,inherit);background:var(--dsw-alias-bg-base,transparent)}',
  '.pha-top{display:flex;flex-wrap:wrap;gap:8px;align-items:center;padding:10px 12px;border-bottom:1px solid var(--dsw-alias-border-l1,#333);flex:0 0 auto}',
  '.pha-title{font-weight:600;font-size:13px}', '.pha-muted{opacity:.6;font-size:12px}',
  '.pha-main{flex:1 1 0;display:flex;min-height:0;overflow:hidden}',
  '.pha-left{min-width:200px;max-width:72%;overflow:auto;overscroll-behavior:contain;padding:8px;flex:0 0 auto}',
  '.pha-search{display:flex;gap:6px;align-items:center;padding:0 0 6px;border-bottom:1px solid var(--dsw-alias-border-l1,#333);position:sticky;top:0;background:var(--dsw-alias-bg-base,transparent);z-index:2}',
  '.pha-split{width:6px;flex:0 0 6px;cursor:col-resize;background:var(--dsw-alias-border-l1,#333);touch-action:none}',
  '.pha-split:hover,.pha-split.drag{background:var(--dsw-alias-brand-primary,#0b5fff)}',
  '.pha-right{flex:1;min-width:0;overflow:hidden;overscroll-behavior:contain;padding:12px;display:flex;flex-direction:column;gap:10px}',
  // Below the document header: a height-resizable index panel (page list or record list)
  // over the reading pane. The panel is a real, allocated space, never a shrunk flex item.
  '.pha-body{flex:1;min-height:0;display:flex;flex-direction:column;gap:4px}',
  '.pha-index{flex:0 0 auto;min-height:64px;display:flex;flex-direction:column;gap:4px;overflow:hidden}',
  '.pha-list-pane{flex:1;min-height:0;overflow:auto;overscroll-behavior:contain}',
  '.pha-hsplit{height:6px;flex:0 0 6px;cursor:row-resize;background:var(--dsw-alias-border-l1,#333);border-radius:3px;touch-action:none}',
  '.pha-hsplit:hover,.pha-hsplit.drag{background:var(--dsw-alias-brand-primary,#0b5fff)}',
  '.pha-reading{flex:1;min-height:0;overflow:auto;overscroll-behavior:contain;display:flex;flex-direction:column;gap:10px}',
  '.pha-group{margin-bottom:10px}',
  '.pha-group-h{font-weight:700;font-size:11px;text-transform:uppercase;letter-spacing:.05em;padding:4px 2px;color:var(--dsw-alias-label-secondary,inherit)}',
  // The left pane's collection tree: one row per folder, nesting by indentation, the
  // subtree's document count on the right, and a caret that only toggles the branch.
  '.pha-tree{margin:0 0 2px}',
  '.pha-tree-head{display:flex;align-items:center;gap:4px}',
  '.pha-tree-title{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
  '.pha-tree-head .pha-spacer{flex:1 1 auto}',
  '.pha-tree-tools{display:flex;gap:4px;align-items:center;flex:0 0 auto}',
  '.pha-tree-head .pha-btn{text-transform:none;letter-spacing:0}',
  '.pha-branch{display:flex;align-items:center;gap:5px;padding:4px 6px;border-radius:6px;cursor:pointer;border:1px solid transparent;font-size:12px}',
  '.pha-branch:hover{background:var(--dsw-alias-bg-layer-1,#f2f2f2)}',
  '.pha-branch-name{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600}',
  '.pha-branch-count{flex:0 0 auto;font-size:10px;opacity:.55;font-variant-numeric:tabular-nums}',
  '.pha-caret{flex:0 0 12px;width:12px;text-align:center;font-size:10px;opacity:.65;user-select:none}',
  '.pha-filter-row{display:flex;gap:4px;align-items:center;margin:0 0 6px}',
  '.pha-group-toggle{display:flex;align-items:center;gap:4px;cursor:pointer;user-select:none}',
  '.pha-group-toggle:hover{color:var(--dsw-alias-label-primary,inherit)}',
  '.pha-doc{display:flex;align-items:center;gap:6px;padding:5px 6px;border-radius:6px;cursor:pointer;border:1px solid transparent}',
  '.pha-doc:hover{background:var(--dsw-alias-bg-layer-1,#f2f2f2)}',
  '.pha-doc.sel{background:var(--dsw-alias-bg-layer-2,#e8e8e8);border-color:var(--dsw-alias-border-l2,#999)}',
  '.pha-doc.sub{padding-left:22px}',
  '.pha-doc.static{cursor:default}',
  '.pha-doc-id{flex:0 0 auto;min-width:30px;text-align:right;font-size:11px;opacity:.55;font-variant-numeric:tabular-nums}',
  '.pha-ref{margin:3px 0 0;font-size:12.5px;line-height:1.4;color:var(--dsw-alias-label-secondary,inherit)}',
  '.pha-bib{border:1px solid var(--dsw-alias-border-l1,#333);border-radius:6px;padding:8px 10px;font-size:12px}',
  '.pha-bib-table{border-collapse:collapse;margin-top:6px}',
  '.pha-bib-table td{vertical-align:top;padding:1px 8px 1px 0;line-height:1.45}',
  '.pha-bib-k{opacity:.6;white-space:nowrap}',
  '.pha-doc-name{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}',
  '.pha-doc-meta{font-size:11px;opacity:.6;white-space:nowrap}',
  '.pha-chip{font-size:10px;padding:1px 6px;border-radius:10px;border:1px solid var(--dsw-alias-border-l2,#777);white-space:nowrap}',
  '.pha-chip.ok{border-color:transparent;background:color-mix(in srgb,var(--dsw-alias-state-success-primary,#2f9e44) 18%,transparent);color:var(--dsw-alias-state-success-primary,#2f9e44)}',
  '.pha-chip.busy{border-color:transparent;background:color-mix(in srgb,var(--dsw-alias-state-warn-primary,#e8890c) 18%,transparent);color:var(--dsw-alias-state-warn-primary,#e8890c)}',
  '.pha-chip.bad{border-color:transparent;background:color-mix(in srgb,var(--dsw-alias-state-error-primary,#e03131) 18%,transparent);color:var(--dsw-alias-state-error-primary,#e03131)}',
  '.pha-chip.dim{opacity:.6}',
  '.pha-chip.rec{border-color:transparent;margin-left:3px;background:color-mix(in srgb,var(--dsw-alias-brand-primary,#0b5fff) 16%,transparent);color:var(--dsw-alias-brand-primary,#0b5fff);font-size:10px;padding:1px 6px}',
  '.pha-btn{font:inherit;font-size:12px;padding:3px 9px;border-radius:6px;border:1px solid var(--dsw-alias-border-l2,#666);background:var(--dsw-alias-bg-layer-1,#fff);color:var(--dsw-alias-label-primary,inherit);cursor:pointer}',
  '.pha-btn:hover{filter:brightness(1.08)}',
  '.pha-btn.primary{border-color:transparent;background:var(--dsw-alias-brand-primary,#0b5fff);color:#fff}',
  '.pha-btn.on{border-color:transparent;background:var(--dsw-alias-state-warn-primary,#e8890c);color:#fff}',
  '.pha-btn.small{padding:1px 7px;font-size:11px}',
  '.pha-btn[disabled]{opacity:.45;cursor:not-allowed}',
  // The row-level "open the original" button: small and quiet until the row is hovered,
  // so the document list keeps its reading rhythm but the action is still right there.
  '.pha-btn.pha-open-src{flex:0 0 auto;padding:0 6px;font-size:10px;opacity:.55}',
  '.pha-doc:hover .pha-btn.pha-open-src,.pha-doc.sel .pha-btn.pha-open-src{opacity:1}',
  '.pha-spacer{flex:1 1 auto}',
  '.pha-err{color:var(--dsw-alias-state-error-primary,#e03131);font-size:12px;line-height:1.45}',
  '.pha-input{font:inherit;font-size:12px;padding:3px 8px;border-radius:6px;border:1px solid var(--dsw-alias-border-l2,#666);background:var(--dsw-alias-bg-layer-1,#fff);color:inherit;flex:1;min-width:120px}',
  '.pha-pre{white-space:pre-wrap;word-break:break-word;font-family:ui-monospace,Menlo,monospace;font-size:12px;line-height:1.5;padding:10px;border-radius:8px;border:1px solid var(--dsw-alias-border-l1,#333);background:var(--dsw-alias-bg-layer-1,#0f1216);max-height:60vh;overflow:auto}',
  '.pha-md{font-size:13px;line-height:1.55;color:var(--dsw-alias-label-primary,inherit)}',
  '.pha-md p{margin:0 0 8px}',
  '.pha-md h1,.pha-md h2,.pha-md h3,.pha-md h4,.pha-md h5,.pha-md h6{margin:10px 0 6px;font-weight:650;line-height:1.3}',
  '.pha-md ul,.pha-md ol{margin:0 0 8px;padding-left:20px}', '.pha-md li{margin:2px 0}',
  '.pha-md code{background:var(--dsw-alias-bg-layer-2,#e8e8e8);padding:1px 4px;border-radius:4px;font-family:ui-monospace,Menlo,monospace;font-size:12px}',
  '.pha-md pre.pha-md-code{background:var(--dsw-alias-bg-layer-1,#0f1216);border:1px solid var(--dsw-alias-border-l1,#333);padding:8px 10px;border-radius:6px;overflow:auto;font-family:ui-monospace,Menlo,monospace;font-size:12px;white-space:pre-wrap;margin:0 0 8px}',
  '.pha-md blockquote{margin:0 0 8px;padding:2px 10px;border-left:3px solid var(--dsw-alias-border-l2,#666);color:var(--dsw-alias-label-secondary,inherit)}',
  '.pha-md a{color:var(--dsw-alias-brand-primary,#0b5fff);text-decoration:underline}',
  '.pha-md hr{border:none;border-top:1px solid var(--dsw-alias-border-l2,#666);margin:10px 0}',
  '.pha-md-table{border-collapse:collapse;margin:0 0 8px;font-size:12px}',
  '.pha-md-table th,.pha-md-table td{border:1px solid var(--dsw-alias-border-l1,#333);padding:3px 6px;text-align:left}',
  '.pha-md-table th{background:var(--dsw-alias-bg-layer-2,#e8e8e8)}',
  '.pha-footnotes{margin:14px 0 0;padding-top:8px;border-top:1px solid var(--dsw-alias-border-l1,#333);font-size:12px}',
  '.pha-fn-h{font-weight:600;margin:0 0 6px}',
  '.pha-fn{display:block;margin:0 0 6px;line-height:1.45;padding-left:1.8em;text-indent:-1.8em}',
  '.pha-fn-num{color:var(--dsw-alias-label-secondary,inherit)}',
  '.pha-note-link{color:var(--dsw-alias-brand-primary,#0b5fff);cursor:pointer;text-decoration:underline}',
  '.pha-note-link.dangling{color:var(--dsw-alias-state-warn-primary,#e8890c);text-decoration-style:dotted}',
  '.pha-page-link{color:var(--dsw-alias-brand-primary,#0b5fff);cursor:pointer;text-decoration:underline}',
  '.pha-ext-link{color:var(--dsw-alias-brand-primary,#0b5fff);text-decoration:underline}',
  '.pha-link-tag{margin-left:4px;font-size:10px;opacity:.65}',
  '.pha-ext-mark{margin-left:2px;font-size:10px;opacity:.6}',
  '.pha-fn-back{margin-left:6px;text-decoration:none;opacity:.6}',
  '.pha-content{display:flex;gap:12px;align-items:flex-start}',
  '.pha-media{flex:0 0 45%;max-width:45%;position:sticky;top:0}',
  '.pha-text{flex:1;min-width:0}',
  // Width is the layout's decision (the whole pane, or the divider's share) and the image
  // obeys it exactly: no max-height and no object-fit, both of which gave the element a
  // second, shorter box that letterboxed the page inside it (the dark bands either side).
  // A tall page simply scrolls.
  '.pha-img{display:block;width:100%;height:auto;border:1px solid var(--dsw-alias-border-l1,#333);border-radius:6px;background:var(--dsw-alias-bg-layer-1,transparent)}',
  // The `pha serve` link under the page image: a quiet line so the page stays the
  // subject; the hint states the one condition (`pha serve` must be running).
  '.pha-serve{display:flex;gap:6px;align-items:baseline;flex-wrap:wrap;margin-top:6px;font-size:11px}',
  '.pha-serve-link{color:var(--dsw-alias-brand-primary,#0b5fff);text-decoration:underline;white-space:nowrap}',
  '.pha-serve-hint{opacity:.6}',
  // An image EMBEDDED in markdown (a note's `![]()`): it keeps its natural size up to
  // the text column's width instead of taking the whole pane like the page image.
  '.pha-md-img{display:block;max-width:100%;height:auto;margin:8px 0;border:1px solid var(--dsw-alias-border-l1,#333);border-radius:6px}',
  '.pha-vsplit{width:6px;flex:0 0 6px;align-self:stretch;cursor:col-resize;background:var(--dsw-alias-border-l1,#333);border-radius:3px;touch-action:none}',
  '.pha-vsplit:hover,.pha-vsplit.drag{background:var(--dsw-alias-brand-primary,#0b5fff)}',
  '.pha-pages{display:flex;flex-direction:column;gap:6px}',
  '.pha-jump{display:flex;gap:6px;align-items:center;flex-wrap:wrap}',
  '.pha-num{font:inherit;font-size:12px;padding:2px 6px;width:64px;border-radius:5px;border:1px solid var(--dsw-alias-border-l2,#666);background:var(--dsw-alias-bg-layer-1,#fff);color:inherit}',
  '.pha-range{flex:1;min-width:110px;max-width:260px}',
  '.pha-strip{display:flex;flex-wrap:wrap;gap:4px;max-height:150px;overflow:auto;padding:6px;border:1px solid var(--dsw-alias-border-l1,#333);border-radius:6px}',
  '.pha-page{min-width:30px;text-align:center;padding:2px 4px;border-radius:5px;border:1px solid var(--dsw-alias-border-l2,#666);cursor:pointer;font-size:11px}',
  '.pha-page:hover{background:var(--dsw-alias-bg-layer-2,#e8e8e8)}',
  '.pha-page.sel{background:var(--dsw-alias-brand-primary,#0b5fff);color:#fff;border-color:transparent}',
  '.pha-page.pending{border-color:var(--dsw-alias-state-warn-primary,#e8890c);color:var(--dsw-alias-state-warn-primary,#e8890c);font-weight:600}',
  '.pha-page.pending.sel{background:var(--dsw-alias-state-warn-primary,#e8890c);color:#fff;border-color:transparent}',
  '.pha-empty{padding:20px;text-align:center;opacity:.5}',
  // Encoded records — three places share these rules: the per-document block in the
  // reading pane, the archive-wide Records mode in the left pane, and the record hits
  // of a search. Compact, because a record row is a list item, not a card.
  '.pha-rec-block{display:flex;flex-direction:column;gap:3px}',
  '.pha-rec-group{display:flex;flex-direction:column;gap:2px}',
  '.pha-rec-encoder{font-weight:600;font-size:11px;margin-top:4px}',
  '.pha-rec-kind{font-size:10px;opacity:.6;padding:1px 2px}',
  '.pha-rec-list{display:flex;flex-direction:column;gap:1px;padding:0 0 2px 6px;margin:0 0 2px 4px;border-left:2px solid var(--dsw-alias-border-l1,#333)}',
  '.pha-rec{display:flex;flex-direction:column;gap:2px;padding:2px 4px;border-radius:5px;border:1px solid transparent}',
  '.pha-rec:hover{background:var(--dsw-alias-bg-layer-1,#f2f2f2)}',
  '.pha-rec.open{background:var(--dsw-alias-bg-layer-2,#e8e8e8);border-color:var(--dsw-alias-border-l1,#333)}',
  '.pha-rec-row{display:flex;align-items:baseline;gap:6px;min-width:0}',
  '.pha-rec-id{flex:0 0 auto;font-size:11px;opacity:.55;font-variant-numeric:tabular-nums}',
  '.pha-rec-doc{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:12px}',
  '.pha-rec-tag{flex:0 0 auto;font-size:10px;opacity:.7;white-space:nowrap}',
  '.pha-rec-pg{flex:0 0 auto;font-size:10px;opacity:.8;white-space:nowrap}',
  '.pha-rec-pg.off{opacity:.45;font-style:italic}',
  '.pha-rec-text{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11.5px;opacity:.85}',
  '.pha-rec .pha-pre{margin-top:4px;max-height:40vh}',
  '.pha-rec-filters{display:flex;flex-wrap:wrap;gap:4px;align-items:center;margin:0 0 6px}',
  '.pha-rec-filters .pha-input{flex:0 1 92px;min-width:52px}',
  '.pha-rec-filters select.pha-input{flex:0 0 auto;min-width:84px}',
  '.pha-rec-ignore{display:flex;gap:3px;align-items:center;font-size:11px;opacity:.8;white-space:nowrap}',
  '.pha-rec-pager{display:flex;gap:6px;align-items:center;margin:2px 0 6px}',
  // Tabs inside the document pane: the page reader and the document's encoder rows
  // are two views of the same document, never a growing list above the pages.
  '.pha-tabs{display:flex;gap:4px;align-items:center;margin:2px 0 6px;flex-wrap:wrap}',
  '.pha-tab-count{opacity:.7;font-size:11px;margin-left:3px}',
  '.pha-rec-more{display:flex;gap:6px;align-items:center;margin-top:6px}',
  '.pha-rec-browser{border-top:1px solid var(--dsw-alias-border-l1,#333);padding-top:4px}',
  '.pha-rec.sel{background:var(--dsw-alias-bg-layer-2,#e8e8e8);border-color:var(--dsw-alias-border-l2,#999)}',
  '.pha-record{border:1px solid var(--dsw-alias-border-l1,#333);border-radius:8px;padding:8px 10px;margin-top:8px;background:var(--dsw-alias-bg-layer-1,#fff)}',
  '.pha-record.sel{border-color:var(--dsw-alias-brand-primary,#0b5fff)}',
  '.pha-record-h{display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:4px}',
  '.pha-record .pha-pre{max-height:none;margin:4px 0}',
  // The search-source selector (pages / records / all) sits in the search line but
  // must not grow like the text input does.
  '.pha-select{flex:0 0 auto;min-width:76px;max-width:100px}',
].join('')

function statusClass(s) {
  s = String(s || '')
  if (s === 'done' || s === 'ok') return 'ok'
  if (s === 'error') return 'bad'
  if (s === 'processing' || s === 'running' || s === 'starting' || s === 'pending') return 'busy'
  return 'dim'
}
// A document lent to another machine has no pages HERE until the work comes back, and its
// row still reads `processing` — so the lease is what explains an otherwise stuck-looking
// document. `pha status --json` carries `out_on_handover` for exactly this.
function leaseFor(status, docId) {
  const groups = (status && status.out_on_handover) || []
  for (const g of groups) {
    for (const doc of (g.documents || [])) {
      if (doc && doc.doc_id === docId) return g
    }
  }
  return null
}
function handoverTitle(lease) {
  return 'out on hand-over to ' + ((lease && lease.worker) || 'another machine') +
    ' — its pages are produced there and arrive at `pha handoff fetch`'
}
function relPath(doc) {
  return doc ? (doc.dir_path ? doc.dir_path + '/' + doc.filename : doc.filename) : ''
}

// ---- encoded records (`/pha/records`): the encoder's page-grounded rows
//
// One record's `data` is the encoder's own JSON object. Its `text` is the field the
// view prefers for a one-line excerpt; with no text it falls back to the first scalar
// field so a row still says something. Never the whole JSON — expanding a row does that.
function recordSnippet(rec, max) {
  const d = (rec && rec.data) || null
  const limit = max || 140
  const oneLine = (v) => String(v).replace(/\s+/g, ' ').trim()
  if (d && typeof d === 'object' && typeof d.text === 'string' && d.text.trim()) {
    return oneLine(d.text).slice(0, limit)
  }
  if (d && typeof d === 'object') {
    for (const k of Object.keys(d)) {
      const v = d[k]
      if (typeof v === 'string' && v.trim()) return oneLine(v).slice(0, limit)
      if (typeof v === 'number' || typeof v === 'boolean') return String(v)
    }
  }
  if (typeof d === 'string') return oneLine(d).slice(0, limit)
  return ''
}

// Group records by encoder, then by kind, so the per-document block reads as
// "encoder x kind" rather than one flat list. Sorted, so the same archive renders the
// same order every time.
function groupRecords(rows) {
  const byEncoder = {}
  const encoders = []
  for (const r of (rows || [])) {
    const enc = String((r && r.encoder) || '(no encoder)')
    if (!byEncoder[enc]) { byEncoder[enc] = { encoder: enc, byKind: {}, kinds: [] }; encoders.push(byEncoder[enc]) }
    const kind = String((r && r.kind) || 'record')
    const g = byEncoder[enc]
    if (!g.byKind[kind]) { g.byKind[kind] = { kind, rows: [] }; g.kinds.push(g.byKind[kind]) }
    g.byKind[kind].rows.push(r)
  }
  encoders.sort((a, b) => a.encoder.localeCompare(b.encoder))
  for (const g of encoders) g.kinds.sort((a, b) => a.kind.localeCompare(b.kind))
  return encoders.map((g) => ({ encoder: g.encoder, kinds: g.kinds.map((k) => ({ kind: k.kind, rows: k.rows })) }))
}

// The `/pha/records` query string. `doc` scopes it to one document (the pane's block);
// without it the route filters the whole archive (Records mode).
function recordsQuery(o, limit, offset) {
  const q = o || {}
  const parts = []
  if (q.doc !== null && q.doc !== undefined && q.doc !== '') parts.push('doc=' + encodeURIComponent(String(q.doc)))
  if (q.encoder) parts.push('encoder=' + encodeURIComponent(String(q.encoder)))
  if (q.kind) parts.push('kind=' + encodeURIComponent(String(q.kind)))
  if (q.field) parts.push('field=' + encodeURIComponent(String(q.field)))
  if (q.ignoreCase) parts.push('ignore_case=1')
  parts.push('limit=' + encodeURIComponent(String(limit)))
  parts.push('offset=' + encodeURIComponent(String(offset)))
  return '/pha/records?' + parts.join('&')
}

// The conversation view is unmounted when the reader switches to the Chat tab, so its
// React state is destroyed and the document/page they were reading was forgotten. One
// snapshot per session lives here for the life of the page (a reload starts fresh); the
// content behind a restored selection is always re-fetched.
const viewMemory = new Map()

function PhaView(props) {
  const sid = (props && props.sessionId) || 'default'
  const [viewBoot] = React.useState(() => viewMemory.get(sid) || null)
  // Standard props of a conversation target: the input shell's actions and state. The
  // shell always provides them (`ctx.uiSession.provide({ hooks: ['conversation','input'],
  // props: ['inputActions'] })`), so the hook is called unconditionally.
  const inputActions = props ? props.inputActions : null
  const inputState = (props && typeof props.useInput === 'function') ? props.useInput((s) => s) : null
  const h = React.createElement
  const [state, setState] = React.useState(() => seedState({ docs: null, docsErr: null, archive: null, selectedId: null, detail: null, hits: null, searchMode: false, notes: null, selectedNote: null, noteMode: false, page: null, pageReq: null, pageErr: null, editMsg: null, pendingPages: null, pendingNeeds: null, defs: null, selectedDef: null, defMode: false, defMsg: null, config: null, configMode: false, configMsg: null, collEncoders: null, plainOverride: null, pageLoading: false, noteMsg: null, status: null, statusErr: null, inboxSel: null, inboxPlan: null, inboxMsg: null, inboxBusy: false, bib: null, bibErr: null, srcMsg: null, recordMode: false, records: null, recordsTotal: 0, recordsOffset: 0, recordsLimit: 25, recordsErr: null, recordLoading: false, recordFilters: { encoder: '', kind: '', field: '', ignoreCase: false }, recordCounts: null, searchSource: 'pages', listMode: 'pages', textMode: 'raw', selectedRecordId: null, pageRecords: null, pageRecordsLoading: false, pageRecordsErr: null }, viewBoot))
  const [searchText, setSearchText] = React.useState('')
  // The left pane's own state: which collection branches are open and which side
  // sections (notes, definitions, inbox…) the reader expanded. Remembered per session.
  const [nav, setNav] = React.useState(() => seedNav(viewBoot))
  // Navigation, not content search: this narrows the document list only and never
  // touches the archive index.
  const [docFilter, setDocFilter] = React.useState('')
  const [jump, setJump] = React.useState('')
  const [range, setRange] = React.useState(1)
  const [leftPct, setLeftPct] = React.useState(() => seedUi(viewBoot).leftPct)
  const [mediaPct, setMediaPct] = React.useState(() => seedUi(viewBoot).mediaPct)
  // Height of the page-list / records panel above the reading pane (percent of .pha-body).
  const [indexPct, setIndexPct] = React.useState(() => seedUi(viewBoot).indexPct)
  const [draggingIndex, setDraggingIndex] = React.useState(false)
  const [dragging, setDragging] = React.useState(false)
  const [draggingMedia, setDraggingMedia] = React.useState(false)
  const [showImg, setShowImg] = React.useState(() => seedUi(viewBoot).showImg)
  const [textOn, setTextOn] = React.useState(() => seedUi(viewBoot).textOn)
  const [imgFailed, setImgFailed] = React.useState(false)
  const [rootEl, setRootEl] = React.useState(null)
  const [noteAnchor, setNoteAnchor] = React.useState(null)
  const [bibOpen, setBibOpen] = React.useState(false)
  // Requests for the archive-wide records list can overlap (type in a filter, click
  // next page): only the newest one may write its answer into state.
  const recordReq = React.useRef(0)
  // The page pane's records request changes with every page/selection; only the newest
  // answer may render (a quick page flip otherwise lands on the previous page's rows).
  const pageRecReq = React.useRef(0)

  React.useEffect(() => {
    // The document list first — it is what the user waits for. Notes and the
    // definition folders follow once it has landed: all of these share a single
    // archive discovery in the host, so loading them in parallel only makes the
    // list wait on work it does not need.
    get('/pha/documents')
      .then((r) => setState((s) => ({ ...s, docs: r && r.ok ? r.documents : null, docsErr: r && r.ok ? null : ((r && r.error) || 'documents call failed'), archive: (r && r.archive) || s.archive })))
      .catch((e) => setState((s) => ({ ...s, docsErr: String((e && e.message) || e) })))
      .then(() => {
        get('/pha/notes').then((r) => setState((s) => ({ ...s, notes: r && r.ok ? r.notes : [] }))).catch(() => {})
        get('/pha/defs').then((r) => setState((s) => ({ ...s, defs: r && r.ok ? r.defs : [] }))).catch(() => {})
        get('/pha/collectionEncoders').then((r) => setState((s) => ({ ...s, collEncoders: r && r.ok ? r.encoders : [] }))).catch(() => {})
        refreshStatus()
        // Per-document record counts for the document list's "Nr" badge: never blocks
        // the list, and an old archive without the route simply shows no counts.
        refreshRecordCounts()
      })
    // Restored Records mode: the rows are never cached, so re-fetch the list (its mode
    // and filters came back synchronously through seedState).
    if (viewBoot && viewBoot.recordsMode) loadArchiveRecords((viewBoot.recordsMode && viewBoot.recordsMode.filters) || {}, 0)
    // Back from another tab: the selection is already seeded, so this only loads the
    // content behind it (a document's detail + page, a note, a definition, an inbox item).
    const plan = restorePlan(viewBoot)
    if (plan === null) return
    if (plan.kind === 'document') {
      openDoc(plan.id).then(() => { if (plan.page) openPage(plan.page, plan.edited, plan.id) })
    } else if (plan.kind === 'note') {
      openNote(plan.name, null)
    } else if (plan.kind === 'definition') {
      openDef({ path: plan.path })
    } else if (plan.kind === 'inbox') {
      openInbox(plan.sel)
    }
  }, [])

  // Keep this session's reading position, so switching tabs and coming back lands on the
  // same document and page.
  React.useEffect(() => {
    viewMemory.set(sid, snapshotView(state, { textOn: textOn, showImg: showImg, leftPct: leftPct, mediaPct: mediaPct, indexPct: indexPct }, nav))
  })

  // Opening a document opens the collections that contain it, so the row is visible
  // both on a fresh selection and when a restored position arrives before the list.
  React.useEffect(() => {
    const id = state.selectedId
    if ((id === null || id === undefined) || !state.docs) return
    const doc = state.docs.find((d) => Number(d.id) === Number(id))
    if (!doc) return
    const chain = branchChain(doc.dir_path)
    if (!chain.length) return
    setNav((nv) => {
      let changed = false
      const expanded = Object.assign({}, nv.expanded)
      for (const path of chain) if (!expanded[path]) { expanded[path] = true; changed = true }
      return changed ? Object.assign({}, nv, { expanded: expanded }) : nv
    })
  }, [state.selectedId, state.docs])

  // A note or a definition opened from a link must not stay hidden in a collapsed
  // side section.
  React.useEffect(() => {
    const def = state.selectedDef
    const note = state.selectedNote
    const kind = (def && (state.defs || []).find((d) => d.path === def.path) || {}).kind
    const key = (def && kind) ? 'def-' + kind : (state.noteMode && note) ? 'notes' : null
    if (!key) return
    setNav((nv) => {
      if (nv.sections[key] === true) return nv
      return Object.assign({}, nv, { sections: Object.assign({}, nv.sections, { [key]: true }) })
    })
  }, [state.selectedDef, state.defs, state.selectedNote, state.noteMode])

  // Bring the selected document's row into view once, when the selection (or the list
  // holding it) changes — never on every branch toggle, which would fight the reader.
  const revealedRef = React.useRef(null)
  React.useEffect(() => {
    if (!rootEl || state.selectedId === null || state.selectedId === undefined) return
    const key = String(state.selectedId)
    if (revealedRef.current === key) return
    const el = rootEl.querySelector ? rootEl.querySelector('.pha-left .pha-tree-doc.sel') : null
    if (!el) return
    revealedRef.current = key
    if (el.scrollIntoView) el.scrollIntoView({ block: 'nearest' })
  }, [state.selectedId, state.docs, nav, rootEl])

  React.useEffect(() => {
    if (!state.selectedNote || !noteAnchor) return
    scrollToAnchor(noteAnchor)
  }, [state.selectedNote, noteAnchor])

  // The page image is a plain binary URL, not a fetched data URL: it can be many
  // megabytes, and the old `/pha/pageImage` JSON transport lost the whole image once
  // base64 crossed the subprocess stdout cap (the head was dropped, so the data URL
  // arrived without its `data:` prefix and the <img> silently rendered nothing).
  // A URL also lets the browser cache the render and show it while it streams.
  const imgSrc = (showImg && state.pageReq)
    ? '/pha/render?doc=' + encodeURIComponent(state.pageReq.doc) + '&page=' + encodeURIComponent(state.pageReq.page)
    : null
  React.useEffect(() => { setImgFailed(false) }, [imgSrc])

  // Pin the root to the visible area so left and right panes scroll independently.
  React.useEffect(() => {
    function fit() {
      const el = rootEl
      if (!el || !el.ownerDocument || !el.ownerDocument.defaultView) return
      const doc = el.ownerDocument
      const win = doc.defaultView
      let scroller = null
      let node = el.parentElement
      while (node && node !== doc.documentElement) {
        try {
          const cs = win.getComputedStyle(node)
          const oy = cs.overflowY
          if ((oy === 'auto' || oy === 'scroll') && node.clientHeight > 0 && node.scrollHeight > node.clientHeight + 1) { scroller = node; break }
        } catch (e) {}
        node = node.parentElement
      }
      let h = null
      try {
        const er = el.getBoundingClientRect()
        if (scroller) { const sr = scroller.getBoundingClientRect(); h = sr.top + sr.height - er.top } else { h = win.innerHeight - er.top }
      } catch (e) { return }
      if (h && h > 80) { const px = Math.floor(h) + 'px'; if (el.style.height !== px) el.style.height = px }
    }
    fit()
    const iv = setInterval(fit, 900)
    return () => clearInterval(iv)
  }, [rootEl])

  // Which library page files of this document were edited but not imported yet
  // (DB out of sync with disk). Kept separate from the detail fetch so the page
  // renders first — the check can take a moment on a large document.
  async function loadPending(docId) {
    setState((s) => ({ ...s, pendingPages: null, pendingNeeds: null }))
    try {
      const r = await get('/pha/pending?doc=' + encodeURIComponent(String(docId)))
      setState((s) => ({ ...s, pendingPages: (r && r.ok) ? (r.pending || []) : null, pendingNeeds: (r && r.ok) ? r.needs : null }))
    } catch (e) { setState((s) => ({ ...s, pendingPages: null, pendingNeeds: null })) }
  }
  // The stored snapshot (`/pha/document`) shows a reference immediately; this live read
  // (`pha bib <doc> --json`, which never writes) is authoritative and catches a sidecar
  // added since the last scan.
  async function loadBib(id) {
    setState((s) => ({ ...s, bib: null, bibErr: null }))
    try {
      const r = await get('/pha/bib?doc=' + encodeURIComponent(id))
      setState((s) => ({ ...s, bib: (r && r.ok) ? r : null, bibErr: (r && !r.ok) ? ((r && r.error) || 'could not read the reference') : null }))
    } catch (e) {
      setState((s) => ({ ...s, bib: null, bibErr: String((e && e.message) || e) }))
    }
  }

  // The encoded records (encoder rows) of the document being read. Re-fetched per
  // selection like the bib sidecar rather than cached in the snapshot: encoding is a
  // pipeline pass, so a restored view must not show yesterday's rows.
  async function loadRecords(id) {
    // Same request token as the archive-wide list: leaving Records mode while its
    // request is in flight must invalidate that answer, or a late archive page would
    // overwrite this document's rows (the pane would show the wrong record set).
    const token = ++recordReq.current
    setState((s) => ({ ...s, records: null, recordsTotal: 0, recordsOffset: 0, recordsErr: null, recordLoading: true }))
    if (id === null || id === undefined || id === '') {
      setState((s) => ({ ...s, records: [], recordsTotal: 0, recordLoading: false }))
      return
    }
    try {
      const r = await get(recordsQuery({ doc: id }, 100, 0))
      if (token !== recordReq.current) return
      setState((s) => (r && r.ok)
        ? { ...s, records: r.records || [], recordsTotal: Number(r.total) || 0, recordsOffset: Number(r.offset) || 0, recordLoading: false, recordsErr: null }
        : { ...s, records: [], recordsTotal: 0, recordLoading: false, recordsErr: (r && r.error) || 'could not read the encoded records' })
    } catch (e) {
      if (token !== recordReq.current) return
      setState((s) => ({ ...s, records: [], recordsTotal: 0, recordLoading: false, recordsErr: String((e && e.message) || e) }))
    }
  }

  // Only a short first page is loaded for the document pane; a big document (the
  // apparatus indexes run to thousands of rows) appends the next page on demand, so
  // opening a document stays fast and the page reader is never buried.
  async function loadMoreDocRecords(docId) {
    if (!docId) return
    const token = ++recordReq.current
    const offset = (state.records && state.records.length) ? state.records.length : 0
    setState((s) => ({ ...s, recordLoading: true, recordsErr: null }))
    try {
      const r = await get(recordsQuery({ doc: docId }, 100, offset))
      if (token !== recordReq.current) return
      setState((s) => {
        if (!(r && r.ok)) return { ...s, recordLoading: false, recordsErr: (r && r.error) || 'could not read more records' }
        return {
          ...s,
          records: (s.records || []).concat(r.records || []),
          recordsTotal: Number(r.total) || s.recordsTotal,
          recordsOffset: Number(r.offset) || offset,
          recordLoading: false,
          recordsErr: null,
        }
      })
    } catch (e) {
      if (token !== recordReq.current) return
      setState((s) => ({ ...s, recordLoading: false, recordsErr: String((e && e.message) || e) }))
    }
  }

  // The archive-wide Records list (filters + pagination). `filters`, `limit` and
  // `offset` are passed explicitly so a click handler can compute the NEXT query from
  // what it is about to set — the closing-over `state` is still the previous render.
  async function loadArchiveRecords(filters, offset, limit) {
    const f = Object.assign({ encoder: '', kind: '', field: '', ignoreCase: false }, state.recordFilters || {}, filters || {})
    const lim = Number(limit) > 0 ? Number(limit) : (Number(state.recordsLimit) || 25)
    const off = Number(offset) > 0 ? Number(offset) : 0
    const token = ++recordReq.current
    setState((s) => ({ ...s, recordFilters: f, recordsLimit: lim, recordsOffset: off, records: null, recordsTotal: 0, recordLoading: true, recordsErr: null }))
    try {
      const r = await get(recordsQuery({ encoder: f.encoder, kind: f.kind, field: f.field, ignoreCase: f.ignoreCase }, lim, off))
      // A newer filter/page request landed while this one was in flight: drop the stale
      // answer instead of overwriting what the reader is looking at.
      if (token !== recordReq.current) return
      setState((s) => (r && r.ok)
        ? { ...s, records: r.records || [], recordsTotal: Number(r.total) || 0, recordsOffset: Number(r.offset) || off, recordsLimit: Number(r.limit) || lim, recordLoading: false, recordsErr: null }
        : { ...s, records: [], recordsTotal: 0, recordLoading: false, recordsErr: (r && r.error) || 'could not read the encoded records' })
    } catch (e) {
      if (token !== recordReq.current) return
      setState((s) => ({ ...s, records: [], recordsTotal: 0, recordLoading: false, recordsErr: String((e && e.message) || e) }))
    }
  }
  // Update the filter fields in state (so the inputs stay controlled) and reset the
  // page to the first one. `applyRecordFilters` also fetches the new first page.
  function patchRecordFilters(patch) {
    const f = Object.assign({ encoder: '', kind: '', field: '', ignoreCase: false }, state.recordFilters || {}, patch || {})
    setState((s) => ({ ...s, recordFilters: f, recordsOffset: 0 }))
    return f
  }
  function applyRecordFilters(patch) {
    const f = patchRecordFilters(patch)
    loadArchiveRecords(f, 0, state.recordsLimit)
  }
  async function refreshRecordCounts() {
    try {
      const r = await get('/pha/recordcounts')
      setState((s) => ({ ...s, recordCounts: (r && r.ok && r.counts) ? r.counts : {} }))
    } catch (e) {
      setState((s) => ({ ...s, recordCounts: {} }))
    }
  }
  // Records mode is a left-pane browse view; toggling it off returns to the document
  // list (and re-reads the selected document's own records).
  function toggleRecords() {
    if (state.recordMode) {
      setState((s) => ({ ...s, recordMode: false, records: null, recordsTotal: 0, recordsOffset: 0, recordsErr: null }))
      if (state.selectedId !== null && state.selectedId !== undefined) loadRecords(state.selectedId)
      return
    }
    const filters = Object.assign({ encoder: '', kind: '', field: '', ignoreCase: false }, state.recordFilters || {})
    setState((s) => ({ ...s, recordMode: true, searchMode: false, hits: null, records: null, recordsTotal: 0, recordsOffset: 0, recordsErr: null, recordFilters: filters }))
    loadArchiveRecords(filters, 0, state.recordsLimit)
  }
  // The records that START on one page: the reading pane's Record view shows ALL of
  // them (a page can carry an apparatus section and a document, or several entries),
  // not just the one clicked in the index.
  async function loadPageRecords(docId, pageNo) {
    const token = ++pageRecReq.current
    if (!docId || !pageNo) {
      setState((s) => ({ ...s, pageRecords: [], pageRecordsLoading: false, pageRecordsErr: null }))
      return
    }
    setState((s) => ({ ...s, pageRecordsLoading: true, pageRecordsErr: null }))
    try {
      const r = await get('/pha/records?doc=' + encodeURIComponent(String(docId)) +
        '&page=' + encodeURIComponent(String(pageNo)) + '&limit=100')
      if (token !== pageRecReq.current) return
      setState((s) => (r && r.ok)
        ? { ...s, pageRecords: r.records || [], pageRecordsLoading: false, pageRecordsErr: null }
        : { ...s, pageRecords: [], pageRecordsLoading: false, pageRecordsErr: (r && r.error) || 'could not read the page records' })
    } catch (e) {
      if (token !== pageRecReq.current) return
      setState((s) => ({ ...s, pageRecords: [], pageRecordsLoading: false, pageRecordsErr: String((e && e.message) || e) }))
    }
  }

  // Selecting a record is the whole action (like clicking a page number): land on its
  // start page and show the record(s) for that page in the reading pane. A record with
  // no page cannot move the reader, but its data can still be shown in place.
  async function selectRecord(rec) {
    if (!rec) return
    const docId = rec.document_id
    const pageNo = (rec.page_no === null || rec.page_no === undefined) ? null : rec.page_no
    if (pageNo !== null) {
      const same = state.pageReq && Number(state.pageReq.doc) === Number(docId) && Number(state.pageReq.page) === Number(pageNo)
      if (!same) await openPage(pageNo, false, docId)
      setState((s) => ({ ...s, textMode: 'record', selectedRecordId: rec.id, pageRecords: null, pageRecordsErr: null }))
      loadPageRecords(docId, pageNo)
    } else {
      setState((s) => ({ ...s, textMode: 'record', selectedRecordId: rec.id, pageRecords: [rec], pageRecordsLoading: false, pageRecordsErr: null }))
    }
  }

  // A row of the archive-wide Records list: open its document, then behave exactly like
  // selecting a record in the document's own list.
  async function openRecordTarget(row) {
    if (!row || row.document_id === null || row.document_id === undefined) return
    const id = row.document_id
    const pageNo = (row.page_no === null || row.page_no === undefined) ? null : row.page_no
    await openDoc(id)
    if (pageNo !== null) await openPage(pageNo, false, id)
    setState((s) => ({ ...s, textMode: 'record', selectedRecordId: row.id, pageRecords: null, pageRecordsErr: null }))
    loadPageRecords(id, pageNo)
  }

  async function editSidecar(path) {
    if (!path) return
    try {
      const r = await get('/pha/open?path=' + encodeURIComponent(path))
      setState((s) => ({ ...s, editMsg: (r && r.ok) ? ('opened: ' + (r.path || path)) : ((r && r.error) || 'open failed') }))
    } catch (e) {
      setState((s) => ({ ...s, editMsg: String((e && e.message) || e) }))
    }
  }

  // Open a document's ORIGINAL — the PDF, a single image, or the directory of page
  // images — in the OS-default app (a PDF opens in the PDF viewer, a folder in the
  // file manager) through `/pha/source` → `pha open --source`. `doc` names an
  // archived document; `under` + `rel` name an item that has no DB row yet (the
  // "new in dropbox" and inbox lists, whose relative paths come from `pha status`).
  // The route and pha both validate the path, and nothing mutates the archive.
  async function openSource(arg) {
    const a = arg || {}
    const query = a.doc
      ? 'doc=' + encodeURIComponent(String(a.doc))
      : 'under=' + encodeURIComponent(String(a.under || '')) +
        '&rel=' + encodeURIComponent(String(a.rel || ''))
    setState((s) => ({ ...s, srcMsg: 'opening the original…' }))
    let msg
    try {
      const r = await get('/pha/source?' + query)
      msg = (r && r.ok)
        ? ('opened ' + (r.path || 'the original'))
        : ((r && r.error) || 'could not open the original')
    } catch (e) { msg = String((e && e.message) || e) }
    setState((s) => ({ ...s, srcMsg: msg }))
  }

  async function openDoc(id) {
    // Records mode is a master–detail browse view: its archive-wide list stays in the
    // left pane, so opening a document from it must not replace that list with the
    // document's own rows (the reading pane's Records block is hidden there instead).
    const keepRecords = !!state.recordMode
    // A document read invalidates an in-flight archive-wide request immediately (not
    // only when loadRecords() runs after the /pha/document fetch).
    if (!keepRecords) recordReq.current += 1
    setState((s) => ({
      ...s, selectedId: id, noteMode: false, selectedNote: null, page: null, pageReq: null, pageErr: null,
      pendingPages: null, pendingNeeds: null, configMode: false, config: null, configMsg: null, inboxSel: null,
      bib: null, bibErr: null,
      records: keepRecords ? s.records : null,
      recordsTotal: keepRecords ? s.recordsTotal : 0,
      recordsOffset: keepRecords ? s.recordsOffset : 0,
      recordsErr: keepRecords ? s.recordsErr : null,
      recordLoading: keepRecords ? s.recordLoading : false,
      // Every document opens showing its page list and its raw page text; the records
      // list and record view are one click away.
      listMode: 'pages', textMode: 'raw', selectedRecordId: null,
      pageRecords: null, pageRecordsErr: null, pageRecordsLoading: false,
    }))
    const r = await get('/pha/document?doc=' + encodeURIComponent(id))
    setState((s) => ({ ...s, detail: r && r.ok ? { doc: r.doc, pages: r.pages || [], edits: r.edits || [], matched: false } : null }))
    loadPending(id)
    loadBib(id)
    if (!keepRecords) loadRecords(id)
  }
  async function openSearchDoc(id) {
    recordReq.current += 1                 // a search-opened document invalidates archive rows
    const r = await get('/pha/document?doc=' + encodeURIComponent(id))
    // Record hits share the document with page hits but carry no page variant, so they
    // must not create phantom "matched pages" entries.
    const matched = (state.hits || []).filter((hit) => hit.document_id === id && hit.kind !== 'record')
    const vmap = {}
    matched.forEach((hit) => { vmap[hit.page_no] = hit.variant })
    const pages = r && r.ok && r.pages ? r.pages.filter((p) => vmap[p.page_no] !== undefined) : []
    setState((s) => ({ ...s, selectedId: id, detail: r && r.ok ? { doc: r.doc, pages, edits: r.edits || [], matched: true } : null, searchPageVariant: vmap, noteMode: false, selectedNote: null, page: null, pageReq: null, pageErr: null, pendingPages: null, pendingNeeds: null, configMode: false, config: null, configMsg: null, inboxSel: null, bib: null, bibErr: null, records: null, recordsTotal: 0, recordsOffset: 0, recordsErr: null, recordLoading: false, listMode: 'pages', textMode: 'raw', selectedRecordId: null, pageRecords: null, pageRecordsErr: null, pageRecordsLoading: false }))
    loadPending(id)
    // The reference is per document, like the pages and records above: without this the
    // live bib state of the previously opened document stays on screen (and in the
    // Reference panel and Ask in Chat) because the renderer prefers it to the snapshot's.
    loadBib(id)
    // A search-opened document shows its encoder records too (the pane's block is not
    // specific to the document-list path).
    loadRecords(id)
  }
  async function openDef(d) {
    setState((s) => ({ ...s, defMode: true, selectedDef: null, defMsg: null, noteMode: false, selectedNote: null, selectedId: null, detail: null, page: null, pageReq: null, pageErr: null, pendingPages: null, pendingNeeds: null, configMode: false, config: null, configMsg: null, inboxSel: null }))
    try {
      const r = await get('/pha/def?path=' + encodeURIComponent(d.path))
      setState((s) => ({ ...s, selectedDef: (r && r.ok) ? { kind: r.kind, name: r.name, path: r.path, content: r.content } : null, defMsg: (r && !r.ok) ? ((r && r.error) || 'load failed') : null }))
    } catch (e) { setState((s) => ({ ...s, defMsg: String((e && e.message) || e) })) }
  }
  async function defEdit() {
    const d = state.selectedDef
    if (!d) return
    try {
      const r = await get('/pha/open?path=' + encodeURIComponent(d.path))
      setState((s) => ({ ...s, defMsg: (r && r.ok) ? ('opened: ' + (r.path || d.path) + ' — save in your editor, then Refresh') : ((r && r.error) || 'open failed') }))
    } catch (e) { setState((s) => ({ ...s, defMsg: String((e && e.message) || e) })) }
  }
  // `pha status` is the source for BOTH lists the left pane shows from the dropbox and
  // the inbox: it is the archive's own answer ("new", "on hold"), computed with the
  // CLI's rules, so the view never re-derives what a document is.
  async function refreshStatus() {
    try {
      const r = await get('/pha/status')
      setState((s) => ({ ...s, status: (r && r.ok) ? r : null, statusErr: (r && !r.ok) ? ((r && r.error) || 'status read failed') : null }))
    } catch (e) {
      setState((s) => ({ ...s, status: null, statusErr: String((e && e.message) || e) }))
    }
  }

  // Selecting anything in the inbox shows it in the right pane with the move action.
  function openInbox(sel) {
    setState((s) => ({
      ...s, inboxSel: sel, inboxPlan: null, inboxMsg: null, inboxErr: null,
      configMode: false, config: null, configMsg: null,
      noteMode: false, selectedNote: null, selectedId: null, detail: null,
      page: null, pageReq: null, pageErr: null,
      defMode: false, selectedDef: null, defMsg: null,
    }))
  }

  // Step one of the move: ask the CLI what it would do (`pha inbox --dry-run --json`),
  // so the confirm button can state the real file count and destination.
  async function planInboxMove() {
    const sel = state.inboxSel
    if (!sel) return
    setState((s) => ({ ...s, inboxBusy: true, inboxPlan: null, inboxMsg: null, inboxErr: null }))
    try {
      const q = sel.rel_path ? '?path=' + encodeURIComponent(sel.rel_path) : ''
      const r = await get('/pha/inbox/plan' + q)
      setState((s) => ({
        ...s, inboxBusy: false,
        inboxPlan: (r && r.ok) ? r : null,
        inboxErr: (r && !r.ok) ? ((r && r.error) || 'could not plan the move') : null,
      }))
    } catch (e) {
      setState((s) => ({ ...s, inboxBusy: false, inboxErr: String((e && e.message) || e) }))
    }
  }

  // Step two: the real move (POST), then re-read the inbox and the document list.
  async function doInboxMove() {
    const sel = state.inboxSel
    if (!sel) return
    setState((s) => ({ ...s, inboxBusy: true, inboxMsg: null, inboxErr: null }))
    try {
      const q = sel.rel_path ? '?path=' + encodeURIComponent(sel.rel_path) : ''
      let r = null
      try { r = await post('/pha/inbox/move' + q) } catch (e) { r = null }
      if (!r || !r.ok) {
        // Some carriers only route GET to a plugin handler; the route then wants an
        // explicit `confirm=1`, which this second call supplies (a bare GET cannot move).
        try { r = await get('/pha/inbox/move' + q + (q ? '&' : '?') + 'confirm=1') } catch (e) { r = null }
      }
      if (r && r.ok) {
        const first = (r.moved && r.moved[0]) || null
        setState((s) => ({
          ...s, inboxBusy: false, inboxPlan: null, inboxSel: null,
          inboxMsg: 'moved ' + (r.files || 0) + ' file(s)'
            + (first ? ': ' + first.from + '  →  ' + first.to : '')
            + ' — run `pha scan` to ingest them',
        }))
        refreshStatus()
      } else {
        setState((s) => ({ ...s, inboxBusy: false, inboxErr: (r && r.error) || 'the move failed' }))
      }
    } catch (e) {
      setState((s) => ({ ...s, inboxBusy: false, inboxErr: String((e && e.message) || e) }))
    }
  }

  // Put the page on screen into the composer as context, so a question asked from here
  // is about exactly this document + page + variant. It drafts rather than sends: the
  // reader can edit or extend it before pressing Enter.
  // Draft a message into the composer (the shell owns the input; a conversation target
  // gets its actions as standard props). Falls back to the clipboard.
  function draftToComposer(text, note) {
    const draft = (inputState && inputState.draft) || ''
    if (inputActions && typeof inputActions.setDraft === 'function') {
      try {
        inputActions.setDraft(mergeDraft(draft, text))
        setState((s) => ({ ...s, editMsg: note }))
        return
      } catch (e) { /* fall through to the clipboard */ }
    }
    try {
      if (navigator && navigator.clipboard) navigator.clipboard.writeText(text)
      setState((s) => ({ ...s, editMsg: 'composer not reachable from this view — the text is on your clipboard, paste it into the message box' }))
    } catch (e) {
      setState((s) => ({ ...s, editMsg: 'cannot reach the composer from this view' }))
    }
  }

  function askToScan() {
    const text = scanRequestText(state.status)
    if (!text) return
    draftToComposer(text, 'drafted in the composer below — press Enter to ask for the scan')
  }

  function askAboutThis() {
    const d = state.detail && state.detail.doc
    if (!d) return
    const pv = state.page
    const ctx = askContext({
      docId: d.id,
      filename: d.filename,
      page: state.pageReq ? state.pageReq.page : null,
      variant: state.pageReq ? (state.pageReq.edited ? 'edited' : 'raw') : null,
      editor: (pv && pv.editor) || null,
      reference: (state.bib && state.bib.found && state.bib.reference) || d.reference || null,
      unverified: !!(state.bib && state.bib.found && state.bib.verified === false),
    })
    draftToComposer(ctx, 'drafted in the composer below — edit it, then press Enter to ask')
  }

  async function openConfig() {
    const sel = state.selectedId
    if (!sel) return
    setState((s) => ({ ...s, configMode: true, config: null, configMsg: null }))
    try {
      // `write=1` is explicit: opening the config pane is the user action that may
      // generate a pha.yaml for a collection still configured only by the legacy
      // selection files. The route never writes without it.
      const r = await get('/pha/config?doc=' + encodeURIComponent(String(sel)) + '&write=1')
      setState((s) => ({ ...s, config: (r && r.ok) ? r : null, configMsg: (r && !r.ok) ? ((r && r.error) || 'config failed') : null }))
    } catch (e) { setState((s) => ({ ...s, configMsg: String((e && e.message) || e) })) }
  }
  async function configEdit() {
    const c = state.config
    if (!c || !c.path) return
    try {
      const r = await get('/pha/open?path=' + encodeURIComponent(c.path))
      setState((s) => ({ ...s, configMsg: (r && r.ok) ? ('opened: ' + (r.path || c.path) + ' — save in your editor, then Refresh') : ((r && r.error) || 'open failed') }))
    } catch (e) { setState((s) => ({ ...s, configMsg: String((e && e.message) || e) })) }
  }
  async function openFilePath(p) {
    if (!p) return
    let msg
    try {
      const r = await get('/pha/open?path=' + encodeURIComponent(p))
      msg = (r && r.ok) ? ('opened: ' + (r.path || p)) : ((r && r.error) || 'open failed')
    } catch (e) { msg = String((e && e.message) || e) }
    setState((s) => ({ ...s, configMsg: msg, defMsg: msg }))
  }
  async function openNote(name, anchor) {
    setState((s) => ({ ...s, noteMode: true, selectedNote: null, selectedId: null, detail: null, page: null, pageReq: null, pageErr: null, noteMsg: null, configMode: false, config: null, configMsg: null, inboxSel: null }))
    setNoteAnchor(anchor || null)
    try {
      const r = await get('/pha/note?name=' + encodeURIComponent(name))
      setState((s) => ({
        ...s,
        selectedNote: (r && r.ok) ? { name: r.name, content: r.content, path: r.path } : null,
        noteMsg: (r && !r.ok) ? ((r && r.error) || ('no note named ' + name)) : null,
      }))
    } catch (e) {
      setState((s) => ({ ...s, selectedNote: null, noteMsg: String((e && e.message) || e) }))
    }
  }

  // Scroll to an anchor inside the rendered markdown. Heading ids are `h-<slug>`, so a
  // wikilink's `#Heading` text and a markdown `#id` both find their target.
  function scrollToAnchor(raw) {
    const id = String(raw || '')
    if (!id || typeof document === 'undefined') return false
    const tries = [id, 'h-' + slugifyPath(id), slugifyPath(id)]
    for (const t of tries) {
      if (!t) continue
      const el = document.getElementById(t)
      if (el && el.scrollIntoView) { el.scrollIntoView({ block: 'start' }); return true }
    }
    return false
  }

  function docIdForSlug(slug) {
    for (const d of (state.docs || [])) if (docSlugFor(d) === slug) return d.id
    return null
  }

  // An embedded picture (`![](http://127.0.0.1:8765/doc/<slug>/p437.jpg)`, the form
  // notes/README.md documents) is served by THIS plugin's binary route when its slug
  // resolves in the archive being browsed — so the picture renders without `pha serve`
  // running, exactly like ⌘-clicking a citation reads the page here. Anything else (an
  // external URL, a path) keeps the src it was written with.
  function imageSrcFor(c) {
    if (!c || c.kind !== 'citation' || c.page === null || c.page === undefined) return null
    const id = docIdForSlug(c.slug)
    if (id === null || id === undefined) return null
    return '/pha/render?doc=' + encodeURIComponent(id) + '&page=' + encodeURIComponent(c.page)
  }

  // A citation link (`/doc/<slug>/p<NNN>`) points at the pha serve viewer. Resolve the
  // slug against the archive we are already browsing and open that page HERE, so a
  // footnote is readable inside the harness and does not require `pha serve`.
  async function openCitation(c) {
    if (!c || !c.slug) return
    let id = docIdForSlug(c.slug)
    if (id === null && !state.docs) {
      const r = await get('/pha/documents')
      if (r && r.ok) setState((s) => ({ ...s, docs: r.documents, archive: r.archive || s.archive }))
      for (const d of ((r && r.ok && r.documents) || [])) if (docSlugFor(d) === c.slug) id = d.id
    }
    if (id === null) {
      setState((s) => ({ ...s, noteMsg: 'no document in this archive matches /doc/' + c.slug + ' — the note may cite another archive' }))
      return
    }
    setState((s) => ({ ...s, noteMsg: null }))
    await openDoc(id)
    if (c.page) openPage(c.page, false, id)
  }
  async function openPage(pageNo, edited, docId) {
    const doc = docId === undefined || docId === null ? state.selectedId : docId
    // Re-arm the per-variant default: the raw transcription shows as plain text, the
    // edited variant as markdown. An explicit txt/md choice applies to the page on
    // screen only and is dropped when another page is opened.
    setState((s) => ({ ...s, pageReq: { doc, page: pageNo, edited: !!edited }, plainOverride: null, pageLoading: true, pageErr: null,
      // Opening a page returns to its text (raw or edited); the Records view is
      // selected explicitly by clicking a record or the Record button.
      textMode: edited ? 'edited' : 'raw', selectedRecordId: null, pageRecords: null, pageRecordsErr: null }))
    try {
      const r = await get('/pha/page?doc=' + encodeURIComponent(doc) + '&page=' + pageNo + (edited ? '&edited=1' : ''))
      // A failed page request used to blank the pane silently (e.g. --edited with no
      // edited text yet). Keep the message: it names the pass that produces the text.
      setState((s) => ({ ...s, page: r && r.ok ? r.page : null, pageLoading: false, pageErr: (r && !r.ok) ? ((r && r.error) || 'page load failed') : null }))
    } catch (e) {
      setState((s) => ({ ...s, page: null, pageLoading: false, pageErr: String((e && e.message) || e) }))
    }
  }
  async function doSearch() {
    const q = searchText.trim()
    if (!q) return
    // `#18` names a document the way the feedback does (and the way every pha command
    // does); bare digits stay a full-text search, so `1553` is still a year.
    const wanted = parseNumberQuery(q)
    if (wanted !== null) {
      const doc = (state.docs || []).find((d) => Number(d.id) === wanted)
      if (doc) { setState((s) => ({ ...s, docsErr: null })); openDoc(doc.id); return }
      setState((s) => ({ ...s, docsErr: 'no document #' + wanted + ' in this archive' + (state.docs ? '' : ' (the document list has not loaded yet)') }))
      return
    }
    setState((s) => ({ ...s, searchMode: true, recordMode: false, hits: null, selectedId: null, detail: null, page: null, pageReq: null, pageErr: null, noteMode: false, selectedNote: null, inboxSel: null }))
    const source = state.searchSource || 'pages'
    const r = await get('/pha/search?q=' + encodeURIComponent(q) + '&limit=20&source=' + encodeURIComponent(source))
    setState((s) => ({ ...s, hits: r && r.ok ? r.results : null }))
  }
  function clearSearch() { setSearchText(''); setState((s) => ({ ...s, searchMode: false, hits: null, selectedId: null, detail: null, page: null, pageReq: null, inboxSel: null, inboxMsg: null })) }
  async function editOpen() {
    const doc = state.detail && state.detail.doc
    const pr = state.pageReq
    if (!doc || !pr) { setState((x) => ({ ...x, editMsg: 'select a page first' })); return }
    const url = '/pha/open?doc=' + encodeURIComponent(String(doc.id)) + '&page=' + encodeURIComponent(String(pr.page)) + (pr.edited ? '&edited=1' : '')
    try {
      const r = await get(url)
      if (r && r.ok) {
        setState((x) => ({ ...x, editMsg: (r.path ? 'opened: ' + r.path : (r.output || 'opened')) + ' — edit the file, then run pha review' }))
      } else {
        setState((x) => ({ ...x, editMsg: (r && r.error) || 'open failed' }))
      }
    } catch (e) { setState((x) => ({ ...x, editMsg: String((e && e.message) || e) })) }
  }

  const s = state
  const searchMode = !!s.searchMode
  // `pha status` reports the archive's encoded-record totals and per-encoder breakdown
  // when it can (old archives: no `records` key, so the selector falls back to a text
  // filter and the button shows no count).
  const statusRecords = (s.status && s.status.records) || null
  const recordTotalHint = (statusRecords && Number(statusRecords.total)) || 0
  const recordEncoderKeys = (() => {
    const by = statusRecords && statusRecords.by_encoder
    if (!by) return []
    const keys = Array.isArray(by) ? by.map((e) => (e && (e.encoder || e.name || e.id)) || '') : Object.keys(by)
    return keys.map((k) => String(k)).filter(Boolean)
  })()
  // Search results: page hits keep the document-grouped page-row shape; record hits are
  // their own rows (a record is not a page — it may have no page at all).
  const searchPageHits = (searchMode && s.hits) ? s.hits.filter((hit) => hit.kind !== 'record') : []
  const searchRecordHits = (searchMode && s.hits) ? s.hits.filter((hit) => hit.kind === 'record') : []
  const noteNames = (s.notes || []).map((n) => n.name)
  const editors = []
  let groups = []
  if (searchMode && s.hits) {
    const byColl = {}
    for (const hit of searchPageHits) {
      const key = hit.collection || '(search)'
      ;(byColl[key] = byColl[key] || {})[hit.document_id] = { id: hit.document_id, filename: hit.filename, count: ((byColl[key][hit.document_id] && byColl[key][hit.document_id].count) || 0) + 1 }
    }
    const byName = (a, b) => String(a.filename || '').localeCompare(String(b.filename || ''), undefined, { sensitivity: 'base' })
    for (const key of Object.keys(byColl).sort()) groups.push({ key, docs: Object.values(byColl[key]).sort(byName) })
  }
  if (s.detail && s.detail.edits) { const seen = {}; for (const e of s.detail.edits) if (!seen[e.editor]) { seen[e.editor] = true; editors.push(e.editor) } }

  function startDrag(e) { e.currentTarget.setPointerCapture(e.pointerId); setDragging(true) }
  function dragMove(e) {
    // Only resize while a mouse/pen button is actually held. Hovering the splitter
    // fires pointermove with buttons===0; without this guard a stuck `dragging`
    // (e.g. a pointer-capture that never saw its up event) would keep growing the
    // left pane just from moving the cursor over it.
    if (!dragging || e.buttons === 0) return
    const par = e.currentTarget.parentElement
    const rect = par ? par.getBoundingClientRect() : null
    if (!rect || rect.width === 0) return
    setLeftPct(Math.min(66, Math.max(16, Math.round(((e.clientX - rect.left) / rect.width) * 100))))
  }
  function endDrag() { setDragging(false) }
  // The image/text divider works like the pane splitter, including the buttons guard that
  // keeps a hover from resizing anything.
  function startMediaDrag(e) { e.currentTarget.setPointerCapture(e.pointerId); setDraggingMedia(true) }
  function dragMediaMove(e) {
    if (!draggingMedia || e.buttons === 0) return
    const par = e.currentTarget.parentElement
    const rect = par ? par.getBoundingClientRect() : null
    if (!rect || rect.width === 0) return
    setMediaPct(Math.min(85, Math.max(15, Math.round(((e.clientX - rect.left) / rect.width) * 100))))
  }
  function endMediaDrag() { setDraggingMedia(false) }
  // The page-list / records panel resizes vertically; the reading pane keeps the rest.
  // The records list is often long, so the panel starts tall enough to be useful and
  // the splitter is the way to trade space with the page image/text.
  function startIndexDrag(e) { e.currentTarget.setPointerCapture(e.pointerId); setDraggingIndex(true) }
  function dragIndexMove(e) {
    if (!draggingIndex || e.buttons === 0) return
    const par = e.currentTarget.parentElement
    const rect = par ? par.getBoundingClientRect() : null
    if (!rect || rect.height === 0) return
    setIndexPct(Math.min(80, Math.max(12, Math.round(((e.clientY - rect.top) / rect.height) * 100))))
  }
  function endIndexDrag() { setDraggingIndex(false) }
  function goTo(v) {
    const total = s.detail ? Math.max(1, (s.detail.pages || []).length) : 0
    const page = Number(v)
    if (!Number.isFinite(page) || page < 1 || page > total) { setJump(String(v)); return }
    openPage(page, !!(s.pageReq && s.pageReq.edited)); setRange(page); setJump('')
  }

  const top = h('div', { className: 'pha-top' },
    h('span', { className: 'pha-title' }, 'pha archive'),
    h('span', { className: 'pha-muted' }, s.archive || '…'),
    h('span', { className: 'pha-spacer' }),
    h('button', { className: 'pha-btn', onClick: () => { if (s.searchMode) clearSearch(); get('/pha/documents').then((r) => setState((x) => ({ ...x, docs: r && r.ok ? r.documents : null }))); get('/pha/notes').then((r) => setState((x) => ({ ...x, notes: r && r.ok ? r.notes : [] }))); get('/pha/defs').then((r) => setState((x) => ({ ...x, defs: r && r.ok ? r.defs : [] }))); get('/pha/collectionEncoders').then((r) => setState((x) => ({ ...x, collEncoders: r && r.ok ? r.encoders : [] }))); refreshStatus(); refreshRecordCounts(); if (s.recordMode) loadArchiveRecords(s.recordFilters, s.recordsOffset, s.recordsLimit); else if (s.selectedId !== null && s.selectedId !== undefined) loadRecords(s.selectedId) } }, '⟳ Refresh'),
  )

  const searchHeader = h('div', { className: 'pha-search' },
    h('input', { className: 'pha-input', placeholder: 'search the archive…  (#18 = document number)', value: searchText, onChange: (e) => setSearchText(e.target.value), onKeyDown: (e) => { if (e.key === 'Enter') doSearch() } }),
    h('select', {
      className: 'pha-input pha-select',
      value: s.searchSource || 'pages',
      title: 'where a search looks: page transcriptions, encoded records, or both',
      onChange: (e) => setState((x) => ({ ...x, searchSource: e.target.value })),
    },
      ['pages', 'records', 'all'].map((v) => h('option', { key: 'src-' + v, value: v }, v))),
    h('button', { className: 'pha-btn primary', onClick: doSearch }, 'Search'),
    h('button', {
      className: 'pha-btn' + (s.recordMode ? ' on' : ''),
      title: s.recordMode ? 'back to the document list' : 'browse the encoded records of the whole archive',
      onClick: toggleRecords,
    }, 'Records' + (recordTotalHint ? ' (' + recordTotalHint + ')' : '')),
    searchMode ? h('button', { className: 'pha-btn small', title: 'clear search', onClick: clearSearch }, '✕') : null,
  )

  const inboxSelKey = s.inboxSel ? (s.inboxSel.kind + ':' + s.inboxSel.rel_path) : null
  // Both lists come from one `pha status` read: what is in the dropbox but not in the
  // archive yet, and what is parked in the inbox ("on hold").
  const inboxGroups = statusInbox(s.status)
  const unscannedGroups = statusUnscanned(s.status)
  const countOf = (gs) => gs.reduce((n, g) => n + g.count, 0)
  // A row's own onClick selects/opens it; the row's "open" button must not also
  // trigger that selection, so the click stops here.
  const stopRow = (ev) => { if (ev && typeof ev.stopPropagation === 'function') ev.stopPropagation() }
  // The source button: opens the document itself (PDF / image / image folder) in
  // the OS-default app. `arg` is `{ doc }` for an archived document or
  // `{ under, rel }` for an item that has no DB row yet.
  const sourceButton = (arg, title) => h('button', {
    className: 'pha-btn small pha-open-src',
    title: title || 'open the original document in your default app (its PDF, image, or folder of page images)',
    onClick: (ev) => { stopRow(ev); openSource(arg) },
  }, 'open')
  const inboxUnitRow = (u) => h('div', {
    className: 'pha-doc sub' + (inboxSelKey === 'document:' + u.rel_path ? ' sel' : ''),
    key: 'ibu-' + u.rel_path,
    title: 'inbox/' + u.rel_path,
    onClick: () => openInbox({ kind: 'document', rel_path: u.rel_path, label: u.name, kindOf: u.kind, files: 1, documents: 1 }),
  },
    h('span', { className: 'pha-chip dim' }, u.kind || 'file'),
    h('span', { className: 'pha-doc-name' }, u.name),
    sourceButton({ under: 'inbox', rel: u.rel_path }, 'open this parked item in your default app'),
  )
  // ---- collapsible side sections ------------------------------------------------
  // The pane holds the archive (the collection tree below) and the archive's working
  // material (notes, rules, inbox, dropbox). Each section header is a toggle; the
  // open/closed state is remembered with the reading position.
  const sectionOpen = (key, openDefault) => (nav.sections[key] === undefined ? openDefault : !!nav.sections[key])
  const toggleSection = (key, openDefault) => setNav((nv) => {
    const current = nv.sections[key] === undefined ? openDefault : !!nv.sections[key]
    return Object.assign({}, nv, { sections: Object.assign({}, nv.sections, { [key]: !current }) })
  })
  const section = (key, title, openDefault, body) => {
    const open = sectionOpen(key, openDefault)
    return h('div', { className: 'pha-group', key: key },
      h('div', {
        className: 'pha-group-h pha-group-toggle',
        title: (open ? 'collapse ' : 'expand ') + title,
        onClick: () => toggleSection(key, openDefault),
      },
        h('span', { className: 'pha-caret' }, open ? '▾' : '▸'),
        h('span', null, title)),
      open ? body : null,
    )
  }

  const unscannedList = unscannedGroups.length ? section('dropbox-new',
    'new in dropbox — not scanned (' + countOf(unscannedGroups) + ')', true,
    unscannedGroups.map((g) => [
      h('div', { className: 'pha-doc static', key: 'un-' + (g.rel_path || 'root'), title: 'in the dropbox but not in the archive yet' },
        h('span', { className: 'pha-chip busy' }, 'new'),
        h('span', { className: 'pha-doc-name' }, g.label),
        h('span', { className: 'pha-doc-meta' }, g.count + ' doc' + (g.count === 1 ? '' : 's')),
      ),
      g.units.map((u) => h('div', { className: 'pha-doc sub static', key: 'unu-' + u.rel_path, title: 'dropbox/' + u.rel_path },
        h('span', { className: 'pha-chip dim' }, u.kind || 'file'),
        h('span', { className: 'pha-doc-name' }, u.name),
        sourceButton({ under: 'dropbox', rel: u.rel_path }),
      )),
    ]).concat([
      h('div', { className: 'pha-doc static', key: 'un-actions' },
        h('button', { className: 'pha-btn small primary', title: 'put a scan request in the message box', onClick: askToScan }, 'Ask to scan'),
        h('span', { className: 'pha-muted', style: { marginLeft: 6 } }, 'pha scan'),
      ),
    ])) : null
  const inboxList = inboxGroups.length ? section('inbox-hold',
    'inbox — on hold (' + countOf(inboxGroups) + ')', true,
    inboxGroups.map((g) => [
      h('div', {
        className: 'pha-doc' + (inboxSelKey === 'collection:' + g.rel_path ? ' sel' : ''),
        key: 'ibc-' + (g.rel_path || 'root'),
        title: 'inbox/' + g.rel_path + '  →  dropbox/' + g.rel_path,
        onClick: () => openInbox({ kind: 'collection', rel_path: g.rel_path, label: g.label, files: g.count, documents: g.count }),
      },
        h('span', { className: 'pha-chip busy' }, 'collection'),
        h('span', { className: 'pha-doc-name' }, g.label),
        h('span', { className: 'pha-doc-meta' }, g.count + ' doc' + (g.count === 1 ? '' : 's')),
      ),
      g.units.map((u) => inboxUnitRow(u)),
    ])) : null
  const noteList = (s.notes && s.notes.length) ? section('notes', 'notes  (' + s.notes.length + ')', true,
    s.notes.map((n) => h('div', { className: 'pha-doc' + (s.selectedNote && s.selectedNote.name === n.name ? ' sel' : ''), key: n.name, onClick: () => openNote(n.name) },
      h('span', { className: 'pha-chip dim' }, 'note'),
      h('span', { className: 'pha-doc-name', title: n.file }, n.name),
    ))) : null

  // Archive definition folders (models / palaeographers / editors) — pick one to
  // read it; Edit opens it in the OS-default editor via `pha open <path>`.
  const DEF_LABEL = { palaeographers: 'palaeographer', editors: 'editor', encoders: 'encoder', models: 'model' }
  const defGroupFor = (kind) => {
    const items = (s.defs || []).filter((d) => d.kind === kind)
    if (!items.length) return null
    return section('def-' + kind, kind + '  (' + items.length + ')', false,
      items.map((d) => h('div', { className: 'pha-doc' + (s.selectedDef && s.selectedDef.path === d.path ? ' sel' : ''), key: d.path, onClick: () => openDef(d) },
        h('span', { className: 'pha-chip dim' }, DEF_LABEL[kind]),
        h('span', { className: 'pha-doc-name', title: d.path }, d.name),
      )))
  }
  // Reading/extraction rules first — palaeographer, editor, encoders — and the
  // per-collection encoders render right after the top-level encoders/ section so
  // the encoders read as one block. The model interfaces they pair with come last.
  const defGroups = ['palaeographers', 'editors', 'encoders'].map(defGroupFor).filter(Boolean)
  const modelGroups = ['models'].map(defGroupFor).filter(Boolean)

  // Collection-local encoders travel with the documents; group them under the
  // collection that owns them so they sit next to their documents.
  const collEncGroups = (() => {
    const by = {}
    for (const e of (s.collEncoders || [])) (by[e.collection] = by[e.collection] || []).push(e)
    return Object.keys(by).sort().map((coll) => section('collenc-' + coll,
      'encoders · ' + coll.replace(/^collections\//, '') + '  (' + by[coll].length + ')', false,
      by[coll].slice().sort((a, b) => String(a.name).localeCompare(String(b.name))).map((e) => h('div', { className: 'pha-doc' + (s.selectedDef && s.selectedDef.path === e.path ? ' sel' : ''), key: e.path, onClick: () => openDef(e) },
        h('span', { className: 'pha-chip dim' }, 'encoder'),
        h('span', { className: 'pha-doc-name', title: e.path }, e.name),
      ))))
  })()

  // ---- the collection tree ------------------------------------------------------
  // `/pha/documents` is flat; the pane navigates folders, so the rows become a tree
  // (navtree.js). A branch opens on click; the selected document's branch opens by
  // itself, and a filter narrows the tree without touching the archive index.
  function toggleBranch(path) {
    setNav((nv) => Object.assign({}, nv, {
      expanded: Object.assign({}, nv.expanded, { [path]: !nv.expanded[path] }),
    }))
  }
  function expandAllBranches() {
    const expanded = {}
    for (const path of allBranchPaths(buildDocTree(s.docs || []).roots)) expanded[path] = true
    setNav((nv) => Object.assign({}, nv, { expanded: expanded }))
  }
  function collapseAllBranches() {
    setNav((nv) => Object.assign({}, nv, { expanded: {} }))
  }

  // One document row, indented to its branch. `label` is the collection's own name when
  // a one-document folder is shown as the document itself (the scan's file name is then
  // in the tooltip); `flat` keeps the caret column so the row aligns with branches.
  function treeDocRow(d, depth, label, flat) {
    const lease = leaseFor(s.status, d.id)
    return h('div', {
      className: 'pha-doc pha-tree-doc' + (s.selectedId === d.id ? ' sel' : ''),
      key: 'doc-' + d.id,
      title: 'doc #' + d.id + ' · ' + relPath(d) + (label && label !== d.filename ? '\n' + d.filename : ''),
      style: { paddingLeft: (6 + depth * 12) + 'px' },
      onClick: () => openDoc(d.id),
    },
      flat ? h('span', { className: 'pha-caret', key: 'gap' }, '') : null,
      h('span', { className: 'pha-doc-id' }, docNumberLabel(d.id)),
      lease
        ? h('span', { className: 'pha-chip busy', title: handoverTitle(lease) }, 'hand-over')
        : h('span', { className: 'pha-chip ' + statusClass(d.status) }, d.status || '?'),
      h('span', { className: 'pha-doc-name', title: d.filename }, label || d.filename),
      (d.reference || d.bib_sidecar_present)
        ? h('span', {
            className: 'pha-chip ' + (/unverified/i.test(d.bib_origin || '') ? 'busy' : 'dim'),
            title: d.reference || ('bibliographic sidecar: ' + (d.bib_sidecar_name || '')),
          }, 'bib')
        : null,
      h('span', { className: 'pha-doc-meta' }, (d.page_count || 0) + 'p' + (d.palaeographer ? ' · ' + d.palaeographer : '')),
      (s.recordCounts && s.recordCounts[d.id])
        ? h('span', {
            className: 'pha-chip rec',
            title: s.recordCounts[d.id] + ' encoder record' + (s.recordCounts[d.id] === 1 ? '' : 's'),
          }, s.recordCounts[d.id] + 'r')
        : null,
      d.path ? sourceButton({ doc: d.id }) : null,
    )
  }

  // A branch row, then its sub-branches and its own documents when open. A folder that
  // holds exactly one document is rendered as that document: this archive is built
  // mostly of one-work collections, and three clicks per work is the wall the tree is
  // meant to remove.
  function treeEntryNode(entry, depth, forceOpen) {
    const node = entry.node
    if (!node.children.length && node.count === 1 && entry.docs.length === 1 && (!forceOpen || entry.all)) {
      const d = entry.docs[0]
      return treeDocRow(d, depth, (forceOpen && !entry.all) ? d.filename : node.name, true)
    }
    const open = forceOpen || !!nav.expanded[node.path]
    const countText = (forceOpen && !entry.all && entry.matchCount !== node.count)
      ? entry.matchCount + '/' + node.count
      : String(node.count)
    return h('div', { className: 'pha-tree-branch', key: 'branch-' + node.path },
      h('div', {
        className: 'pha-branch' + (open ? ' open' : ''),
        key: 'h',
        style: { paddingLeft: (4 + depth * 12) + 'px' },
        title: node.path + ' — ' + node.count + ' document' + (node.count === 1 ? '' : 's')
          + ', ' + node.pages + ' page' + (node.pages === 1 ? '' : 's'),
        onClick: forceOpen ? undefined : () => toggleBranch(node.path),
      },
        h('span', { className: 'pha-caret' }, open ? '▾' : '▸'),
        h('span', { className: 'pha-branch-name' }, node.name),
        h('span', { className: 'pha-branch-count' }, countText),
      ),
      open ? h('div', { className: 'pha-tree-children', key: 'c' },
        [].concat(
          entry.children.map((child) => treeEntryNode(child, depth + 1, forceOpen)),
          entry.docs.map((d) => treeDocRow(d, depth + 1)),
        )) : null,
    )
  }

  function docTreeBlock(tree, filtered, entries, shown) {
    const filterText = docFilter.trim()
    return h('div', { className: 'pha-tree-block' },
      h('div', { className: 'pha-group-h pha-tree-head' },
        h('span', { className: 'pha-tree-title' }, 'documents  (' + (filtered ? shown + ' / ' + tree.totalDocs : tree.totalDocs) + ')'),
        h('span', { className: 'pha-spacer' }),
        h('span', { className: 'pha-tree-tools' },
          h('button', { className: 'pha-btn small', title: 'expand every collection', onClick: expandAllBranches }, 'expand'),
          h('button', { className: 'pha-btn small', title: 'collapse every collection', onClick: collapseAllBranches }, 'collapse'),
        ),
      ),
      h('div', { className: 'pha-filter-row' },
        h('input', {
          className: 'pha-input',
          placeholder: 'filter documents — name, collection or #number',
          value: docFilter,
          title: 'narrow the document list (this does not search the archive text)',
          onChange: (e) => setDocFilter(e.target.value),
          onKeyDown: (e) => { if (e.key === 'Escape') setDocFilter('') },
        }),
        filterText ? h('button', { className: 'pha-btn small', title: 'clear the filter', onClick: () => setDocFilter('') }, '✕') : null,
      ),
      entries.length
        ? h('div', { className: 'pha-tree' }, entries.map((entry) => treeEntryNode(entry, 0, !!filtered)))
        : h('div', { className: 'pha-empty' }, filterText ? 'No documents match' : 'No documents in this archive'),
    )
  }

  // One row of the per-document Records list. Selecting it is the whole action — like
  // clicking a page number: land on its start page and show the record(s) for that page
  // in the reading pane. There is no separate "open page" button and no inline JSON.
  function recordDocRow(r) {
    const pageNo = (r && r.page_no !== null && r.page_no !== undefined) ? r.page_no : null
    const selected = s.selectedRecordId !== null && s.selectedRecordId !== undefined && s.selectedRecordId === (r && r.id)
    return h('div', {
      className: 'pha-rec' + (selected ? ' sel' : ''),
      key: 'drec-' + (r && r.id),
      title: pageNo === null
        ? 'show this record in the reading pane (it is not page-grounded)'
        : 'open page ' + pageNo + ' and show its record(s) in the reading pane',
      onClick: () => selectRecord(r),
    },
      h('div', { className: 'pha-rec-row' },
        h('span', { className: 'pha-rec-id' }, '#' + (r && r.id)),
        h('span', { className: 'pha-rec-tag' }, '[' + ((r && r.encoder) || '?') + '/' + ((r && r.kind) || '?') + ']'),
        pageNo === null
          ? h('span', { className: 'pha-rec-pg off' }, 'not page-grounded')
          : h('span', { className: 'pha-rec-pg' }, 'p.' + pageNo),
        h('span', { className: 'pha-rec-text' }, recordSnippet(r)),
      ),
    )
  }
  // One row of the archive-wide Records list: the whole row opens its document, and its
  // page too when the record is page-grounded.
  function recordArchiveRow(r) {
    const pageNo = (r && r.page_no !== null && r.page_no !== undefined) ? r.page_no : null
    const docLabel = (r && r.filename) || ('doc #' + (r && r.document_id))
    return h('div', {
      className: 'pha-rec',
      key: 'arec-' + (r && r.id),
      title: 'open ' + docLabel + (pageNo === null ? '' : ' at page ' + pageNo),
      onClick: () => openRecordTarget(r),
    },
      h('div', { className: 'pha-rec-row' },
        h('span', { className: 'pha-rec-id' }, '#' + (r && r.id)),
        h('span', { className: 'pha-rec-doc' }, docLabel),
        h('span', { className: 'pha-rec-tag' }, '[' + ((r && r.encoder) || '?') + '/' + ((r && r.kind) || '?') + ']'),
        pageNo === null
          ? h('span', { className: 'pha-rec-pg off' }, 'not page-grounded')
          : h('span', { className: 'pha-rec-pg' }, 'p.' + pageNo),
        h('span', { className: 'pha-rec-text' }, recordSnippet(r)),
      ),
    )
  }

  let body
  if (searchMode) {
    const recordHitRows = searchRecordHits.map((hit) => h('div', {
      className: 'pha-doc',
      key: 'srec-' + (hit.record_id !== undefined && hit.record_id !== null ? hit.record_id : (hit.document_id + '-' + hit.page_no + '-' + String(hit.text || '').slice(0, 20))),
      title: 'encoded record — open ' + (hit.filename || ('document #' + hit.document_id)),
      onClick: () => openRecordTarget({ document_id: hit.document_id, page_no: hit.page_no }),
    },
      h('span', { className: 'pha-chip' }, 'record'),
      h('span', { className: 'pha-rec-tag' }, '[' + (hit.encoder || '?') + '/' + (hit.record_kind || '?') + ']'),
      hit.page_no === null || hit.page_no === undefined
        ? h('span', { className: 'pha-rec-pg off' }, 'not page-grounded')
        : h('span', { className: 'pha-rec-pg' }, 'p.' + hit.page_no),
      h('span', { className: 'pha-doc-name', title: hit.filename || '' }, hit.filename || ('doc #' + hit.document_id)),
      h('span', { className: 'pha-rec-text' }, String(hit.text || '').slice(0, 140)),
    ))
    body = (s.hits && s.hits.length) ? h('div', null,
      recordHitRows.length ? h('div', { className: 'pha-group', key: 'search-records' },
        h('div', { className: 'pha-group-h' }, 'records  (' + recordHitRows.length + ')'),
        recordHitRows,
      ) : null,
      groups.map((g) => h('div', { className: 'pha-group', key: g.key },
        h('div', { className: 'pha-group-h' }, g.key + '  (' + g.docs.length + ')'),
        g.docs.map((d) => h('div', { className: 'pha-doc' + (s.selectedId === d.id ? ' sel' : ''), key: d.id, title: 'doc #' + d.id, onClick: () => openSearchDoc(d.id) },
          h('span', { className: 'pha-doc-id' }, docNumberLabel(d.id)),
          h('span', { className: 'pha-chip busy' }, d.count + ' hit' + (d.count > 1 ? 's' : '')),
          h('span', { className: 'pha-doc-name', title: d.filename }, d.filename),
        )),
      )),
    ) : h('div', { className: 'pha-empty' }, 'No matches')
  } else if (s.recordMode) {
    const rf = s.recordFilters || {}
    const recLimit = Number(s.recordsLimit) || 25
    const recOffset = Number(s.recordsOffset) || 0
    const recTotal = Number(s.recordsTotal) || 0
    const recFrom = recTotal === 0 ? 0 : recOffset + 1
    const recTo = Math.min(recOffset + recLimit, recTotal)
    body = h('div', null,
      h('div', { className: 'pha-group-h' }, 'encoded records' + (recTotal ? '  (' + recTotal + ')' : '')),
      h('div', { className: 'pha-rec-filters' },
        recordEncoderKeys.length
          ? h('select', {
              className: 'pha-input',
              value: rf.encoder || '',
              title: 'only records produced by this encoder',
              onChange: (e) => applyRecordFilters({ encoder: e.target.value }),
            },
              h('option', { value: '' }, 'all encoders'),
              recordEncoderKeys.map((k) => h('option', { key: 'renc-' + k, value: k }, k)))
          : h('input', {
              className: 'pha-input', placeholder: 'encoder', value: rf.encoder || '',
              onChange: (e) => patchRecordFilters({ encoder: e.target.value }),
              onKeyDown: (e) => { if (e.key === 'Enter') applyRecordFilters({ encoder: e.target.value }) },
            }),
        h('input', {
          className: 'pha-input', placeholder: 'kind', value: rf.kind || '',
          onChange: (e) => patchRecordFilters({ kind: e.target.value }),
          onKeyDown: (e) => { if (e.key === 'Enter') applyRecordFilters({ kind: e.target.value }) },
        }),
        h('input', {
          className: 'pha-input', placeholder: 'field NAME=VALUE', value: rf.field || '',
          title: 'match one encoder field: NAME=VALUE',
          onChange: (e) => patchRecordFilters({ field: e.target.value }),
          onKeyDown: (e) => { if (e.key === 'Enter') applyRecordFilters({ field: e.target.value }) },
        }),
        h('label', { className: 'pha-rec-ignore', title: 'ignore upper/lower case in the field filter' },
          h('input', { type: 'checkbox', checked: !!rf.ignoreCase, onChange: (e) => applyRecordFilters({ ignoreCase: !!e.target.checked }) }),
          'ignore case'),
        h('select', {
          className: 'pha-input', value: String(recLimit), title: 'records per page',
          onChange: (e) => { const lim = Number(e.target.value) || 25; setState((x) => ({ ...x, recordsLimit: lim })); loadArchiveRecords(rf, 0, lim) },
        }, [10, 25, 50, 100].map((n) => h('option', { key: 'rlim-' + n, value: String(n) }, n + ' / page'))),
      ),
      h('div', { className: 'pha-rec-pager' },
        h('button', { className: 'pha-btn small', disabled: recOffset <= 0, title: 'previous page of records', onClick: () => loadArchiveRecords(rf, Math.max(0, recOffset - recLimit), recLimit) }, '‹ prev'),
        h('span', { className: 'pha-muted' }, (recTotal ? recFrom + '–' + recTo : '0') + ' / ' + recTotal),
        h('button', { className: 'pha-btn small', disabled: recOffset + recLimit >= recTotal, title: 'next page of records', onClick: () => loadArchiveRecords(rf, recOffset + recLimit, recLimit) }, 'next ›'),
      ),
      (s.records && s.records.length)
        ? h('div', { className: 'pha-group' }, s.records.map((r) => recordArchiveRow(r)))
        : h('div', { className: 'pha-empty' }, s.recordLoading ? 'Loading records…' : 'No records'),
      s.recordsErr ? h('div', { className: 'pha-muted' }, s.recordsErr) : null,
    )
  } else {
    if (s.docsErr) {
      body = h('div', { className: 'pha-err' }, s.docsErr)
    } else if (!s.docs) {
      body = h('div', { className: 'pha-empty' }, 'Loading documents…')
    } else {
      const tree = buildDocTree(s.docs)
      const filterText = docFilter.trim()
      const wantedId = parseNumberQuery(filterText)
      const filtered = (filterText || wantedId !== null)
        ? filterDocTree(tree.roots, filterText, { docId: wantedId })
        : null
      const entries = filtered || treeEntries(tree.roots)
      const shown = filtered ? matchedDocCount(entries) : tree.totalDocs
      body = h('div', null,
        docTreeBlock(tree, filtered, entries, shown),
        unscannedList,
        inboxList,
        noteList,
        defGroups,
        collEncGroups,
        modelGroups,
      )
    }
  }
  // What the last "open" press did (the OS app is launched on the archive machine,
  // so the answer — the opened path, or why nothing opened — is worth showing).
  const sourceNotice = s.srcMsg ? h('div', {
    className: 'pha-muted',
    title: s.srcMsg,
    style: { fontSize: 11, padding: '0 2px 4px', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
  }, s.srcMsg) : null
  const left = h('div', { className: 'pha-left', style: { width: leftPct + '%' } }, searchHeader, sourceNotice, body)

  let right
  if (s.inboxSel) {
    const sel = s.inboxSel
    const plan = s.inboxPlan
    right = h('div', { className: 'pha-right' },
      h('div', null,
        h('strong', null, (sel.kind === 'collection' ? 'inbox collection — ' : 'inbox document — ') + sel.label),
        h('div', { className: 'pha-muted' }, 'inbox/' + sel.rel_path),
      ),
      h('div', { className: 'pha-muted' },
        (sel.kind === 'collection'
          ? sel.documents + ' document(s) in this collection'
          : (sel.kindOf || 'file') + ' · one document')
        + (sel.bytes === undefined ? '' : ' · ' + fmtBytes(sel.bytes))
        + ' · on hold — never scanned'),
      h('div', { className: 'pha-muted' },
        'moving it puts it in ' + (sel.rel_path ? 'dropbox/' + sel.rel_path : 'the dropbox') + '; run `pha scan` afterwards to ingest it'),
      h('div', { style: { display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' } },
        h('button', { className: 'pha-btn primary', disabled: !!s.inboxBusy, onClick: planInboxMove }, plan ? 'Re-plan move' : 'Move to Dropbox'),
        plan ? h('button', { className: 'pha-btn', disabled: !!s.inboxBusy, onClick: doInboxMove },
          'Confirm move (' + plan.files + ' file' + (plan.files === 1 ? '' : 's') + ')') : null,
        plan ? h('button', { className: 'pha-btn', disabled: !!s.inboxBusy, onClick: () => setState((x) => ({ ...x, inboxPlan: null })) }, 'Cancel') : null,
        h('button', {
          className: 'pha-btn small',
          title: 'open the parked ' + (sel.kind === 'collection' ? 'folder' : 'item') + ' in your default app',
          onClick: () => openSource({ under: 'inbox', rel: sel.rel_path }),
        }, 'Open'),
        h('button', { className: 'pha-btn small', onClick: refreshStatus }, '⟳ Refresh'),
      ),
      plan ? h('div', { className: 'pha-muted' },
        (plan.would_move || []).map((m, k) => h('div', { key: 'ibp' + k }, 'will move ' + m.files + ' file(s): ' + m.from + '  →  ' + m.to))
          .concat([h('div', { key: 'ibp-hint' }, 'nothing has moved yet — confirm to do it')])) : null,
      s.statusErr ? h('div', { className: 'pha-err' }, s.statusErr) : null,
      h('div', { className: 'pha-content' },
        h('div', { className: 'pha-md' },
          h('p', null, 'The inbox mirrors the dropbox: a parked collection lives at ',
            h('code', null, 'inbox/collections/<name>/'), '. Nothing here is transcribed or indexed.'),
          h('p', null, 'Moving keeps the relative layout, so ',
            h('code', null, sel.rel_path ? 'inbox/' + sel.rel_path : 'inbox/'),
            ' becomes ',
            h('code', null, sel.rel_path ? 'dropbox/' + sel.rel_path : 'dropbox/'),
            '.'))),
    )
  } else if (s.inboxMsg) {
    right = h('div', { className: 'pha-empty' }, s.inboxMsg)
  } else if (s.configMode) {
    const c = s.config
    const res = c && c.resolved
    right = h('div', { className: 'pha-right' },
      h('div', null,
        h('strong', null, 'collection config' + (c && c.target ? ' — ' + c.target : '')),
        // the path of the pha.yaml actually in scope, above its content
        h('div', { className: 'pha-muted' }, (c && c.path) || '…'),
      ),
      (c && c.inherited) ? h('div', { className: 'pha-muted' },
        'inherited from an upper folder — this directory has no pha.yaml of its own (none is created)') : null,
      (c && c.generated) ? h('div', { className: 'pha-muted', style: { color: 'var(--dsw-alias-state-warn-primary,#e8890c)' } },
        'generated pha.yaml from the legacy configuration — review it') : null,
      (c && c.legacy_files && c.legacy_files.length) ? h('div', { className: 'pha-muted' },
        'legacy selection file(s) still present: ' + c.legacy_files.join(', ')) : null,
      h('div', { style: { display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' } },
        h('button', { className: 'pha-btn small', disabled: !(c && c.path), title: 'Open this pha.yaml in your default editor', onClick: configEdit }, 'Edit'),
        h('button', { className: 'pha-btn small', onClick: () => setState((x) => ({ ...x, configMode: false })) }, '← back to page'),
      ),
      s.configMsg ? h('div', { className: 'pha-muted', style: { fontSize: 12 } }, s.configMsg) : null,
      res ? h('div', null,
        h('div', { className: 'pha-muted' }, 'palaeographer: ' + (res.palaeographer.id || '—')
          + (res.palaeographer.model ? ' · ' + res.palaeographer.model : '')
          + (res.palaeographer.source ? '  ← ' + res.palaeographer.source : '')),
        h('div', { className: 'pha-muted' }, 'editor: ' + (res.editor.id || 'none')
          + (res.editor.model ? ' · ' + res.editor.model : '')
          + (res.editor.source ? '  ← ' + res.editor.source : '')),
        (res.problems && res.problems.length) ? h('div', { className: 'pha-err' }, 'problems: ' + res.problems.join('; ')) : null,
        (res.encoders && res.encoders.length)
          ? h('div', { className: 'pha-muted' }, 'encoders (' + res.encoders.length + '):')
          : h('div', { className: 'pha-muted' }, 'encoders: none'),
        (res.encoders || []).map((e) => h('div', { className: 'pha-doc', key: 'enc-' + e.id + (e.path || ''), style: { cursor: 'default' } },
          h('span', { className: 'pha-chip dim' }, 'encoder'),
          h('span', { className: 'pha-doc-name', title: e.path || '' },
            e.id + (e.model ? ' · ' + e.model : '') + (e.pages ? ' · pages ' + e.pages : '')),
          e.path ? h('button', { className: 'pha-btn small', title: 'Open this encoder in your default editor', onClick: () => openFilePath(e.path) }, 'Edit') : null,
        )),
      ) : null,
      (c && c.content) ? h('pre', { className: 'pha-pre' }, c.content)
        : h('div', { className: 'pha-empty' }, s.configMsg || 'Loading configuration…'),
    )
  } else if (s.defMode && s.selectedDef) {
    const fd = splitFront(s.selectedDef.content)
    right = h('div', { className: 'pha-right' },
      h('div', null,
        h('strong', null, s.selectedDef.kind + ' / ' + s.selectedDef.name),
        h('div', { className: 'pha-muted' }, s.selectedDef.path),
      ),
      h('div', { style: { display: 'flex', gap: 6, alignItems: 'center' } },
        h('button', { className: 'pha-btn small', title: 'Open this file in your default editor (the OS picks the app)', onClick: defEdit }, 'Edit'),
      ),
      s.defMsg ? h('div', { className: 'pha-muted', style: { fontSize: 12 } }, s.defMsg) : null,
      fd.front ? h('pre', { className: 'pha-pre', style: { maxHeight: '30vh' } }, fd.front) : null,
      h('div', { className: 'pha-md' }, renderMd(fd.body, { imageSrc: imageSrcFor })),
    )
  } else if (s.defMode && !s.selectedDef) {
    right = h('div', { className: 'pha-empty' }, s.defMsg || 'Loading definition…')
  } else if (s.noteMode && s.selectedNote) {
    right = h('div', { className: 'pha-right' },
      h('div', null, h('strong', null, s.selectedNote.name), h('div', { className: 'pha-muted' }, s.selectedNote.path)),
      s.noteMsg ? h('div', { className: 'pha-err' }, s.noteMsg) : null,
      renderNote(s.selectedNote.content, {
        onNote: openNote,
        onCitation: openCitation,
        onAnchor: scrollToAnchor,
        noteNames: noteNames,
        imageSrc: imageSrcFor,
      }),
    )
  } else if (s.noteMode && !s.selectedNote) {
    right = h('div', { className: 'pha-empty' }, s.noteMsg || 'Loading note…')
  } else if (!s.detail) right = h('div', { className: 'pha-empty' }, searchMode ? 'Select a matching document to see its matched pages.' : 'Select a document or note to read it.')
  else if (!s.detail.doc) right = h('div', { className: 'pha-empty' }, 'Document not found in the archive.')
  else {
    const d = s.detail.doc
    const lease = leaseFor(s.status, d.id)
    const totalPages = d.page_count || Math.max(1, (s.detail.pages || []).length)
    const curPage = s.pageReq ? s.pageReq.page : null
    const selIsEdited = !!(s.pageReq && s.pageReq.edited)
    const effRange = (curPage && curPage >= 1 && curPage <= totalPages) ? curPage : range
    const pv = s.page
    const listPages = s.detail.pages || []
    // Raw transcription reads best as plain text (a faithful transcript whose incidental
    // markup should stay visible); the edited variant as rendered markdown.
    const plain = s.plainOverride === null ? !selIsEdited : s.plainOverride
    const hasEdited = editors.length > 0
    const pendingSet = new Set((s.pendingPages || []).map((x) => x.page_no))
    const pendingCount = (s.pendingPages || []).length
    // `pha page --json` already carries the stable `pha serve` address for this exact
    // page (slug + printed page number, resolved per request by the server), so the
    // view renders a link to the browser viewer instead of rebuilding the URL. It is
    // a convenience only: `pha serve` must be running on this machine for it to answer.
    const serveLink = (pv && pv.page_url)
      ? h('div', { className: 'pha-serve' },
          h('a', {
            className: 'pha-serve-link',
            href: pv.page_url,
            target: '_blank',
            rel: 'noopener',
            title: 'Open this page in the pha serve viewer — roomier to read in a browser tab. '
              + 'It needs `pha serve` running on this machine.',
          }, 'Open in pha serve ↗'),
          h('span', { className: 'pha-serve-hint' }, 'pha serve must be running'),
        )
      : null
    // image-only mode: let the render fill the pane instead of sharing half with text
    // The image always takes the width it is given: the whole pane when the text is off,
    // and the divider's share when both are shown (the <img> itself is width:100%, so it
    // expands to the right margin instead of sitting at its natural size).
    const mediaBlock = showImg
      ? h('div', {
          className: 'pha-media',
          style: textOn
            ? { flex: '0 0 ' + mediaPct + '%', maxWidth: mediaPct + '%' }
            : { flex: '1 1 auto', maxWidth: '100%' },
        },
          (imgSrc && !imgFailed)
            ? h('img', {
                className: 'pha-img',
                src: imgSrc,
                alt: 'page',
                // A missing render (or a page whose image is gone) must say so instead
                // of leaving the browser's broken-image glyph in the pane.
                onError: () => setImgFailed(true),
              })
            : h('div', { className: 'pha-empty' }, 'No render image'),
          serveLink)
      : null
    const mediaSplit = (showImg && textOn)
      ? h('div', {
          className: 'pha-vsplit' + (draggingMedia ? ' drag' : ''),
          title: 'drag to resize the image',
          onPointerDown: startMediaDrag,
          onPointerMove: dragMediaMove,
          onPointerUp: endMediaDrag,
          onPointerCancel: endMediaDrag,
          onLostPointerCapture: endMediaDrag,
        })
      : null
    // The reading pane's third view: the record(s) that start on the selected page.
    // A page can carry more than one (e.g. apparatus section + document), and the
    // record selected in the index is highlighted among them.
    const pageRecCards = (s.pageRecords || []).slice()
    if (s.selectedRecordId !== null && s.selectedRecordId !== undefined
        && !pageRecCards.some((r) => r && r.id === s.selectedRecordId)) {
      const sel = (s.records || []).find((r) => r && r.id === s.selectedRecordId)
      if (sel) pageRecCards.unshift(sel)
    }
    const recordPane = h('div', { className: 'pha-text' },
      h('div', { className: 'pha-muted' },
        'page ' + (s.pageReq ? s.pageReq.page : '') + ' · ' +
        (s.pageRecordsLoading
          ? 'loading records…'
          : pageRecCards.length + ' record' + (pageRecCards.length === 1 ? '' : 's') + ' for this page')),
      s.pageRecordsErr ? h('div', { className: 'pha-err' }, s.pageRecordsErr) : null,
      pageRecCards.map((rec) => {
        const data = (rec && rec.data) || {}
        const selected = rec && rec.id === s.selectedRecordId
        const fields = Object.keys(data).filter((k) => k !== 'text'
          && data[k] !== null && data[k] !== undefined && data[k] !== '')
        return h('div', { className: 'pha-record' + (selected ? ' sel' : ''), key: 'pane-record-' + rec.id },
          h('div', { className: 'pha-record-h' },
            h('span', { className: 'pha-rec-id' }, '#' + rec.id),
            h('span', { className: 'pha-chip dim' }, (rec.encoder || '?') + '/' + (rec.kind || '?')),
            (rec.page_no !== null && rec.page_no !== undefined)
              ? h('span', { className: 'pha-muted' }, 'p.' + rec.page_no) : null),
          data.text ? h('pre', { className: 'pha-pre' }, String(data.text)) : null,
          fields.length ? h('table', { className: 'pha-bib-table' },
            h('tbody', null, fields.map((k) => h('tr', { key: k },
              h('td', { className: 'pha-bib-k' }, k),
              h('td', null, typeof data[k] === 'object'
                ? JSON.stringify(data[k], null, 2) : String(data[k])))))) : null,
        )
      }),
      (!s.pageRecordsLoading && !s.pageRecordsErr && !pageRecCards.length)
        ? h('div', { className: 'pha-muted' },
            'No encoder records START on this page (records spanning it from an earlier page are not listed yet).')
        : null,
    )
    let textBlock = null
    if (textOn) {
      textBlock = s.textMode === 'record' ? recordPane : (s.pageErr ? h('div', { className: 'pha-text' },
        h('div', { className: 'pha-err' }, s.pageErr),
        (s.pageReq && s.pageReq.edited && !hasEdited) ? h('div', { className: 'pha-muted' },
          'this document has no edited text in the archive yet — run that pass, then Refresh.') : null,
      ) : pv ? h('div', { className: 'pha-text' },
        h('div', { className: 'pha-muted' }, 'page ' + (s.pageReq ? s.pageReq.page : '') + ' · ' + (pv.variant || '') + (pv.reviewed ? ' · reviewed' : '')),
        h('div', { className: 'pha-muted' }, pv.page_file || ''),
        plain ? h('pre', { className: 'pha-pre' }, pv.text || '(empty)') : h('div', { className: 'pha-md' }, renderMd(pv.text || '', { imageSrc: imageSrcFor })),
      ) : (s.pageLoading ? h('div', { className: 'pha-empty' }, 'Loading page…') : h('div', { className: 'pha-empty' }, 'Select a page to read its text.')))
    }
    const bibLive = (s.bib && s.bib.found) ? s.bib : null
    const refText = (bibLive && bibLive.reference) || d.reference || null
    const modsOnly = !!((bibLive && bibLive.sidecar) && /\.mods\.xml$/i.test(bibLive.sidecar))
    // The document's *page list* is a navigation slot, and records are another way to
    // navigate the same document: one small switch replaces the page strip with the
    // document's encoder rows. The page CONTEXT (image + raw/edited reading) is not
    // part of that slot and always stays visible, so browsing records never hides
    // what the selected page says.
    const listMode = s.listMode === 'records' ? 'records' : 'pages'
    const docRecordRows = (!s.recordMode && s.records) ? s.records : null
    const docRecordCount = docRecordRows ? docRecordRows.length : 0
    const docRecordTotal = Number(s.recordsTotal) || docRecordCount
    const listTabs = !s.recordMode ? h('div', { className: 'pha-tabs' },
      h('button', {
        className: 'pha-btn small' + (listMode === 'pages' ? ' on' : ''),
        title: 'browse this document by page',
        onClick: () => setState((x) => ({ ...x, listMode: 'pages' })),
      }, 'Pages'),
      h('button', {
        className: 'pha-btn small' + (listMode === 'records' ? ' on' : ''),
        title: 'browse this document by its encoder records (the page context stays visible)',
        onClick: () => setState((x) => ({ ...x, listMode: 'records' })),
      }, 'Records', docRecordTotal ? h('span', { className: 'pha-tab-count' }, '(' + docRecordTotal + ')') : null),
    ) : null
    const recordsBlock = (!s.recordMode && listMode === 'records')
      ? h('div', { className: 'pha-rec-block pha-rec-browser' },
          s.recordLoading && !docRecordCount ? h('div', { className: 'pha-muted' }, 'loading encoded records…') : null,
          s.recordsErr ? h('div', { className: 'pha-err' }, s.recordsErr) : null,
          docRecordCount ? groupRecords(docRecordRows).map((g) => h('div', { className: 'pha-rec-group', key: 'rg-' + g.encoder },
            h('div', { className: 'pha-rec-encoder' }, g.encoder),
            g.kinds.map((k) => h('div', { key: 'rk-' + g.encoder + '-' + k.kind },
              h('div', { className: 'pha-rec-kind' }, k.kind + ' (' + k.rows.length + ')'),
              h('div', { className: 'pha-rec-list' }, k.rows.map((r) => recordDocRow(r, d.id))),
            )),
          )) : (s.recordLoading || s.recordsErr ? null
            : h('div', { className: 'pha-muted' }, 'No encoded records for this document yet — run `pha encode`.')),
          (docRecordCount && docRecordCount < docRecordTotal) ? h('div', { className: 'pha-rec-more' },
            h('button', {
              className: 'pha-btn small', disabled: !!s.recordLoading,
              title: 'load the next page of this document\'s records',
              onClick: () => loadMoreDocRecords(d.id),
            }, s.recordLoading ? 'loading…' : 'Load more'),
            h('span', { className: 'pha-muted' }, 'showing ' + docRecordCount + ' of ' + docRecordTotal),
          ) : null,
        )
      : null
    const showPages = s.recordMode || listMode === 'pages'
    right = h('div', { className: 'pha-right' },
      h('div', null,
        h('strong', null, '#' + d.id + ' ' + d.filename),
        // the formatted reference, as the archive's own `pha bib`/`pha cite` render it
        refText ? h('div', { className: 'pha-ref' }, refText) : null,
        h('div', { className: 'pha-muted' }, (d.path || '') + ' · ' + (d.kind || '')),
      ),
      h('div', { style: { display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' } },
        h('span', { className: 'pha-chip ' + statusClass(d.status) }, d.status || '?'),
        lease ? h('span', { className: 'pha-chip busy', title: handoverTitle(lease) },
          'out on hand-over' + (lease.worker ? ' → ' + lease.worker : '')) : null,
        (lease && !d.page_count)
          ? h('span', { className: 'pha-chip' }, 'pages on the worker')
          : h('span', { className: 'pha-chip' }, (d.page_count || 0) + ' pages'),
        h('button', {
          className: 'pha-btn small',
          title: 'open the original document in your default app (its PDF, image, or folder of page images)',
          onClick: () => openSource({ doc: d.id }),
        }, 'Open source'),
        h('button', { className: 'pha-btn small', title: "Show this collection's pha.yaml configuration (resolved, generating it only when none is in scope)", onClick: openConfig }, 'Config'),
        h('button', {
          className: 'pha-btn small',
          title: 'Put this document/page/variant (and its reference) into the message box, to ask about what you are reading',
          onClick: askAboutThis,
        }, 'Ask in Chat'),
        bibLive ? h('button', { className: 'pha-btn small' + (bibOpen ? ' on' : ''), title: 'the reference record and its sidecar', onClick: () => setBibOpen(!bibOpen) }, 'Reference') : null,
        (bibLive && bibLive.verified === false) ? h('span', { className: 'pha-chip busy', title: 'machine-drafted or imported — confirm the source before citing it' }, 'unverified reference') : null,
      ),
      (bibOpen || (bibLive && bibLive.verified === false && !refText)) ? h('div', { className: 'pha-bib' },
        s.bibErr ? h('div', { className: 'pha-err' }, s.bibErr) : null,
        bibLive ? h('div', null,
          h('div', { className: 'pha-muted' },
            (bibLive.source_format || '?') + ' · ' + (bibLive.sidecar || '(no sidecar path)')
            + (bibLive.verified === false ? ' · unverified' : ' · verified')),
          bibLive.warning ? h('div', { className: 'pha-err' }, bibLive.warning) : null,
          bibLive.bibliography ? h('table', { className: 'pha-bib-table' },
            h('tbody', null, Object.keys(bibLive.bibliography).map((k) => {
              const v = bibFieldValue(bibLive.bibliography[k])
              return v ? h('tr', { key: k }, h('td', { className: 'pha-bib-k' }, k), h('td', null, v)) : null
            }))) : null,
          h('div', { style: { display: 'flex', gap: 6, alignItems: 'center', marginTop: 6, flexWrap: 'wrap' } },
            (!modsOnly && bibLive.sidecar) ? h('button', { className: 'pha-btn small', title: 'Open this sidecar in your default editor', onClick: () => editSidecar(bibLive.sidecar) }, 'Edit sidecar') : null,
            modsOnly ? h('span', { className: 'pha-muted' }, 'MODS is an interchange format — `pha bib ' + d.id + ' --to-json --write` makes it editable') : null,
          ),
        ) : h('div', { className: 'pha-muted' }, 'no bibliographic reference for this document (presence-only — a reference is never inherited)'),
      ) : null,
      h('div', { className: 'pha-body' },
        h('div', {
          className: 'pha-index',
          style: { flex: '0 0 ' + indexPct + '%' },
        },
          listTabs,
          h('div', { className: 'pha-list-pane' },
            recordsBlock,
            showPages ? h('div', { className: 'pha-pages' },
        h('div', { className: 'pha-jump' },
          h('span', { className: 'pha-muted' }, (searchMode ? listPages.length + ' matched / ' : '') + totalPages + ' pages'),
          h('input', { className: 'pha-num', type: 'number', min: 1, max: totalPages, value: jump, placeholder: 'page #', onChange: (e) => setJump(e.target.value), onKeyDown: (e) => { if (e.key === 'Enter') goTo(Number(jump)) } }),
          h('button', { className: 'pha-btn small', onClick: () => goTo(Number(jump)) }, 'Go'),
          h('input', { className: 'pha-range', type: 'range', min: 1, max: totalPages, value: effRange, onChange: (e) => { const v = Number(e.target.value); setRange(v); openPage(v, selIsEdited) } }),
          h('span', { className: 'pha-muted' }, effRange + ' / ' + totalPages),
        ),
        listPages.length ? h('div', { className: 'pha-strip' }, listPages.map((p) => {
          const dv = (searchMode && s.searchPageVariant) ? (s.searchPageVariant[p.page_no] === 'edited') : selIsEdited
          const pend = pendingSet.has(p.page_no)
          return h('span', { className: 'pha-page' + (curPage === p.page_no ? ' sel' : '') + (pend ? ' pending' : ''), key: p.id, title: (pend ? 'edited in the library — not imported yet (pha review)\n' : '') + 'status: ' + (p.status || '?'), onClick: () => { openPage(p.page_no, dv); setRange(p.page_no) } }, p.page_no)
        })) : h('div', { className: 'pha-muted' },
          searchMode ? 'No matched pages…'
            : lease ? ('No pages here yet — this document is out on hand-over to ' +
                (lease.worker || 'another machine') +
                '. Its pages are produced there and appear after `pha handoff fetch`.')
            : 'No pages…'),
      ) : null,
          ),
        ),
        h('div', {
          className: 'pha-hsplit' + (draggingIndex ? ' drag' : ''),
          title: 'drag to resize the page-list / records panel (the reading pane keeps the rest)',
          onPointerDown: startIndexDrag,
          onPointerMove: dragIndexMove,
          onPointerUp: endIndexDrag,
          onPointerCancel: endIndexDrag,
          onLostPointerCapture: endIndexDrag,
        }),
        h('div', { className: 'pha-reading' },
          h('div', { style: { display: 'flex', gap: 6, flexWrap: 'wrap', alignItems: 'center' } },
            h('button', { className: 'pha-btn small' + (showImg ? ' on' : ''), title: 'show/hide the page image', onClick: () => setShowImg(!showImg) }, 'Image'),
        h('button', { className: 'pha-btn small' + (textOn ? ' on' : ''), title: 'show/hide the text pane', onClick: () => setTextOn(!textOn) }, 'Text'),
        textOn ? h('button', { className: 'pha-btn small' + (s.textMode === 'raw' ? ' primary' : ''), title: 'the raw transcription of this page', onClick: () => { if (s.pageReq) openPage(s.pageReq.page, false) } }, 'Raw') : null,
        textOn ? h('button', { className: 'pha-btn small' + (s.textMode === 'edited' ? ' primary' : ''), disabled: !hasEdited, title: hasEdited ? ('the edited text of this page (editor: ' + editors.join(', ') + ')') : 'this document has no edited text yet — run: pha edit', onClick: () => { if (s.pageReq) openPage(s.pageReq.page, true) } }, hasEdited ? ('Edited (' + editors.join(', ') + ')') : 'Edited') : null,
        textOn ? h('button', { className: 'pha-btn small' + (s.textMode === 'record' ? ' primary' : ''), disabled: !s.pageReq, title: 'the encoder records that START on this page (all of them)', onClick: () => { if (!s.pageReq) return; setState((x) => ({ ...x, textMode: 'record', selectedRecordId: null })); loadPageRecords(s.pageReq.doc, s.pageReq.page) } }, 'Record') : null,
        (textOn && s.textMode !== 'record') ? h('button', { className: 'pha-btn small' + (plain ? ' on' : ''), title: plain ? 'shown as plain text — click to render it as markdown' : 'shown as rendered markdown — click for plain text', onClick: () => setState((x) => ({ ...x, plainOverride: !plain })) }, plain ? 'MD' : 'TXT') : null,
        h('span', { className: 'pha-spacer' }),
        h('button', { className: 'pha-btn small', title: 'Open this page in your default markdown editor (the OS picks the app)', onClick: editOpen }, 'Edit'),
      ),
      (!hasEdited && textOn) ? h('div', { className: 'pha-muted', style: { fontSize: 12 } },
        'no edited text in the archive for this document yet'
        + (d.editor ? ' (editor ' + d.editor + ')' : ' (no editor configured)')
        + ' — the Edited button has nothing to show until the edit pass has run.') : null,
      pendingCount ? h('div', { className: 'pha-muted', style: { fontSize: 12, color: 'var(--dsw-alias-state-warn-primary,#e8890c)' } },
        '✏️ ' + pendingCount + ' page(s) edited in the library — not imported into the archive yet. '
        + 'Run: pha review' + ((s.pendingNeeds && s.pendingNeeds.edit) ? ' · pha edit · pha reindex' : ' · pha reindex')
        + ' (page numbers in amber)') : null,
      s.editMsg ? h('div', { className: 'pha-muted', style: { fontSize: 12 } }, s.editMsg) : null,
      h('div', { className: 'pha-content' },
        mediaBlock,
        mediaSplit,
        textBlock,
        (!mediaBlock && !textBlock) ? h('div', { className: 'pha-empty' }, 'Nothing to show — toggle image or text.') : null,
      ),
        ),
      ),
    )
  }

  return h('div', { className: 'pha-root', ref: setRootEl },
    top,
    h('div', { className: 'pha-main' },
      left,
      h('div', { className: 'pha-split' + (dragging ? ' drag' : ''), onPointerDown: startDrag, onPointerMove: dragMove, onPointerUp: endDrag, onPointerCancel: endDrag, onLostPointerCapture: endDrag }),
      right,
    ),
  )
}

// Cordis service inject. The `slots` service (provided by the harness's
// client-ui-renderer) must be present BEFORE `apply` runs, or `ctx.get('slots')`
// returns undefined and the PHA tab silently never registers. This static inject
// list is a DIFFERENT mechanism from the package.json `dsh.client.inject` array
// (which only orders bundle arrival) — cordis waits for the services listed here.
const inject =  ['slots']

function registerPhaView(scope) {
  const slots = scope.slots || scope.get('slots')
  if (!slots) return
  scope.effect(() => {
    const id = 'dsh-pha-css'
    if (typeof document !== 'undefined' && document.querySelector('style[data-pha]') === null) {
      const tag = document.createElement('style')
      tag.dataset.pha = id
      tag.textContent = CSS
      document.head.appendChild(tag)
    }
    return () => { const tag = document.querySelector('style[data-pha]'); if (tag) tag.remove() }
  })
  slots.inject('conversation.view', () => slots.register(
    { name: 'conversation.view', id: 'pha', order: 30, label: 'PHA' },
    PhaView,
  ))
}

const apply =  (ctx) => {
  // Never bail out when `slots` is not resolved yet: the static inject above makes
  // cordis wait for it, but if a loader hands us a scope where the service is still
  // arriving, `ctx.inject` opens a child scope that applies when it does. The old
  // `if (!slots) return` turned that race into a view that silently never appeared.
  ctx.inject(['slots'], (scope) => { registerPhaView(scope) })
}

		exports.apply = apply;
		if (typeof inject !== "undefined") exports.inject = inject;
		return module.exports;
	}
});