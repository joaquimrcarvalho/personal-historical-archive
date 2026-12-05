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

export const COLLECTIONS_ROOT = 'collections'
export const ROOT_LABEL = '(archive root)'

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
export function buildDocTree(docs) {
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
export function branchChain(dirPath) {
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
export function allBranchPaths(roots) {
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
export function treeEntries(roots) {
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
export function filterDocTree(roots, query, opts) {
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
export function matchedDocCount(entries) {
  return (entries || []).reduce((sum, entry) => sum + (Number(entry && entry.matchCount) || 0), 0)
}
