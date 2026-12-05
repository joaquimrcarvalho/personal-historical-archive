# Bug report — `pha_job_start` silently drops a non-ASCII `path` and runs the job unscoped

**Status:** **OPEN (unfixed, 2026-12-03)** — the workaround is documentation only; §5 has the fix.
**Found:** 2026-12-03, on `jesuit-archive`, while re-reading doc 336
(Guzmán, *Historia de las missiones*, 1601). **Version:** pha 0.54.1 with
`dsh-pha` 0.54.1 (`uv tool` install).

## 1. Incident

A `pha_job_start` call asked for a **scoped** scan of one PDF:

```
action: scan
path: collections/jesuit-early-authors/guzman-historia-missiones-1601/Guzmán - 1601 - Historia de las missiones que han hecho los religi.pdf
reprocess: true
```

The tool accepted it and returned:

```
{"ok": true, "job_id": "pha-1", "command": "pha scan --reprocess"}
```

The spawned process was exactly `pha scan --reprocess` — **no `--path`**. With
`--reprocess` that is a whole-dropbox re-extraction: every document in the
archive, not the one requested. The process was killed within seconds; a
read-only check found **no library file and no DB row changed** (no `library/`
file with `mtime` in the last 15 minutes, no `documents.updated_at` in the last
15 minutes). The archive escaped, but only because the job was caught early.

The same input with a title that has no accent (`collections/COLX/vol04.pdf`)
keeps its `--path` and is safe.

## 2. Evidence

`dsh-pha/lib/index.js`, `buildArgv`:

```js
const PATH_RE = /^[\w./ -]+$/                       // line 274
...
if (a.path && PATH_RE.test(a.path) && a.path.length <= 300)
  argv.push('--path', a.path)                       // line 277
```

`\w` in JavaScript is `[A-Za-z0-9_]` — ASCII only. `Guzmán` contains `á`, so
`PATH_RE.test(path)` is `false`; the `if` has **no else and no error**, and the
job is spawned from the shortened argv.

Measured with Node:

```
regex: /^[\w.\/ -]+$/
Guzmán path passes: false
ASCII path passes: true
```

The tool description (`lib/index.js:752`) promises “path: dropbox-relative path
to restrict to”; the caller has no way to see that the restriction was dropped
except by reading the returned `command` or the spawned process.

## 3. Why this is severe

- **`--reprocess` is destructive in the wrong scope.** An unscoped
  `pha scan --reprocess` re-extracts every document: it can overwrite a human
  correction, split a volume into a second `edited-…` variant, spend hours on
  OCR/model work, and hold the model lock meanwhile.
- **It affects every scoped action**, not just `scan`: `edit`, `reindex`,
  `review` and `inbox` all use the same `buildArgv` guard. A path with an
  accent, or any character outside `/^[\w./ -]+$/`, silently widens the job.
- **Non-ASCII titles are normal in this archive.** `Guzmán`, `História`,
  `Missões`, `Japão` are not edge cases; a whole-dropbox `edit` or `reindex`
  can be started by a single tool call.
- **The failure is silent.** The tool returns `ok: true` and a job id. Nothing
  in the normal result says the path was ignored.

## 4. Root cause

The path guard is an **ASCII whitelist used as a capability check**, and its
failure branch is a no-op. Two independent defects:

1. `PATH_RE` rejects valid Unicode paths.
2. When the guard rejects a path, the code proceeds **unscoped** instead of
   refusing the job.

## 5. Proposed fix

Validate the path as a **relative archive path**, allow Unicode and spaces, and
**fail closed** before spawning:

```js
function safeRelPath(p) {
  if (!p || p.length > 300) return false
  if (p.startsWith('/') || p.startsWith('-')) return false
  if (/[\0\n\r]/.test(p)) return false
  const parts = p.split('/')
  if (parts.some((s) => s === '' || s === '.' || s === '..')) return false
  return true
}

function buildArgv(action, a) {
  const argv = [action]
  if (a.path !== undefined && a.path !== null && String(a.path).length) {
    const path = String(a.path)
    if (!safeRelPath(path)) {
      throw new Error(
        'pha_job_start: unsupported path ' + JSON.stringify(path) +
        ' — refusing to run unscoped'
      )
    }
    argv.push('--path', path)
  }
  ...
}
```

Keep the existing `doc`/`page` digit guards. A path that is rejected must
**throw**; the tool handler already propagates exceptions, so the model gets an
error instead of a whole-dropbox job.

The tool description should also say: “path may contain Unicode; an unsupported
path is an error, never an unscoped run.”

### Tests

Add to `dsh-pha/scripts/smoke.mjs` (or a small unit test around `buildArgv`):

- accented path (`Guzmán …pdf`) → argv contains `--path` and the exact string;
- path with spaces → same;
- `../escape`, `/absolute`, `-flag`, empty segment → throws;
- a plain `collections/COLX/vol04.pdf` → unchanged.

## 6. Workaround applied here (documentation only)

On 2026-12-03 the following were updated so no session repeats the mistake:

- `jesuit-archive/skills/archive-archivist/SKILL.md` — “Tool trap:
  `pha_job_start` can silently drop a path”: never pass a non-ASCII path to the
  tool; run the CLI directly and check `pgrep -fl 'pha scan'` shows `--path`.
- `jesuit-archive/AGENTS.md` — the same warning under “Re-running / re-scanning
  a specific document”.

The workaround was used to run the Guzmán scan: the CLI command with the quoted
`Guzmán …pdf` path was backgrounded, `pgrep` confirmed the `--path`, and the
scan completed all 540 pages.

## 7. References

- The request that exposed it: `jesuit-archive/notes/archivist/requests/REQ-20261203-01-re-read-guzman-doc-336-with-liteparse-embedded-spa.md`.
- The plugin code: `dsh-pha/lib/index.js:274` (`PATH_RE`), `:277` (silent
  drop), `:296` (`buildArgv` caller), `:752` (tool description).
- The archive-side warning: `jesuit-archive/skills/archive-archivist/SKILL.md`
  and `jesuit-archive/AGENTS.md`.
- Related hand-off trap: `skills/pha-handoff/SKILL.md` (partial result) — same
  principle: never let a scoped operation become a bulk one by accident.
