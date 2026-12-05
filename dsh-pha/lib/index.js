// This plugin deliberately imports no harness package. A profile install links
// the package (pnpm `link:`), so the ESM loader resolves it to this real path
// and any bare import of a harness package (`@deepseek-ai/dsh-tools`) would be
// looked up from here — outside the profile's node_modules — and fail, which
// makes the whole harness refuse to start ("plugin(s) failed to load"). The
// only imports are Node builtins (node:fs/path/url), which resolve in core.
// Tool definitions are therefore built as plain objects, exactly the raw JSON
// Schema `defineTool` compiles to, and registered on the `tools` service.

import { createReadStream, existsSync, realpathSync, statSync } from 'node:fs'
import { homedir } from 'node:os'
import { dirname, resolve } from 'node:path'
import { fileURLToPath } from 'node:url'

const name = 'dsh-pha'
const inject = ['subprocess', 'tools']

const MAX = 4 * 1024 * 1024
const JOB_MAX = 16 * 1024 * 1024

// pha reports paths with NATIVE separators (`C:\...` from `pha info --json` on
// Windows), while every path this plugin builds or compares uses '/'. Normalize
// both sides to one form: absolute, forward slashes, no trailing slash.
// resolve() also collapses any `..`, which is what makes the definition-file
// gate below a real containment check instead of a string prefix test.
function normPath(p) {
  return resolve(String(p)).replace(/\\/g, '/').replace(/\/+$/, '')
}

const DB_SCRIPT = [
  "import os, sqlite3, json, sys",
  // The script owns its own output encoding as well as inheriting UTF-8 mode, so
  // it is correct even when run outside the plugin (tests, a manual probe).
  "sys.stdout.reconfigure(encoding='utf-8', errors='replace')",
  'db = sys.argv[1]',
  'op = sys.argv[2]',
  'c = sqlite3.connect("file:" + db + "?immutable=1", uri=True)',
  'c.row_factory = sqlite3.Row',
  'q = c.cursor()',
  'def out(obj):',
  '    print(json.dumps(obj, ensure_ascii=False))',
  '    raise SystemExit(0)',
  '# Column lists and one schema probe, shared by every op.',
  "cols_docs = \"d.id, d.filename, d.path, d.dir_path, d.kind, d.page_count, d.status, d.palaeographer, d.editor, d.palaeographer_model, d.editor_model, d.error\"",
  'cols_doc = "d.id, d.filename, d.path, d.dir_path, d.kind, d.page_count, d.status, d.palaeographer, d.editor, d.palaeographer_model, d.editor_model, d.error, d.updated_at"',
  'bib_cols = "b.citation as reference, b.source_format as bib_format, b.sidecar_path as bib_sidecar, b.record_origin as bib_origin"',
  'null_cols = "null as reference, null as bib_format, null as bib_sidecar, null as bib_origin"',
  '# The snapshot table exists only once an archive has been migrated by a pha run, and',
  '# this plugin migrates nothing: join it when it is there, and report no references u2014',
  '# rather than failing the whole read u2014 when it is not.',
  'has_bib = q.execute("select 1 from sqlite_master where type = ? and name = ?", ("table", "document_bibliography")).fetchone() is not None',
  'bib_sel = bib_cols if has_bib else null_cols',
  'bib_join = " left join document_bibliography b on b.document_id = d.id" if has_bib else ""',
  '# Same idea for the encoder output: `records` exists only once an archive has been',
  '# encoded. Probe it so a view of an older archive reports no counts instead of failing.',
  'has_records = q.execute("select 1 from sqlite_master where type = ? and name = ?", ("table", "records")).fetchone() is not None',
  'if op == "documents":',
  '    rows = q.execute("select " + cols_docs + ", " + bib_sel + " from documents d" + bib_join + " order by d.id").fetchall()',
  "    held = []\n    # Sidecar presence is read FROM DISK, so it is right even on an archive whose\n    # snapshot table does not exist yet (presence-only: never inherited).\n    for r in rows:\n        d = dict(r)\n        p = d.get(\"path\") or \"\"\n        if os.path.isdir(p):\n            base, stem = p, os.path.basename(p)\n        else:\n            base, stem = os.path.dirname(p), os.path.splitext(os.path.basename(p))[0]\n        found = [os.path.join(base, stem + e) for e in (\".dc.json\", \".bib\", \".mods.xml\")]\n        found = [f for f in found if os.path.isfile(f)]\n        d[\"bib_sidecar_name\"] = found[0] if found else None\n        d[\"bib_sidecar_present\"] = bool(found)\n        held.append(d)\n    out(held)",
  'if op == "document":',
  '    ident = sys.argv[3]',
  '    doc = q.execute("select " + cols_doc + ", " + bib_sel + " from documents d" + bib_join + " where d.id = ? or d.filename = ? or d.path = ? limit 1", (ident, ident, ident)).fetchone()',
  '    if doc is None:',
  '        out(None)',
  '    d = dict(doc)',
  '    pages = q.execute("select id, page_no, status, error, reviewed_at, exported_at from pages where document_id = ? order by page_no", (d["id"],)).fetchall()',
  '    edits = q.execute("select p.page_no, pe.editor, pe.status, pe.error, pe.reviewed_at from page_edits pe join pages p on p.id = pe.page_id where p.document_id = ? order by p.page_no, pe.editor", (d["id"],)).fetchall()',
  '    out({"doc": d, "pages": [dict(r) for r in pages], "edits": [dict(r) for r in edits]})',
  'if op == "pagemeta":',
  '    pid = int(sys.argv[3]); pno = int(sys.argv[4])',
  '    r = q.execute("select d.sha256 as sha256, p.source_name as source_name from documents d left join pages p on p.document_id = d.id and p.page_no = ? where d.id = ?", (pno, pid)).fetchone()',
  '    out(dict(r) if r else None)',
  'if op == "recordcounts":',
  // One grouped count is cheap (no record bodies are read): the view badges each
  // document with how many encoder records it has.
  '    if not has_records:',
  '        out({})',
  '    rows = q.execute("select document_id, count(*) from records group by document_id").fetchall()',
  '    out({str(r[0]): r[1] for r in rows})',
  'out({"error": "unknown op: " + op})',
].join('\n')

const LIST_NOTES = "import os,sys,json\nsys.stdout.reconfigure(encoding='utf-8', errors='replace')\nd=sys.argv[1]\nout=[]\nfor f in sorted(os.listdir(d)) if os.path.isdir(d) else []:\n    if f.endswith('.md') and f.lower() != 'readme.md':\n        out.append({'name': f[:-3], 'file': f})\nprint(json.dumps(out, ensure_ascii=False))"
const READ_NOTE = "import sys\nsys.stdout.reconfigure(encoding='utf-8', errors='replace')\nsys.stdout.write(open(sys.argv[1], encoding='utf-8').read())"

function apply(ctx, config) {
  // pha resolves its project root (the directory holding config.yaml) from
  // PHA_HOME or the process cwd. The harness launches plugins with no
  // meaningful cwd, so a `projectRoot` config row (or PHA_HOME in the
  // environment) is the reliable machine-local pointer. PHA_HOME is passed to
  // every child because a built/installed pha has no checkout to fall back to.
  const configuredRoot = String((config && (config.projectRoot || config.phaHome)) || '').trim()
  const explicitRoot = configuredRoot || String(process.env.PHA_HOME || '').trim()
  // Zero-config fallback for the recommended install: this package lives at
  // <checkout>/dsh-pha/lib/index.js, so when it is linked from a pha checkout
  // the checkout root is its grandparent. Verify config.yaml before trusting
  // it, so a copy installed under node_modules never becomes a bogus
  // PHA_HOME that pha would seed definitions into.
  const packageRoot = dirname(dirname(realpathSync(fileURLToPath(import.meta.url))))
  const checkoutRoot = dirname(packageRoot)
  const autoRoot = existsSync(resolve(checkoutRoot, 'config.yaml')) ? checkoutRoot : ''
  const projectRoot = explicitRoot || autoRoot
  const configuredArchive = String((config && (config.archiveDir || config.archive_dir)) || '').trim()
  // Last resort: start pha in the user's home, where a home config.yaml (or
  // the user-level settings under ~/.config/pha) can be found. `/` was the old
  // fallback and can never carry a user's archive pointer.
  const cwd = projectRoot || homedir() || '/'
  const childEnv = {}
  if (projectRoot) childEnv.PHA_HOME = projectRoot
  if (configuredArchive) childEnv.PHA_ARCHIVE_DIR = configuredArchive
  // The harness decodes child output as UTF-8, but a Windows child otherwise
  // writes the machine's ANSI/OEM code page (cp950 on the machine that reported
  // this): non-ASCII page text arrives as mojibake, and one character outside
  // that code page kills the read ("UnicodeEncodeError: 'cp950' codec can't
  // encode character ..."). PEP 540 UTF-8 mode plus an explicit stdio encoding
  // make both `pha` and the helper scripts speak UTF-8 regardless of the locale.
  childEnv.PYTHONUTF8 = '1'
  childEnv.PYTHONIOENCODING = 'utf-8'
  const spawnEnv = Object.keys(childEnv).length ? childEnv : undefined
  const jobs = new Map()
  let jobSeq = 1
  let phaBin = null
  let pyBin = null
  let archiveDir = null
  let dbPath = null
  let discoverPromise = null
  // Whether the INSTALLED pha supports `open --source` (0.47.0+). The view ships
  // with the CLI in one release, but a profile can link a newer view beside an
  // older installed pha — then argparse answers "unrecognized arguments: --source"
  // and the reader gets a wall of usage text. Probe once, lazily.
  let sourceSupported = null

  async function firstResolvable(cands) {
    for (const cand of cands) {
      try {
        const r = await ctx.subprocess.resolveExecutable(cand)
        if (r) return r
      } catch (e) { /* try next */ }
    }
    return null
  }
  async function pha() {
    if (phaBin === null) {
      phaBin = await firstResolvable(['pha', '/Users/jrc/.local/bin/pha', '/usr/local/bin/pha', '/opt/homebrew/bin/pha'])
    }
    if (!phaBin) throw new Error('pha executable not found (tried PATH and common install dirs)')
    return phaBin
  }
  async function python() {
    if (pyBin === null) {
      // `python`/`py` are the Windows names (the `py` launcher is a real .exe; a
      // Microsoft Store `python3.exe` is a 0-byte app-exec alias that stat() —
      // and therefore resolveExecutable — cannot resolve, so it is skipped).
      pyBin = await firstResolvable(['python3', 'python', 'py', '/usr/bin/python3', '/opt/homebrew/bin/python3'])
    }
    if (!pyBin) throw new Error('python3 not found')
    return pyBin
  }

  function spawnOut(argv, opts) {
    const outMax = (opts && opts.outMax) || MAX
    const errMax = (opts && opts.errMax) || MAX
    return new Promise((resolve, reject) => {
      let handle
      try {
        handle = ctx.subprocess.spawn({
          argv,
          cwd,
          env: spawnEnv,
          graceMs: 1500,
          stdio: {
            stdin: 'ignore',
            stdout: { maxBytes: outMax, spill: { maxBytes: outMax * 4 } },
            stderr: { maxBytes: errMax, spill: { maxBytes: errMax * 4 } },
          },
        })
      } catch (e) { reject(e); return }
      handle.done.then(
        (o) => {
          // `readFrom(0)` returns only the retained TAIL when the stream exceeded
          // `maxBytes` (it drops the head), and flags `lossy`. Ignoring that flag is how
          // a large page image used to reach the browser as a bare base64 tail with no
          // `data:` prefix — an <img> that silently shows nothing. Callers that care
          // (the image route) check it; everything else keeps the tail as before.
          const so = handle.collected.stdout
          const se = handle.collected.stderr
          const ro = so ? so.readFrom(0) : { text: '', lossy: false }
          const re = se ? se.readFrom(0) : { text: '', lossy: false }
          resolve({ code: o.exitCode, signal: o.signal, out: ro.text, err: re.text, lossy: !!ro.lossy })
        },
        (e) => reject(e),
      )
    })
  }
  async function phaRun(args, opts) { return spawnOut([await pha(), ...args], opts) }
  async function pyRun(code, pyArgs) { return spawnOut([await python(), '-c', code, ...(pyArgs || [])]) }

  function discover() {
    if (dbPath) return Promise.resolve(dbPath)
    if (!discoverPromise) {
      discoverPromise = (async () => {
        // 1) cheapest and always correct: `pha info` reads only the config, opens
        //    no DB and probes no engine. This must come first — the view's initial
        //    load waits on discovery, and `pha doctor` queries the login shell.
        // `pha info` is authoritative about whether an archive is configured.
        // When it says `configured: false`, do NOT accept the project-root
        // fallback it also prints — that is exactly the tree pha would seed
        // definitions into, and the view must report "no archive" instead.
        let infoSaidUnconfigured = false
        try {
          const r = await phaRun(['info', '--json'])
          const data = parseJson(r.out)
          if (data && data.configured === false) infoSaidUnconfigured = true
          else if (data && data.archive_dir) {
            archiveDir = normPath(data.archive_dir)
            dbPath = data.db_path ? String(data.db_path) : archiveDir + '/archive.db'
            return dbPath
          }
        } catch (e) { /* fall through to the slower probes */ }
        if (infoSaidUnconfigured) {
          throw new Error('no pha archive is configured or found (pha info reported configured: false)')
        }
        // 2) `pha doctor --json` reports the archive but probes the engine binaries
        //    (tens of seconds when it queries the login-shell PATH).
        try {
          const r2 = await phaRun(['doctor', '--json'])
          const mm = String(r2.out || '').match(/\{[\s\S]*\}/)
          if (mm) {
            const data = JSON.parse(mm[0])
            if (data && data.archive) {
              archiveDir = normPath(data.archive)
              dbPath = archiveDir + '/archive.db'
              return dbPath
            }
          }
        } catch (e) { /* fall through */ }
        // 3) last resort: `pha status` (slowest) — its first line names the db.
        const r3 = await phaRun(['status'])
        const m = String(r3.out || '').match(/^archive:\s*(\S+archive\.db)\s*$/m)
        if (!m || !m[1]) throw new Error('cannot discover archive')
        dbPath = m[1]
        archiveDir = normPath(dbPath.replace(/archive\.db$/i, ''))
        return dbPath
      })().catch((e) => { discoverPromise = null; throw e })
    }
    return discoverPromise
  }

  async function runDb(op, extra) {
    await discover()
    const r = await pyRun(DB_SCRIPT, [dbPath, op, ...(extra || [])])
    if (r.code !== 0) throw new Error('db read failed: ' + String(r.err || r.out).slice(0, 500))
    return JSON.parse(String(r.out).trim())
  }

  function parseJson(text) {
    const t = String(text).trim()
    try { return JSON.parse(t) } catch (e) { /* fall through */ }
    const m = t.match(/\{[\s\S]*\}/)
    if (!m) throw new Error('unparsable pha output: ' + t.slice(0, 300))
    return JSON.parse(m[0])
  }

  // `pha page <doc> <page> --edited` exits 1 with a human message on stderr when there
  // is no edited text yet (and `pha edit`/`pha scan` messages read the same way). Show
  // that message verbatim — the GUI puts it in the text pane — instead of a JSON error.
  function cliFailure(r, fallback) {
    const first = String((r && (r.err || r.out)) || '')
      .split('\n').map((l) => l.trim()).filter(Boolean)[0]
    return first ? first.slice(0, 400) : fallback
  }

  const ACTIONS = ['scan', 'edit', 'encode', 'reindex', 'review', 'inbox']
  const PATH_RE = /^[\w./ -]+$/
  function buildArgv(action, a) {
    const argv = [action]
    if (a.path && PATH_RE.test(a.path) && a.path.length <= 300) argv.push('--path', a.path)
    if (a.doc && String(a.doc).length <= 20 && /^\d+$/.test(String(a.doc))) argv.push('--doc', String(a.doc))
    if (a.page && /^\d+$/.test(String(a.page)) && Number(a.page) < 100000) argv.push('--page', String(a.page))
    if (a.reprocess) argv.push('--reprocess')
    // The single-page rescan flags exist on `scan` only; a shared argv builder
    // must not hand them to edit/reindex/review (argparse would reject them).
    if (action === 'scan') {
      const NAME_RE = /^[\w.@+-]+$/
      if (a.palaeographer && NAME_RE.test(String(a.palaeographer)) && String(a.palaeographer).length <= 80) argv.push('--palaeographer', String(a.palaeographer))
      if (a.model && NAME_RE.test(String(a.model)) && String(a.model).length <= 80) argv.push('--model', String(a.model))
      if (a.dry_run) argv.push('--dry-run')
      if (a.unpin) argv.push('--unpin')
      if (a.no_pin) argv.push('--no-pin')
    }
    return argv
  }

  async function startJobAction(action, a) {
    if (ACTIONS.indexOf(action) < 0) throw new Error('action not allowed: ' + action)
    const argv = buildArgv(action, a || {})
    const bin = await pha()
    const id = 'pha-' + (jobSeq++)
    const rec = { id, action, argv, state: 'running', code: null, requestedKill: false, outC: 0, errC: 0, truncated: false, error: null, handle: null }
    const handle = ctx.subprocess.spawn({
      argv: [bin, ...argv],
      cwd,
      env: spawnEnv,
      graceMs: 2000,
      stdio: {
        stdin: 'ignore',
        stdout: { maxBytes: JOB_MAX, spill: { maxBytes: JOB_MAX * 2 } },
        stderr: { maxBytes: JOB_MAX, spill: { maxBytes: JOB_MAX * 2 } },
      },
    })
    rec.handle = handle
    jobs.set(id, rec)
    handle.done.then(
      (o) => {
        rec.code = o.exitCode
        if (rec.requestedKill) rec.state = 'killed'
        else rec.state = o.exitCode === 0 ? 'done' : 'error'
      },
      (e) => { rec.state = 'error'; rec.error = String((e && e.message) || e) },
    )
    return { id, argv }
  }

  function pull(reader, from) {
    if (!reader) return { text: '', at: from || 0, lossy: false }
    const r = reader.readFrom(from || 0)
    return { text: r.text || '', at: r.nextOffset, lossy: !!r.lossy }
  }

  function jobStatus(id) {
    const rec = jobs.get(String(id))
    if (!rec) return { ok: false, error: 'no such job: ' + id }
    const out = pull(rec.handle && rec.handle.collected.stdout, rec.outC)
    const err = pull(rec.handle && rec.handle.collected.stderr, rec.errC)
    rec.outC = out.at
    rec.errC = err.at
    if (out.lossy || err.lossy) rec.truncated = true
    const done = rec.state === 'done' || rec.state === 'error' || rec.state === 'killed'
    return { ok: true, id: rec.id, state: rec.state, exitCode: rec.code, done, deltaOut: out.text, deltaErr: err.text, truncated: rec.truncated, error: rec.error }
  }

  function textRender(_args, value) {
    let text
    if (typeof value === 'string') text = value
    else {
      try { text = JSON.stringify(value, null, 2) } catch (e) { text = String(value) }
    }
    if (text.length > 200000) text = text.slice(0, 200000) + '\n…(output truncated)'
    return [{ type: 'text', text }]
  }

  // `properties` is the per-property map (type/description/enum) and `required`
  // names the mandatory ones; the published definition carries the object-rooted
  // JSON Schema the tool registry validates against.
  function mkTool(tname, description, props, required, run) {
    const properties = {}
    const requiredNames = []
    for (const key of Object.keys(props || {})) {
      properties[key] = props[key]
      if ((required || []).indexOf(key) >= 0) requiredNames.push(key)
    }
    const def = {
      name: tname,
      description,
      parameters: Object.assign(
        { type: 'object', properties },
        requiredNames.length ? { required: requiredNames } : {},
      ),
      output: {
        schema: { type: 'object', additionalProperties: true },
        render: textRender,
      },
      execute: run,
    }
    ctx.effect(() => ctx.tools.register(def))
  }

  // Open a page's library file in the OS-default app via `pha open <doc> <page>`.
  // pha resolves doc/page to the .md under the archive and validates it, so the
  // caller never hands us an arbitrary path. A definition file (model /
  // palaeographer / editor) is opened with the explicit-path form, which pha also
  // validates (must be an existing .md inside the archive).
  async function runOpen(a) {
    const argv = ['open']
    if (a.path) {
      argv.push(String(a.path))
    } else {
      if (!a.doc || !a.page) throw new Error('doc and page required (or path)')
      argv.push(String(a.doc), String(a.page))
      if (a.edited) argv.push('--edited')
    }
    const r = await phaRun(argv)
    if (r.code !== 0) throw new Error('pha open failed: ' + String(r.err || r.out).slice(0, 400))
    const out = String(r.out || '').trim()
    const m = out.match(/^opened:\s*(.+)$/m)
    return { ok: true, output: out, path: m ? m[1].trim() : null }
  }

  // Open a document's SOURCE — the PDF, a single image, or the directory of page
  // images that was scanned — in the OS-default app via `pha open --source`. Two
  // forms:
  //   doc=<id|filename>          resolved by pha against the archive's own DB;
  //   under=dropbox|inbox&rel=<path>  an item with no DB row yet ("new in dropbox",
  //                              parked in the inbox), whose relative path comes from
  //                              `pha status --json`.
  // The relative form is resolved here from the discovered archive dir, and pha
  // repeats the containment check, so neither form can open anything outside the
  // archive tree the view lists.
  function unsupportedSourceMessage() {
    return "this pha cannot open a document's source: `pha open --source` needs pha " +
      '0.47.0 or newer, and the installed `pha` is older. Run `pha update`, then restart ' +
      'the harness — or `pha view install` to link the view that matches this CLI.'
  }

  // Does the installed pha know `open --source`? Probed once from its own help,
  // which is cheap and does not touch the archive.
  async function openSourceSupported() {
    if (sourceSupported !== null) return sourceSupported
    try {
      const r = await phaRun(['open', '--help'])
      sourceSupported = r.code === 0 &&
        /--source\b/.test(String(r.out || '') + String(r.err || ''))
    } catch (e) {
      sourceSupported = false
    }
    return sourceSupported
  }

  async function runOpenSource(params) {
    if (!(await openSourceSupported())) throw new Error(unsupportedSourceMessage())
    const argv = ['open', '--source']
    if (params.doc) {
      argv.push(String(params.doc))
    } else {
      const under = String(params.under || '')
      if (under !== 'dropbox' && under !== 'inbox') {
        throw new Error('doc, or under=dropbox|inbox with rel, required')
      }
      await discover()
      const base = normPath(archiveDir + '/' + under)
      const rel = String(params.rel == null ? '' : params.rel)
      let target = base
      if (rel !== '') {
        target = normPath(base + '/' + rel)
        if (target !== base && !target.startsWith(base + '/')) {
          throw new Error('rel escapes ' + under + '/')
        }
      }
      argv.push(target)
    }
    const r = await phaRun(argv)
    if (r.code !== 0) {
      const said = String(r.err || r.out)
      // A CLI older than the probe believes (or a renamed flag): name the cure,
      // never hand back the argparse usage wall.
      if (/unrecognized arguments:.*--source/.test(said)) throw new Error(unsupportedSourceMessage())
      throw new Error('pha open --source failed: ' + said.slice(0, 400))
    }
    const out = String(r.out || '').trim()
    const m = out.match(/^opened:\s*(.+)$/m)
    return { ok: true, output: out, path: m ? m[1].trim() : null }
  }

  // Definition folders at the archive root, browsable + editable in the view.
  // listed palaeographers -> editors -> models (the reading rules, then the models
  // they pair with); the order is what the view's left pane shows
  const DEF_KINDS = ['palaeographers', 'editors', 'encoders', 'models']
  const LIST_DEFS = [
    'import os,sys,json',
    "sys.stdout.reconfigure(encoding='utf-8', errors='replace')",
    'root=sys.argv[1]; kinds=json.loads(sys.argv[2])',
    'out=[]',
    'for k in kinds:',
    '    d=os.path.join(root,k)',
    '    if not os.path.isdir(d): continue',
    '    for f in sorted(os.listdir(d)):',
    "        if f.endswith('.md'):",
    "            out.append({'kind':k,'name':f[:-3],'file':f,'path':os.path.join(d,f)})",
    'print(json.dumps(out, ensure_ascii=False))',
  ].join('\n')
  function defPathAllowed(p) {
    // Normalize BOTH sides: the listings come from Python's os.path.join (native
    // separators on Windows) while archiveDir is normalized above, and `..` must
    // be collapsed before the containment tests or a traversal would pass one.
    const target = normPath(p)
    const root = normPath(archiveDir)
    // Bibliographic sidecars are the exception to the .md rule: the forms a human edits
    // are the Dublin Core JSON and BibTeX; MODS is interchange only
    // (`pha bib --to-json|--to-bibtex --write` converts it).
    if ((/\.dc\.json$/i.test(target) || /\.bib$/i.test(target)) && target.startsWith(root + '/dropbox/')) return true
    if (!target.endsWith('.md')) return false
    if (DEF_KINDS.some((k) => target.startsWith(root + '/' + k + '/'))) return true
    // collection-local encoders travel with the documents:
    // dropbox/<...>/encoders/<name>.md
    return target.startsWith(root + '/dropbox/') && /\/encoders\/[^/]+\.md$/.test(target)
  }

  // Every collection-local encoder (dropbox/.../encoders/*.md), grouped by the
  // collection that owns it, so the view can surface them next to their documents.
  const LIST_COLLECTION_ENCODERS = [
    'import os,sys,json',
    "sys.stdout.reconfigure(encoding='utf-8', errors='replace')",
    'root=sys.argv[1]',
    'out=[]',
    'for dirpath, dirnames, filenames in os.walk(root):',
    "    if os.path.basename(dirpath) != 'encoders': continue",
    '    dirnames[:] = []',
    '    rel = os.path.relpath(dirpath, root)',
    "    collection = os.path.dirname(rel) or '.'",
    '    for f in sorted(filenames):',
    "        if not f.endswith('.md') or f.startswith('_'): continue",
    "        if f.endswith('.prompt.md') or f.endswith('.langextract.md'): continue",
    "        out.append({'kind':'encoders','name':f[:-3],'file':f,",
    "                    'collection':collection.replace(os.sep,'/'),",
    "                    'path':os.path.join(dirpath,f)})",
    'print(json.dumps(out, ensure_ascii=False))',
  ].join('\n')

  // Report library page files a human edited but that are not yet imported into
  // the DB for one document (`pha pending --doc N`) — the DB is out of sync with
  // the library files on disk. Cached briefly: the check stats every page file of
  // the document, so the view must not re-run it on every render.
  const pendingCache = new Map()
  async function runPending(doc) {
    const key = String(doc)
    const hit = pendingCache.get(key)
    const now = Date.now()
    if (hit && (now - hit.at) < 30000) return hit.data
    const r = await phaRun(['pending', '--doc', key, '--json'])
    if (r.code !== 0) throw new Error('pha pending failed: ' + String(r.err || r.out).slice(0, 400))
    const data = parseJson(r.out)
    const pages = (data.pending || []).map((x) => ({
      document_id: x.document_id, page_no: x.page_no, variant: x.variant, editor: x.editor || null,
    }))
    const out = {
      ok: true,
      count: typeof data.count === 'number' ? data.count : pages.length,
      needs: data.needs || {
        review: pages.length > 0,
        edit: pages.some((x) => String(x.variant || '').startsWith('transcription-')),
        reindex: pages.length > 0,
      },
      pending: pages,
    }
    pendingCache.set(key, { at: now, data: out })
    return out
  }

  // Resolve how a document/collection is processed and return its pha.yaml.
  // `--write` generates the pha.yaml from the resolved configuration when the
  // collection has none on its chain (idempotent: an existing pha.yaml is shown,
  // never rewritten), so the view can surface a collection still configured only
  // by the legacy palaeographer/editor selection files.
  // The inbox is the one place this plugin MUTATES: `pha inbox --move` relocates
  // parked documents into the dropbox (preserving the layout). It never touches the
  // dropbox itself, and the CLI re-validates every path, so the route can only ever
  // move something that already sits inside the archive's inbox.
  async function runInbox(a, mode) {
    const argv = ['inbox']
    if (a && a.path) argv.push(String(a.path))
    if (mode === 'plan') argv.push('--dry-run')
    if (mode === 'move') argv.push('--move')
    argv.push('--json')
    const r = await phaRun(argv)
    if (r.code !== 0) throw new Error(cliFailure(r, 'pha inbox failed'))
    return parseJson(r.out)
  }

  // `write` (an explicit `?write=1`, which the view's Config pane sends) generates
  // the pha.yaml from the resolved configuration when the collection has none on
  // its chain (idempotent: an existing pha.yaml is shown, never rewritten), so the
  // view can surface a collection still configured only by the legacy
  // palaeographer/editor selection files. It is never implied: a plain read of
  // this route must not create files in the archive.
  async function runConfig(doc, write) {
    const argv = ['config', '--doc', String(doc), '--json']
    if (write) argv.push('--write')
    const r = await phaRun(argv)
    if (r.code !== 0) throw new Error('pha config failed: ' + String(r.err || r.out).slice(0, 400))
    const d = parseJson(r.out)
    return {
      ok: true,
      target: d.target || null,
      path: d.path || null,
      document_dir: d.document_dir || null,
      // true when the pha.yaml shown is inherited from an upper folder (this
      // directory has none of its own — and none is created for it)
      inherited: !!d.inherited,
      generated: !!d.generated,
      legacy_files: d.legacy_files || [],
      resolved: d.resolved || null,
      problems: (d.resolved && d.resolved.problems) || [],
      content: d.content || null,
    }
  }

  // `pha records --json` is the browse counterpart of a record search: no query,
  // no model call. The view lists one page of encoder output at a time and the
  // agent tool pages the same listing, so both build the argv through one helper —
  // a browser request and an agent call can never drift apart. The CLI's own cap
  // is 1000; the view asks for much less, so clamp here to keep one response
  // (subprocess stdout is capped) and the rendered table bounded.
  const RECORDS_LIMIT = 100
  const RECORDS_LIMIT_DEFAULT = 25
  function recordsNum(v, fallback) {
    // An absent OR empty option is "not given", not zero: `?limit=` must mean the
    // default page, and `?offset=` must start at the beginning.
    if (v === undefined || v === null || String(v).trim() === '') return fallback
    const n = Math.trunc(Number(v))
    return Number.isFinite(n) ? n : fallback
  }
  function recordsLimit(v) {
    return Math.min(RECORDS_LIMIT, Math.max(1, recordsNum(v, RECORDS_LIMIT_DEFAULT)))
  }
  // A query-string flag (`?ignore_case`) is present-and-not-false; 0/false/no turn
  // it off, so a form that always submits the field still works.
  function flagOn(v) {
    if (v === undefined || v === null) return false
    if (typeof v === 'boolean') return v
    return !/^(0|false|no)$/i.test(String(v))
  }
  function recordsArgv(a, fields) {
    const argv = ['records', '--json',
      '--limit', String(recordsLimit(a.limit)),
      '--offset', String(Math.max(0, recordsNum(a.offset, 0)))]
    // `--doc` is an integer option: only a positive whole number is a document id
    // (the CLI would exit 2 on anything else, turning a bad link into a 500).
    const doc = Number(a.doc)
    if (Number.isInteger(doc) && doc > 0) argv.push('--doc', String(doc))
    if (a.encoder) argv.push('--encoder', String(a.encoder))
    if (a.kind) argv.push('--kind', String(a.kind))
    // Only records that START on this page (the page reader's record view).
    const page = Number(a.page)
    if (Number.isInteger(page) && page > 0) argv.push('--page', String(page))
    if (a.collection) argv.push('--collection', String(a.collection))
    for (const f of fields || []) if (f) argv.push('--field', String(f))
    if (flagOn(a.ignore_case)) argv.push('--ignore-case')
    return argv
  }
  async function runRecords(a, fields) {
    const r = await phaRun(recordsArgv(a, fields))
    if (r.code !== 0) throw new Error(cliFailure(r, 'pha records failed'))
    // `readFrom` returns a HEAD-LESS tail when stdout exceeds its cap; JSON parsed
    // from that is either an exception or a corrupt listing. Say what to do instead.
    if (r.lossy) {
      throw new Error('pha records output exceeds the response buffer — request a smaller page (lower --limit)')
    }
    return parseJson(r.out)
  }

  const SEARCH_SOURCES = ['pages', 'records', 'notes', 'all']

  // One row shape for a search hit, shared by the /pha/search route and the
  // pha_search tool. `pha search --json` gives page, record and note hits
  // DIFFERENT fields — a record hit has no `variant`, a page hit has no
  // `record_id` — so a row must be built from the fields the hit actually
  // carries. The tool value also must contain no `undefined` property: the
  // harness snapshots it under its lossless-JSON rules and fails the WHOLE call
  // with "value is not lossless JSON", because JSON.stringify would silently
  // drop the key. (The web route only survives `undefined` because the response
  // is stringified, which is exactly the drift this helper prevents.)
  function searchHitRow(hit) {
    let row
    if (hit.kind === 'note') {
      row = { kind: 'note', note: hit.note, title: hit.title, path: hit.path,
              text: String(hit.text || '').slice(0, 900) }
    } else {
      row = { kind: hit.kind || null, document_id: hit.document_id,
              filename: hit.filename, collection: hit.collection,
              page_no: hit.page_no, variant: hit.variant,
              text: String(hit.text || '').slice(0, 900) }
      // A record hit keeps its identity instead of becoming a page-shaped row:
      // `page_no` is the record's START page, and the record itself is a row of
      // its own (record_id/encoder/record_kind select it in /pha/records).
      if (hit.kind === 'record') {
        row.record_id = hit.record_id
        row.encoder = hit.encoder
        row.record_kind = hit.record_kind
      }
    }
    for (const key of Object.keys(row)) {
      if (row[key] === undefined) delete row[key]
    }
    return row
  }

  const tools = [
    ['pha_status', 'Run `pha status` on the configured archive and return its text report (documents, pages, chunks, new and on-hold files).', {}, [], async () => {
      const r = await phaRun(['status'])
      return { ok: true, archive: archiveDir || null, text: String(r.out || r.err || '').slice(0, 20000) }
    }],
    ['pha_documents', 'List all documents in the archive as structured JSON (id, filename, dir_path, kind, page_count, status, palaeographer, editor, models, error).', {}, [], async () => ({ ok: true, archive: archiveDir, documents: await runDb('documents') })],
    ['pha_document', 'Get one document (by id, filename or dropbox path) with its pages and per-page editor entries as structured JSON.', { doc: { type: 'string', description: 'document id, filename substring or dropbox-relative path' } }, ['doc'], async (a) => {
      const r = await runDb('document', [String(a.doc)])
      if (r === null) return { ok: true, doc: null }
      return { ok: true, doc: r.doc, pages: r.pages, edits: r.edits }
    }],
    ['pha_page', 'Read one page of a document as structured JSON (raw transcription by default; pass edited=true for the edited variant).', { doc: { type: 'string', description: 'document id or filename substring' }, page: { type: 'integer', description: 'page number (1-based)' }, edited: { type: 'boolean', description: 'read the edited variant instead of raw' } }, ['doc', 'page'], async (a) => {
      const argv = ['page', String(a.doc), String(a.page), '--json']
      if (a.edited) argv.push('--edited')
      const r = await phaRun(argv)
      if (r.code !== 0) throw new Error(cliFailure(r, 'pha page failed'))
      return { ok: true, page: parseJson(r.out) }
    }],
    ['pha_bib', "Read one document's bibliographic reference: its sidecar (.dc.json / .bib / .mods.xml) parsed into one record — the formatted reference, the fields, the sidecar path and format, and whether it is verified. Presence-only: a document without a sidecar reports none; a reference is never inherited.", { doc: { type: 'string', description: 'document id, filename substring or dropbox-relative path' } }, ['doc'], async (a) => {
      const r = await phaRun(['bib', String(a.doc), '--json'])
      if (r.code !== 0) throw new Error(cliFailure(r, 'pha bib failed'))
      const d = parseJson(r.out)
      return Object.assign({}, d, { ok: true, found: !!d.reference })
    }],
    ['pha_records', 'List the structured records the encoders produced (`pha records --json`) — the browse counterpart of a record search: no query and no model call. Filter by document, encoder, kind, collection or an exact record field (NAME=VALUE), and page through the encoder output with limit/offset. Returns total, limit, offset and records (id, document_id, filename, collection, path, page_no, encoder, kind, created_at, data).', {
      doc: { type: 'integer', description: 'only records of document #N' },
      encoder: { type: 'string', description: 'only records produced by this encoder id' },
      kind: { type: 'string', description: 'only records of this kind (e.g. letter, person)' },
      collection: { type: 'string', description: 'restrict to a collection/dir, e.g. COLX or collections/COLX' },
      field: { type: 'string', description: 'require an exact record field value, one NAME=VALUE (e.g. place=Malaca)' },
      ignore_case: { type: 'boolean', description: 'match the field value case-insensitively (ASCII/SQLite NOCASE)' },
      limit: { type: 'integer', description: 'max records to return (default 25, clamped to 1..100)' },
      offset: { type: 'integer', description: 'skip the first N matching records (pagination)' },
      page: { type: 'integer', description: 'only records that START on this page' },
    }, [], async (a) => {
      // Only one NAME=VALUE field: the schema is scalar, so a multi-field caller
      // issues several calls (or the route, which repeats --field).
      return Object.assign({ ok: true }, await runRecords(a, a.field ? [String(a.field)] : []))
    }],
    ['pha_search', 'Search the archive: transcribed pages, encoder records and the researcher\'s notes. Use mode "keyword" when you need the exact words or a name (only pages containing them), "hybrid" (the default) for a topic the archive may discuss in other words, "semantic" to ignore the words entirely. `source` chooses pages / records / notes / all; `collection` restricts to one collection (e.g. collections/reference-works) — sweep the reference works when the question is *why* something happened; `limit` goes to 50. A hit carries `kind` ("page", "record" or "note") with document id, page number and text; a note hit is an earlier conclusion to check against the pages, not evidence. Equal scores are a tie: read them, do not report the first as the best.', {
      query: { type: 'string', description: 'search terms' },
      mode: { type: 'string', enum: ['hybrid', 'keyword', 'semantic'], description: 'hybrid (default): keyword + semantic; keyword: only pages containing the words; semantic: meaning only' },
      source: { type: 'string', enum: ['all', 'pages', 'records', 'notes'], description: 'what to search (default all)' },
      collection: { type: 'string', description: 'restrict to a collection, e.g. collections/reference-works or COLX' },
      limit: { type: 'integer', description: 'max hits (default 10, max 50)' },
    }, ['query'], async (a) => {
      const q = String(a.query || '').trim()
      if (!q) throw new Error('query required')
      const mode = ['hybrid', 'keyword', 'semantic'].includes(String(a.mode)) ? String(a.mode) : 'hybrid'
      const source = ['all', 'pages', 'records', 'notes'].includes(String(a.source)) ? String(a.source) : 'all'
      const limit = Math.min(50, Math.max(1, Number(a.limit) || 10))
      const argv = ['search', q, '--mode', mode, '--source', source, '--json', '--limit', String(limit)]
      if (a.collection) argv.push('--collection', String(a.collection))
      const r = await phaRun(argv)
      if (r.code !== 0) throw new Error('pha search failed: ' + String(r.err || r.out).slice(0, 400))
      const data = parseJson(r.out)
      const results = (data.results || []).map((hit) => {
        const row = searchHitRow(hit)
        row.mode = data.mode || mode
        return row
      })
      return { ok: true, query: q, mode: data.mode || mode, source, results, note: data.note || null }
    }],
    ['pha_open', 'Open one page of a document in the OS-default application (e.g. a markdown editor) so a human can review/edit the library file on the archive machine. The OS decides which app handles the .md; pha never edits the text (a human edits, then pha review imports).', { doc: { type: 'string', description: 'document id or filename substring' }, page: { type: 'integer', description: 'page number (1-based)' }, edited: { type: 'boolean', description: 'open the edited variant instead of raw' } }, ['doc', 'page'], async (a) => runOpen(a)],
    ['pha_pending', 'List the library page files a human edited but that are not yet imported into the DB for one document (numeric document id) — i.e. the DB is out of sync with the library files on disk. Returns the pages plus which pha passes (review / edit / reindex) are needed to bring it back in sync.', { doc: { type: 'string', description: 'document id (number)' } }, ['doc'], async (a) => runPending(a.doc)],
    ['pha_archive', 'Show the configured archive directory and engine health (pha doctor). Broken optional engines are reported as data, not an error.', {}, [], async () => {
      const r = await phaRun(['doctor', '--json'])
      let data
      try { data = parseJson(r.out || r.err || '') } catch (e) {
        return { ok: true, archive: archiveDir, healthy: false, broken: [], engines: [] }
      }
      const engines = (data.engines || []).map((e) => ({ engine: e.engine, ok: !!e.ok, path: e.path || null, version: e.version || null }))
      return { ok: true, archive: data.archive || archiveDir, healthy: !!data.ok, broken: data.broken || [], engines }
    }],
    ['pha_job_start', 'Start a pha job in the background and return its job id: action scan|edit|encode|reindex|review|inbox with optional path/doc/page/reprocess, and (scan only) palaeographer/model/dry_run/unpin/no_pin. With action=scan plus path (one document) and page N, pha re-reads just that page with the chosen model, records its provenance and pins it so later bulk scans keep it — use dry_run first to see the plan. Poll with pha_job_status.', { action: { type: 'string', enum: ['scan', 'edit', 'encode', 'reindex', 'review', 'inbox'], description: 'pha command to run' }, path: { type: 'string', description: 'dropbox-relative path to restrict to' }, doc: { type: 'string', description: 'document id (review only)' }, page: { type: 'integer', description: 'page number: with scan, re-read this one page; with edit/reindex/review, scope the pass to it; with encode (and doc), extract and pin the record(s) on that page' }, reprocess: { type: 'boolean', description: 'add --reprocess' }, palaeographer: { type: 'string', description: 'scan only: palaeographer rules id for this run (authoritative)' }, model: { type: 'string', description: 'scan only: model interface id for the palaeographer stage this run' }, dry_run: { type: 'boolean', description: 'scan + page: print what would be re-read, no model call' }, unpin: { type: 'boolean', description: 'scan + path/page: clear the page pin without re-reading (text kept)' }, no_pin: { type: 'boolean', description: 'scan + page: record provenance but do not pin' } }, ['action'], async (a) => {
      const job = await startJobAction(String(a.action || ''), a)
      return { ok: true, job_id: job.id, command: 'pha ' + job.argv.join(' ') }
    }],
    ['pha_job_status', 'Poll a background pha job started with pha_job_start. Returns its state and output accumulated since the previous poll.', { id: { type: 'string', description: 'job id from pha_job_start' } }, ['id'], async (a) => jobStatus(a.id)],
    ['pha_job_kill', 'Terminate a background pha job.', { id: { type: 'string' } }, ['id'], async (a) => {
      const rec = jobs.get(String(a.id))
      if (!rec) return { ok: false, error: 'no such job' }
      rec.requestedKill = true
      if (rec.handle) rec.handle.terminate()
      return { ok: true }
    }],
  ]

  for (const [tname, description, props, required, run] of tools) {
    try {
      mkTool(tname, description, props, required, run)
    } catch (e) {
      console.error('[dsh-pha] tool registration failed for ' + tname + ': ' + String((e && e.message) || e))
    }
  }

  // ---- durable browser data layer (same-origin /pha/* JSON routes) --------
  // Read-only: browsing, page text + render image, search. Mutations go through
  // the pha_* tools / the agent, so do the pha lock + staleness semantics.
  // Four exceptions, all still funnelled through the `pha` CLI: `/pha/open` launches
  // the OS-default app on a page file, `/pha/source` launches it on a document's
  // original file (PDF) or image folder, `/pha/config` may write a collection's
  // pha.yaml, and `/pha/inbox/move` moves a parked item into the dropbox. `pha`
  // re-validates each one; the plugin never writes to the archive itself.
  function json(handler) {
    return (req, res) => {
      (async () => {
        try {
          const params = Object.fromEntries(new URL(req.url, 'http://localhost').searchParams)
          const data = await handler(params, req)
          res.writeHead(200, { 'content-type': 'application/json' })
          res.end(JSON.stringify(data))
        } catch (e) {
          res.writeHead(500, { 'content-type': 'application/json' })
          res.end(JSON.stringify({ ok: false, error: String((e && e.message) || e) }))
        }
      })()
    }
  }

  // Where a page's rendered image lives on disk, or null. Pure Node (no Python
  // round-trip): the candidate names come from pha's render writer — `p<NNN>.jpg`
  // for a PDF page, `<source_name>.jpg` for a page of a directory-of-images
  // document — and `renders/<sha256>/` is the content-keyed cache directory.
  async function renderFile(params) {
    if (!params.doc || !params.page) throw new Error('doc and page required')
    await discover()
    const meta = await runDb('pagemeta', [String(params.doc), String(params.page)])
    if (!meta || !meta.sha256) return null
    const dir = archiveDir + '/renders/' + meta.sha256
    const cands = []
    if (meta.source_name) {
      // A row is trusted, not the filesystem: never let a source name with a path
      // separator (or `..`) walk out of the render directory.
      const base = String(meta.source_name)
      if (!/[/\\]/.test(base) && base !== '..' && base !== '.') {
        cands.push(base + '.jpg', base + '.jpeg')
      }
    }
    cands.push('p' + String(params.page).padStart(3, '0') + '.jpg')
    for (const f of cands) {
      const p = dir + '/' + f
      if (existsSync(p)) return p
    }
    return null
  }

  // `/pha/pageImage` — the ORIGINAL JSON data-URL transport. It stays for a client
  // bundle cached before `/pha/render` existed, but a page image can be several
  // megabytes and its base64 crosses the subprocess stdout cap: `readFrom` then
  // returns a head-less tail, so the data URL is corrupt. Report that honestly
  // instead of handing the browser a broken `src`.
  async function pageImage(params) {
    const file = await renderFile(params)
    if (!file) return { ok: false, exists: false, error: 'render not found for this page' }
    const code = [
      'import base64,sys',
      'sys.stdout.buffer.write(b"data:image/jpeg;base64," + base64.b64encode(open(sys.argv[1],"rb").read()))',
    ].join('\n')
    const r = await pyRun(code, [file])
    if (r.lossy) {
      return { ok: false, exists: true,
        error: 'image too large for the JSON transport — this client should use /pha/render' }
    }
    if (r.code !== 0 || !r.out) return { ok: false, exists: true, error: 'render could not be read' }
    return { ok: true, dataUrl: String(r.out).trim(), path: file }
  }

  // `/pha/render` — the page image as a BINARY response, streamed from disk. No
  // base64, no stdout cap, no JSON: a 8 MB map page arrives complete, and the
  // browser can cache it.
  function renderImage(req, res) {
    (async () => {
      try {
        const params = Object.fromEntries(new URL(req.url, 'http://localhost').searchParams)
        const file = await renderFile(params)
        if (!file) {
          res.writeHead(404, { 'content-type': 'text/plain; charset=utf-8' })
          res.end('no render for this page')
          return
        }
        const st = statSync(file)
        res.writeHead(200, {
          'content-type': /\.jpe?g$/i.test(file) ? 'image/jpeg' : 'application/octet-stream',
          'content-length': String(st.size),
          // The render is a content-addressed cache entry, so it is safe to keep.
          'cache-control': 'private, max-age=3600',
        })
        createReadStream(file).pipe(res)
      } catch (e) {
        res.writeHead(500, { 'content-type': 'text/plain; charset=utf-8' })
        res.end(String((e && e.message) || e))
      }
    })()
  }

  const routes = [
    ['/pha/documents', json(async () => ({ ok: true, archive: archiveDir, documents: await runDb('documents') }))],
    ['/pha/document', json(async (p) => {
      if (!p.doc) throw new Error('doc required')
      const r = await runDb('document', [String(p.doc)])
      if (r === null) return { ok: true, doc: null, pages: [], edits: [] }
      return { ok: true, doc: r.doc, pages: r.pages, edits: r.edits }
    })],
    ['/pha/page', json(async (p) => {
      if (!p.doc || !p.page) throw new Error('doc and page required')
      const argv = ['page', String(p.doc), String(p.page), '--json']
      if (p.edited === '1' || p.edited === 'true') argv.push('--edited')
      const r = await phaRun(argv)
      if (r.code !== 0) throw new Error(cliFailure(r, 'pha page failed'))
      return { ok: true, page: parseJson(r.out) }
    })],
    ['/pha/records', json(async (p, req) => {
      // `field` is repeatable (`?field=a=1&field=b=2`), which the object form of
      // the params loses — read the raw query string for it.
      const fields = new URL(req.url, 'http://x').searchParams.getAll('field')
      const records = await runRecords({
        doc: p.doc, encoder: p.encoder, kind: p.kind, collection: p.collection,
        ignore_case: p.ignore_case, limit: p.limit, offset: p.offset, page: p.page,
      }, fields)
      // Exactly the CLI's payload: the view and an agent must see the same record
      // shape, so nothing is re-mapped or filtered here.
      return Object.assign({ ok: true }, records)
    })],
    // Per-document encoder-record counts, served from one cheap SQL group-by: the
    // view badges documents without asking for (or receiving) the record bodies.
    ['/pha/recordcounts', json(async () => ({ ok: true, counts: await runDb('recordcounts') }))],
    ['/pha/open', json(async (p) => {
      if (p.path) return await runOpen({ path: p.path })
      if (!p.doc || !p.page) throw new Error('doc and page required (or path)')
      return await runOpen({ doc: p.doc, page: p.page, edited: (p.edited === '1' || p.edited === 'true') })
    })],
    ['/pha/source', json(async (p) => await runOpenSource(p))],
    ['/pha/defs', json(async () => {
      await discover()
      const r = await pyRun(LIST_DEFS, [archiveDir, JSON.stringify(DEF_KINDS)])
      if (r.code !== 0) return { ok: true, defs: [] }
      let defs
      try { defs = JSON.parse(String(r.out).trim()) } catch (e) { defs = [] }
      return { ok: true, archive: archiveDir, defs }
    })],
    ['/pha/collectionEncoders', json(async () => {
      await discover()
      const r = await pyRun(LIST_COLLECTION_ENCODERS, [archiveDir + '/dropbox'])
      if (r.code !== 0) return { ok: true, encoders: [] }
      let encoders
      try { encoders = JSON.parse(String(r.out).trim()) } catch (e) { encoders = [] }
      return { ok: true, encoders }
    })],
    ['/pha/def', json(async (p) => {
      if (!p.path) throw new Error('path required')
      await discover()
      // normalize before the gate AND before reading, so a native-separator path
      // from the Python listing (Windows) is not rejected as "not in this archive"
      const path = normPath(String(p.path))
      if (!defPathAllowed(path)) throw new Error('not a model/palaeographer/editor .md in this archive')
      const r = await pyRun(READ_NOTE, [path])
      if (r.code !== 0) throw new Error('definition file not found')
      const name = path.split('/').pop().replace(/\.(md|bib|json)$/i, '')
      const kind = DEF_KINDS.find((k) => path.startsWith(normPath(archiveDir) + '/' + k + '/')) || null
      return { ok: true, path, name, kind, content: String(r.out) }
    })],
    ['/pha/pending', json(async (p) => {
      if (!p.doc) throw new Error('doc required')
      return await runPending(p.doc)
    })],
    ['/pha/config', json(async (p) => {
      if (!p.doc) throw new Error('doc required')
      // generating a pha.yaml requires an explicit opt-in: this route used to pass
      // --write unconditionally, so a plain GET created files in the archive.
      return await runConfig(p.doc, p.write === '1' || p.write === 'true')
    })],
    ['/pha/bib', json(async (p) => {
      if (!p.doc) throw new Error('doc required')
      const r = await phaRun(['bib', String(p.doc), '--json'])
      if (r.code !== 0) throw new Error(cliFailure(r, 'pha bib failed'))
      const d = parseJson(r.out)
      // `ok: true` here means the READ worked; `reference` is the answer, null when the
      // document has no sidecar (presence-only — a reference is never inherited).
      return Object.assign({}, d, { ok: true, found: !!d.reference })
    })],
    ['/pha/inbox/plan', json(async (p) => await runInbox(p, 'plan'))],
    ['/pha/inbox/move', json(async (p, req) => {
      // A move is a filesystem mutation, so it must be asked for explicitly: POST, or
      // (for a carrier that routes only GET to a plugin handler) `?confirm=1`. A bare
      // GET can never move anything.
      const method = (req && req.method) || 'GET'
      if (method !== 'POST' && p.confirm !== '1') {
        throw new Error('refusing to move: POST or ?confirm=1 is required')
      }
      return await runInbox(p, 'move')
    })],
    ['/pha/search', json(async (p) => {
      const q = String(p.q || '').trim()
      if (!q) throw new Error('query required')
      const limit = Math.min(20, Math.max(1, Number(p.limit) || 5))
      // The view lists/highlights documents, so it defaults to pages only: a note
      // hit has no document_id/page_no and would become a phantom document. An
      // explicit, whitelisted `source` widens the same search to the encoder
      // records (or notes/all); an unknown value keeps the old default.
      const wanted = String(p.source || '').toLowerCase()
      const source = SEARCH_SOURCES.indexOf(wanted) >= 0 ? wanted : 'pages'
      const wantedMode = String(p.mode || '').toLowerCase()
      const mode = ['hybrid', 'keyword', 'semantic'].indexOf(wantedMode) >= 0 ? wantedMode : 'keyword'
      const argv = ['search', q, '--mode', mode, '--source', source,
                    '--json', '--limit', String(limit)]
      if (p.collection) argv.push('--collection', String(p.collection))
      const r = await phaRun(argv)
      if (r.code !== 0) throw new Error('pha search failed: ' + String(r.err || r.out).slice(0, 400))
      const data = parseJson(r.out)
      const results = (data.results || [])
        // A note is the researcher's own conclusion, not a document row: the view
        // renders document hits, so notes stay out of that list (as before).
        .filter((hit) => hit.kind !== 'note')
        // Same row shape as the pha_search tool, so a browser request and an
        // agent call can never drift apart (a record hit stays record-shaped).
        .map(searchHitRow)
      return { ok: true, query: q, source, results }
    })],
    ['/pha/pageImage', json(pageImage)],
    // The page image, binary (the view's <img> uses this). Kept separate from the
    // JSON routes because it must not pass through a capped stdout pipe.
    ['/pha/render', renderImage],
    ['/pha/notes', json(async () => {
      await discover()
      const r = await pyRun(LIST_NOTES, [archiveDir + '/notes'])
      if (r.code !== 0) return { ok: true, notes: [] }
      let notes
      try { notes = JSON.parse(String(r.out).trim()) } catch (e) { notes = [] }
      return { ok: true, notes }
    })],
    ['/pha/note', json(async (p) => {
      if (!p.name) throw new Error('name required')
      const name = String(p.name)
      if (!/^[A-Za-z0-9][A-Za-z0-9._-]*$/.test(name)) throw new Error('invalid note name')
      await discover()
      const path = archiveDir + '/notes/' + name + '.md'
      const r = await pyRun(READ_NOTE, [path])
      if (r.code !== 0) throw new Error('note not found')
      return { ok: true, name, path, content: String(r.out) }
    })],
    ['/pha/status', json(async () => {
      // One call answers both "what is in the dropbox but not in the archive yet" and
      // "what is parked in the inbox": `pha status` already applies the CLI's own rules
      // (a directory-of-images is ONE document, sidecars are not documents, the inbox is
      // excluded from the dropbox walk), so the view must not re-derive any of it.
      const r = await phaRun(['status', '--json'])
      if (r.code === 0) {
        try {
          return Object.assign({ ok: true }, parseJson(r.out))
        } catch (e) { /* an older pha without --json: fall through to the text form */ }
      }
      const t = await phaRun(['status'])
      return { ok: true, text: String(t.out || ''), structured: false }
    })],
    ['/pha/archive', json(async () => ({ ok: true, archive: await discover().then(() => archiveDir) }))],
  ]
  // Register the routes once a webserver exists. `ctx.inject` (not this plugin's
  // inject list) is deliberate: a profile without a webserver must still get the
  // pha_* tools, so the whole plugin must not wait on webServer. The old
  // ctx.get('webServer') + break silently registered nothing when the service
  // was not up yet at apply time.
  ctx.inject(['webServer'], (wsCtx) => {
    const ws = wsCtx.webServer || wsCtx.get('webServer')
    if (!ws) return
    for (const [path, handler] of routes) {
      wsCtx.effect(() => ws.register({ kind: 'exact', path, handler }))
    }
  })

  return { dispose() { jobs.forEach((rec) => { if (rec.handle && rec.state === 'running') { try { rec.handle.terminate() } catch (e) {} } }) } }
}

export { apply, inject, name }
