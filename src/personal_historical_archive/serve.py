"""``pha serve`` — a read-only HTTP endpoint with stable page addresses.

The URL for a page is permanent::

    http://127.0.0.1:8765/doc/<slug>/p<NNN>

because it names the *slug* (derived from the dropbox-relative path), not the
document id, the dated library folder or the content-addressed render directory.
The HTML viewer shows the page render together with the stored raw
transcription and, when one is available, the effective edited reading.  The
raw transcription is displayed verbatim; the edited reading is Markdown and is
rendered (headings, lists, tables, links) by ``markdown_lite``.  The bare JPEG
stays at ``/doc/<slug>/p<NNN>.jpg`` for inline embeds.
The server resolves ``slug -> current sha256`` per request (cached on the DB's
mtime), so a re-scan/re-edit is picked up without a restart and without the
consumer rewriting its markdown.

Encoder records are served as JSON (there is no HTML record table)::
``/records.json`` archive-wide, and ``/doc/<slug>/records.json[?page=N]`` for
one document (or the records that START on one page).  Filters mirror
``pha records``: encoder, kind, collection, repeatable field=NAME=VALUE,
ignore_case, limit/offset.  A record row carries stable slug/rel_path identity
and a viewer URL, never an absolute filesystem path.

Read-only by construction: the DB is opened read-only, no route mutates
anything, and mutations stay behind the existing scan/edit lock.
"""

from __future__ import annotations

import html
import ipaddress
import json
import re
import sqlite3
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from . import addresses
from . import db
from .config import Config
from .markdown_lite import render_markdown
from .viewer import CSS as _CSS
from .viewer import SPLITTER_JS
from .viewer import html_page as _html_page

_PAGE_RE = re.compile(r"^(?P<slug>.+)/p(?P<page>\d+)\.(?:jpg|jpeg)$")
_VIEW_RE = re.compile(r"^(?P<slug>.+)/p(?P<page>\d+)$")

# One tiny stylesheet, inlined: the viewer must work offline and with no build
# step or external asset (CSP below allows only inline style/script).


def _overview_url(slug: str) -> str:
    return f"/doc/{slug}/"


def _viewer_url(slug: str, page: int) -> str:
    return f"/doc/{slug}/p{page:03d}"


def _jpg_url(slug: str, page: int) -> str:
    return f"/doc/{slug}/p{page:03d}.jpg"


def _meta_url(slug: str) -> str:
    return f"/doc/{slug}/meta.json"


def _records_url(slug: str, page: int | None = None) -> str:
    url = f"/doc/{slug}/records.json"
    return f"{url}?page={int(page)}" if page is not None else url


def _query_int(query: dict[str, list[str]], name: str, default: int) -> int:
    """One integer query parameter; a non-integer is a 400, not a silent default."""
    values = query.get(name)
    if not values:
        return default
    try:
        return int(values[0])
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be an integer") from None


def _query_flag(query: dict[str, list[str]], *names: str) -> bool:
    """A presence flag, with ``=0``/``=false``/``=no`` meaning false."""
    for name in names:
        if name in query:
            value = (query[name][-1] or "").strip().lower()
            return value not in ("0", "false", "no", "off")
    return False


def _go_url(slug: str) -> str:
    return f"/doc/{slug}/go"


def _home_url() -> str:
    return "/"


def _docs_url() -> str:
    return "/docs"


_SERVE_PATH_RE = re.compile(r"/doc/(?P<slug>[^/]+)(?:/p(?P<page>\d+))?/?$")


def _doc_identity(d: dict) -> tuple[str, ...]:
    """The strings a document can be named by, apart from its id."""
    filename = str(d.get("filename") or "")
    return (str(d.get("slug") or ""), filename, Path(filename).stem,
            str(d.get("rel_path") or ""))


def _exact_documents(index, ref: str) -> list[dict]:
    """Documents `ref` names exactly: id, slug, filename, stem or rel path."""
    r = re.sub(r"^(?:doc(?:ument)?\s*)?#\s*", "", ref.strip(), flags=re.I).strip()
    if not r:
        return []
    docs = index.documents()
    if r.isdigit():
        hits = [d for d in docs if str(d.get("id")) == r]
        if hits:
            return hits
    low = r.lower()
    return [d for d in docs
            if low in (str(x).lower() for x in _doc_identity(d))]


def _find_documents(index, ref: str) -> list[dict]:
    """Exact matches first, then a case-insensitive substring over slug,
    filename, stem and rel path (what a pasted path fragment matches)."""
    exact = _exact_documents(index, ref)
    if exact:
        return exact
    r = re.sub(r"^(?:doc(?:ument)?\s*)?#\s*", "", ref.strip(), flags=re.I).strip()
    if not r:
        return []
    low = r.lower()
    hits = [d for d in index.documents()
            if any(low in str(x).lower() for x in _doc_identity(d))]
    if hits:
        return hits
    # A reference with spaces may be several words of the filename/path
    # ("sommervogel bcj-04"): every word must occur somewhere in the identity.
    tokens = [t.lower() for t in re.split(r"\s+", r) if t]
    if len(tokens) > 1:
        return [d for d in index.documents()
                if all(any(t in str(x).lower() for x in _doc_identity(d))
                       for t in tokens)]
    return []


def _goto_expression(raw: str) -> tuple[str, int | None]:
    """Split one goto expression into (document reference, page or None).

    Understands the forms an agent puts beside a citation — ``141 951``,
    ``#141 p951``, ``doc 141, p. 951``, ``141:951``, ``141-951``,
    ``bcj-04 p951``, ``bcj-04:951``, ``bcj-04-951`` — and a pasted viewer URL
    or path (``/doc/<slug>/p951``). The hyphen and colon forms exist for phones,
    where a space closes the keyboard. The reference is returned unresolved;
    whether the WHOLE input already names a document is checked by the caller
    first, so a slug that ends in digits (``…-2008``) is never split into a
    bogus page number.
    """
    s = raw.strip()
    if s.startswith(("http://", "https://", "/doc/")):
        path = (urlparse(s).path if "://" in s
                else s.split("?", 1)[0].split("#", 1)[0])
        m = _SERVE_PATH_RE.search(path)
        if m:
            page = m.group("page")
            return m.group("slug"), int(page) if page else None
    m = re.match(r"^\s*(?:doc(?:ument)?\s*)?#?\s*(?P<ref>.+?)\s*(?:[,;:]\s*)?"
                 r"(?:pp?\.?|page)\s*(?P<page>\d+)\s*$", s, re.I)
    if m:
        return m.group("ref").strip(), int(m.group("page"))
    m = re.match(r"^\s*(?:doc(?:ument)?\s*)?#?\s*(?P<ref>\d+)\s*[,;:/ ]"
                 r"(?P<page>\d+)\s*$", s, re.I)
    if m:
        return m.group("ref"), int(m.group("page"))
    m = re.match(r"^\s*(?:doc(?:ument)?\s*)?#?\s*(?P<ref>\S.*?)[\s,;:/]+"
                 r"(?P<page>\d+)\s*$", s, re.I)
    if m:
        return m.group("ref").strip(), int(m.group("page"))
    # doc-page: the separator a phone keyboard keeps; the reference may itself
    # contain hyphens, so the page is the digits after the LAST hyphen.
    m = re.match(r"^\s*(?:doc(?:ument)?\s*)?#?\s*(?P<ref>\S.*?)[-–]\s*"
                 r"(?P<page>\d+)\s*$", s, re.I)
    if m:
        return m.group("ref").strip(), int(m.group("page"))
    return re.sub(r"^(?:doc(?:ument)?\s*)?#\s*", "", s, flags=re.I).strip(), None


def _page_fits(doc: dict, page: int) -> bool:
    total = int(doc.get("page_count") or 0)
    return page >= 1 and (not total or page <= total)


def _candidates_html(matches: list[dict], page: int | None, raw: str) -> str:
    """A fragment for a goto query that names several documents."""
    rows = []
    for d in matches[:40]:
        slug = str(d.get("slug") or "")
        total = int(d.get("page_count") or 0)
        fits = page is not None and _page_fits(d, page)
        href = _viewer_url(slug, page) if fits else _overview_url(slug)
        note = ""
        if page is not None:
            note = (f" · p. {page}" if fits
                    else f" · no p. {page} ({total or '?'} pages)")
        rows.append(
            f'<li><a href="{href}">#{d.get("id")} · '
            f'{html.escape(str(d.get("filename") or slug))}</a> '
            f'<span class="muted">· {total or "?"} pages{note} · '
            f'{html.escape(str(d.get("rel_path") or ""))}</span></li>')
    more = ""
    if len(matches) > 40:
        more = (f'<p class="muted">… and {len(matches) - 40} more — '
                'add more of the filename or path.</p>')
    return (f'<p class="notice"><strong>{len(matches)} documents match '
            f'“{html.escape(raw)}”</strong></p>'
            f'<ul class="matches">{"".join(rows)}</ul>{more}')


def _range_links(slug: str, total: int, step: int = 50) -> str:
    """A compact page-range list — works for a 1,383-page volume, unlike a grid."""
    if total <= 0:
        return ""
    out = []
    for start in range(1, total + 1, step):
        end = min(start + step - 1, total)
        label = str(start) if start == end else f"{start}–{end}"
        out.append(f'<a class="btn" href="{_viewer_url(slug, start)}">{label}</a>')
    return " ".join(out)




def _out_of_range(page: int, total: int) -> str:
    return f"page {page} out of range" + (f" (1–{total})" if total else "")


def _provenance(label: str | None, *, pinned: bool = False,
                reviewed: bool = False) -> str:
    """A safe, compact provenance line for one reading."""
    if not label:
        return ""
    badges = ""
    if reviewed:
        badges += '<span class="badge">reviewed</span>'
    if pinned:
        badges += '<span class="badge">pinned</span>'
    return f'<p class="provenance">{html.escape(label)}{badges}</p>'


def _reading_panel(title: str, text: str | None, provenance: str,
                   empty_message: str) -> str:
    """One escaped, plain-text reading panel.

    Transcriptions are displayed verbatim: no Markdown, HTML or front matter is
    interpreted.  ``empty_message`` is shown instead of a blank code block.
    """
    if text and text.strip():
        body = (f'<pre class="transcript" tabindex="0">'
                f'{html.escape(text)}</pre>')
    else:
        body = f'<p class="muted">{html.escape(empty_message)}</p>'
    return (f'<section class="reading"><h2>{html.escape(title)}</h2>'
            f'{provenance}{body}</section>')


def _markdown_panel(title: str, text: str | None, provenance: str,
                    empty_message: str) -> str:
    """A reading panel whose text is Markdown (the edited reading).

    The editor writes Markdown — tables, headings, lists, links — so showing it
    in a ``<pre>`` makes the structure unreadable.  ``markdown_lite`` renders
    the supported subset and escapes every text segment; the raw transcription
    keeps ``_reading_panel`` because it must stay verbatim.
    """
    if text and text.strip():
        body = f'<div class="md">{render_markdown(text)}</div>'
    else:
        body = f'<p class="muted">{html.escape(empty_message)}</p>'
    return (f'<section class="reading"><h2>{html.escape(title)}</h2>'
            f'{provenance}{body}</section>')


def _connect_ro(db_path: Path) -> tuple[sqlite3.Connection, bool]:
    """Open the archive DB read-only, returning ``(conn, degraded)``.

    ``mode=ro`` reads the live WAL, so the newest committed rows are visible.
    ``immutable=1`` is the fallback for a filesystem where ``-shm``/``-wal``
    cannot be opened (e.g. a sandboxed launch) — but it reads ONLY the main DB
    file and IGNORES a live ``-wal``, so an empty or stale result from it is not
    trustworthy while the archive is being written. ``degraded`` reports that
    fallback to the caller, which must not treat its answer as authoritative.
    """
    base = Path(db_path).as_posix()
    # BOTH attempts are read-only. The fallback MUST carry mode=ro too: a bare
    # `immutable=1` URI opens READWRITE|CREATE, which would auto-create a missing
    # archive.db and silently turn a DB failure into an empty archive.
    for query, degraded in (("mode=ro", False), ("mode=ro&immutable=1", True)):
        try:
            conn = sqlite3.connect(f"file:{base}?{query}", uri=True, timeout=5)
        except sqlite3.OperationalError:
            continue
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            return conn, degraded
        except sqlite3.OperationalError:
            conn.close()
    raise sqlite3.OperationalError(f"cannot open {db_path} read-only")


class _Index:
    """slug -> document map, rebuilt whenever the DB (or its WAL) changes."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self._lock = threading.Lock()
        self._key: tuple[float, ...] | None = None
        self._by_slug: dict[str, dict] = {}
        self._mtime = 0.0
        self._degraded = False
        self._last_error: str | None = None

    def _db_key(self) -> tuple[float, ...]:
        db = Path(self.cfg.db_path)
        key = []
        for p in (db, Path(str(db) + "-wal")):
            try:
                key.append(p.stat().st_mtime)
            except OSError:
                key.append(0.0)
        return tuple(key)

    def _set_state(self, degraded: bool, error: str | None, kept: int | None = None) -> None:
        """Record read health; log only on a change so requests don't spam."""
        self._last_error = error
        if degraded != self._degraded:
            if degraded:
                extra = f"; serving the last good index of {kept} document(s)" if kept else ""
                sys.stderr.write(f"pha serve: warning: DB read degraded ({error}){extra}\n")
            else:
                sys.stderr.write("pha serve: DB read recovered\n")
        self._degraded = degraded

    def reload(self) -> None:
        """Rebuild the slug -> document map, never trusting a bad read.

        A failed or degraded read must not REPLACE a good index with an empty
        one. ``immutable=1`` ignores a live WAL, so while the archive is being
        written it can legitimately come back with nothing even though documents
        exist — publishing that would turn every stable URL into a 404. When the
        read is untrustworthy and we already hold an index, keep serving it and
        retry on the next request (``_key`` is left stale on purpose). An empty
        result is only accepted when we have nothing to lose.
        """
        rows: list = []
        degraded = False
        error: str | None = None
        try:
            conn, degraded = _connect_ro(self.cfg.db_path)
        except sqlite3.Error as exc:
            conn, degraded, error = None, True, str(exc)
        if conn is not None:
            try:
                try:
                    rows = conn.execute(
                        "SELECT d.id, d.filename, d.path, d.dir_path, d.sha256, d.page_count, "
                        "d.status, d.created_at, d.palaeographer, d.palaeographer_model, "
                        "d.editor, d.editor_model, "
                        "b.citation AS reference, "
                        "b.parsed_json AS reference_json, b.source_format AS reference_format, "
                        "b.record_origin AS reference_origin "
                        "FROM documents d LEFT JOIN document_bibliography b "
                        "ON b.document_id = d.id"
                    ).fetchall()
                except sqlite3.Error:
                    # A database written before bibliographic sidecars existed:
                    # serve everything else, just without references.
                    rows = conn.execute(
                        "SELECT id, filename, path, dir_path, sha256, page_count, status, "
                        "created_at, palaeographer, palaeographer_model, editor, editor_model "
                        "FROM documents"
                    ).fetchall()
            except sqlite3.Error as exc:
                rows, degraded, error = [], True, str(exc)
            finally:
                conn.close()
        if degraded and not rows and self._by_slug:
            self._set_state(
                True,
                error or "read back no documents (immutable fallback ignores a live WAL)",
                kept=len(self._by_slug),
            )
            return
        by_slug: dict[str, dict] = {}
        for r in rows:
            d = dict(r)
            rel = addresses.document_rel_path(self.cfg, d)
            d["rel_path"] = rel
            slug = addresses.doc_slug(rel)
            d["slug"] = slug
            by_slug[slug] = d
        self._by_slug = by_slug
        self._mtime = max(self._db_key())
        self._key = self._db_key()
        self._set_state(degraded, error)

    def get(self, slug: str) -> dict | None:
        with self._lock:
            if self._key != self._db_key():
                self.reload()
            return self._by_slug.get(slug)

    def documents(self) -> list[dict]:
        """Every current document (each carries its ``slug``), for the goto page."""
        with self._lock:
            if self._key != self._db_key():
                self.reload()
            return list(self._by_slug.values())

    def count(self) -> int:
        with self._lock:
            if self._key != self._db_key():
                self.reload()
            return len(self._by_slug)

    def last_db_mtime(self) -> float:
        with self._lock:
            return self._mtime

    def degraded(self) -> bool:
        with self._lock:
            return self._degraded

    def last_error(self) -> str | None:
        with self._lock:
            return self._last_error


def _document_variants(cfg: Config, doc: dict) -> list[str]:
    """The document's variant directory names (cheap: one directory listing).

    ``edited-X`` is never listed beside ``edited-X@Y``: they are one variant, so
    the overview must not show a reading twice (see
    ``enhancements/pha-duplicate-edited-variants-bug-report.md``).
    """
    from . import addresses
    from .ingest import _library_doc_dir

    doc_dir = _library_doc_dir(cfg, doc)
    if doc_dir is None or not doc_dir.is_dir():
        return []
    names = [d.name for d in doc_dir.iterdir() if d.is_dir()]
    current = {
        "edited": (doc.get("editor"), doc.get("editor_model")),
        "transcription": (doc.get("palaeographer"), doc.get("palaeographer_model")),
    }
    return sorted(addresses.collapse_variant_aliases(names, current=current))


def _reference_of(doc: dict) -> str | None:
    """The stored bibliographic reference for a document, if it has one."""
    return doc.get("reference") or None


def _reference_verified(doc: dict) -> bool | None:
    """False when the reference was machine-drafted rather than human-supplied.

    Serve shows the marker next to a reference instead of presenting a
    machine-guessed imprint as fact. The rule itself lives in `bibliography`.
    """
    from .bibliography import verified_from_origin

    if not _reference_of(doc):
        return None
    return verified_from_origin(doc.get("reference_origin"))


def _reference_agent_drafted(doc: dict) -> bool:
    """Whether this reference must be badged in the page itself.

    Only a model-drafted reference is badged; one imported from the owner's
    library is reported by `pha bib` instead of warning on every page.
    """
    from .bibliography import agent_drafted_from_origin

    return agent_drafted_from_origin(doc.get("reference_origin"))


def _reference_record(doc: dict) -> dict | None:
    """The normalised record behind the reference, for API consumers."""
    raw = doc.get("reference_json")
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return None


def _reference_html(doc: dict) -> str:
    """The reference as a small HTML block, with the model-drafted badge."""
    ref = _reference_of(doc)
    if not ref:
        return ""
    marker = ""
    if _reference_agent_drafted(doc):
        marker = ' <span class="muted">[unverified reference]</span>'
    return f'<p class="muted">{html.escape(ref)}{marker}</p>'


def make_handler(cfg: Config, index: _Index, quiet: bool = False):
    class Handler(BaseHTTPRequestHandler):
        server_version = "pha-serve"

        def log_message(self, fmt, *args):  # noqa: A003 - stdlib signature
            if not quiet:
                sys.stderr.write("pha serve: " + (fmt % args) + "\n")

        # ---- helpers -----------------------------------------------------
        def _send(self, status: int, body: bytes, ctype: str, extra: dict | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, status: int, payload: dict, extra: dict | None = None) -> None:
            self._send(status, json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                       "application/json; charset=utf-8", extra)

        def _error(self, status: int, message: str) -> None:
            self._json(status, {"ok": False, "error": message})

        def _html(self, status: int, body: bytes) -> None:
            self._send(status, body, "text/html; charset=utf-8", {
                "Cache-Control": "no-cache",
                "X-Content-Type-Options": "nosniff",
                # No external asset, no CDN: the viewer works offline.
                "Content-Security-Policy": (
                    "default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; "
                    "script-src 'unsafe-inline'"),
            })

        def _redirect(self, location: str) -> None:
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", location)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def _not_found_html(self, message: str) -> None:
            body = ('<main class="plain"><div class="wrap">'
                    f'<h1>{html.escape(message)}</h1>'
                    '<p class="muted">No such page on this server.</p>'
                    '<p><a class="btn" href="/" title="go to a document and page">⌂ home</a> '
                    '<a class="btn" href="/health">/health</a></p>'
                    '</div></main>')
            self._html(HTTPStatus.NOT_FOUND, _html_page("not found", body))

        def _source_name(self, doc: dict, page: int) -> str | None:
            """The page's source image stem (directory-of-images documents)."""
            try:
                conn, _ = _connect_ro(cfg.db_path)
                try:
                    row = conn.execute(
                        "SELECT source_name FROM pages WHERE document_id=? AND page_no=?",
                        (doc.get("id"), page)).fetchone()
                    return row["source_name"] if row else None
                finally:
                    conn.close()
            except sqlite3.Error:
                return None

        def _page_reading(self, doc: dict, page: int) -> tuple[dict | None, str | None]:
            """Load one page's raw transcription and effective edited reading.

            Returns ``(data, error)``.  ``data`` is a plain dict so the
            connection can be closed before rendering; a text-read failure is
            recorded as ``text_error`` and must not take the image/navigation
            down with it.  The DB is the same authority as `pha page`: library
            files that a human edited but did not yet import are deliberately
            not consulted here.
            """
            try:
                conn, _ = _connect_ro(cfg.db_path)
                try:
                    row = conn.execute(
                        "SELECT * FROM pages WHERE document_id=? AND page_no=?",
                        (doc.get("id"), page)).fetchone()
                    if row is None:
                        return {
                            "exists": False,
                            "source_name": None,
                            "raw_text": None,
                            "status": None,
                            "raw_label": None,
                            "raw_pinned": False,
                            "raw_reviewed": False,
                            "edited": None,
                            "text_error": None,
                        }, None

                    raw = db.row_get(row, "raw_text")
                    pal = (db.row_get(row, "palaeographer")
                           or doc.get("palaeographer"))
                    pal_model = (db.row_get(row, "palaeographer_model")
                                 or doc.get("palaeographer_model"))
                    raw_label = None
                    if pal:
                        variant = f"transcription-{pal}"
                        if pal_model:
                            variant += f"@{pal_model}"
                        raw_label = addresses.variant_label(variant)

                    data = {
                        "exists": True,
                        "source_name": db.row_get(row, "source_name"),
                        "raw_text": raw,
                        "status": db.row_get(row, "status"),
                        "page_error": db.row_get(row, "error"),
                        "raw_label": raw_label,
                        "raw_pinned": bool(db.row_get(row, "pinned_at")),
                        "raw_reviewed": bool(db.row_get(row, "reviewed_at")),
                        "edited": None,
                        "text_error": None,
                    }

                    # The effective edit is the same reading `pha page --edited`,
                    # `pha cite --edited` and the MCP tools expose.  A waiting
                    # row is not a reading: never present a `*waiting*` stub.
                    try:
                        edit = db.effective_edit_for_page(
                            conn, row["id"], doc.get("editor"))
                        if edit is not None and db.row_get(edit, "status") == "done":
                            edit_text = edit["text"] or ""
                            if edit_text.strip():
                                editor = edit["editor"]
                                edit_model = db.row_get(edit, "editor_model")
                                if not edit_model and editor == doc.get("editor"):
                                    edit_model = doc.get("editor_model")
                                variant = f"edited-{editor}"
                                if edit_model:
                                    variant += f"@{edit_model}"
                                data["edited"] = {
                                    "editor": editor,
                                    "model": edit_model,
                                    "text": edit_text,
                                    "label": addresses.variant_label(variant),
                                    "pinned": bool(db.row_get(edit, "pinned_at")),
                                    "reviewed": bool(db.row_get(edit, "reviewed_at")),
                                }
                    except sqlite3.Error as exc:
                        # A legacy or transient page_edits read must not hide
                        # the raw transcription or break navigation.
                        data["text_error"] = str(exc)
                    return data, None
                finally:
                    conn.close()
            except sqlite3.Error as exc:
                return None, str(exc)

        def _records(self, slug: str | None, query: str) -> None:
            """Encoder records as JSON: archive-wide or one document/page.

            ``/records[.json]`` lists the whole archive;
            ``/doc/<slug>/records[.json][?page=N]`` scopes it to a document (and
            to the records that START on page N).  Filters mirror
            ``pha records``.  Read-only and model-free: the rows are read in one
            transaction so ``total`` and the page cannot disagree mid-encode.
            """
            q = parse_qs(query, keep_blank_values=True)
            try:
                limit = max(1, min(_query_int(q, "limit", 200), 1000))
                offset = max(0, _query_int(q, "offset", 0))
                page_value = None
                if "page" in q:
                    page_value = _query_int(q, "page", 0)
                    if page_value < 1:
                        raise ValueError("page must be >= 1")
                fields: dict[str, str] = {}
                for raw in q.get("field", []):
                    name, sep, value = raw.partition("=")
                    if not sep or not name:
                        raise ValueError(f"field expects NAME=VALUE (got {raw!r})")
                    fields[name] = value
            except ValueError as exc:
                self._error(HTTPStatus.BAD_REQUEST, str(exc))
                return

            encoder = (q.get("encoder") or [None])[0]
            kind = (q.get("kind") or q.get("record_kind") or [None])[0]
            collection = (q.get("collection") or [None])[0]
            ignore_case = _query_flag(q, "ignore_case", "case_insensitive")

            doc = None
            if slug is not None:
                doc = index.get(slug)
                if doc is None:
                    self._error(HTTPStatus.NOT_FOUND, f"unknown slug {slug!r}")
                    return

            try:
                conn, degraded = _connect_ro(cfg.db_path)
            except sqlite3.Error:
                # Never echo the exception: sqlite messages can carry the
                # absolute DB path, and this server exposes no machine paths.
                self._error(HTTPStatus.SERVICE_UNAVAILABLE,
                            "cannot open the archive database")
                return
            try:
                try:
                    conn.execute("BEGIN")
                    listing = db.record_listing(
                        conn, limit=limit, offset=offset,
                        document_id=doc["id"] if doc is not None else None,
                        collection=collection, encoder=encoder,
                        record_kind=kind, fields=fields or None,
                        ignore_case=ignore_case, page=page_value,
                    )
                    conn.execute("ROLLBACK")
                except ValueError as exc:
                    self._error(HTTPStatus.BAD_REQUEST, str(exc))
                    return
                except sqlite3.Error:
                    self._error(HTTPStatus.SERVICE_UNAVAILABLE,
                                "cannot read the archive records")
                    return
            finally:
                conn.close()

            records = []
            for row in listing["records"]:
                rec = db.record_public(row)
                rel_path = addresses.document_rel_path(
                    cfg, {"path": row["path"], "filename": row["filename"],
                          "dir_path": row["dir_path"]})
                rec_slug = addresses.doc_slug(rel_path)
                page_no = rec["page_no"]
                page_int = None
                if isinstance(page_no, int) and not isinstance(page_no, bool):
                    page_int = page_no
                elif isinstance(page_no, str) and page_no.strip().isdigit():
                    page_int = int(page_no.strip())
                records.append({
                    "id": rec["id"],
                    "document_id": rec["document_id"],
                    "slug": rec_slug,
                    "rel_path": rel_path,
                    "filename": row["filename"],
                    "collection": row["dir_path"] or "(root)",
                    "page_no": page_int if page_int is not None else page_no,
                    "encoder": rec["encoder"],
                    "kind": rec["kind"],
                    "created_at": rec["created_at"],
                    "data": rec["data"],
                    "viewer_url": (_viewer_url(rec_slug, page_int)
                                   if page_int is not None else None),
                })
            payload: dict = {
                "ok": True,
                "total": listing["total"],
                "limit": listing["limit"],
                "offset": listing["offset"],
                # A degraded read means the immutable fallback ignored a live
                # WAL: an empty list is not authoritative while the archive is
                # being written (same contract as /health).
                "degraded": degraded,
                "records": records,
            }
            if doc is not None:
                payload.update({
                    "slug": slug,
                    "rel_path": doc.get("rel_path"),
                    "document_id": doc.get("id"),
                    "filename": doc.get("filename"),
                    "page": page_value,
                })
            self._json(HTTPStatus.OK, payload, {"Cache-Control": "no-cache"})

        def _page_records(self, doc: dict, page: int) -> tuple[list[dict], str | None]:
            """Records that START on this page (same reader as `pha page --json`)."""
            try:
                conn, _ = _connect_ro(cfg.db_path)
            except sqlite3.Error as exc:
                return [], str(exc)
            try:
                return db.page_records(conn, doc.get("id"), page), None
            except sqlite3.Error as exc:
                return [], str(exc)
            finally:
                conn.close()

        # ---- routes ------------------------------------------------------
        def do_GET(self):  # noqa: N802 - stdlib signature
            self.route()

        def do_HEAD(self):  # noqa: N802 - stdlib signature
            self.route()

        def route(self) -> None:
            parsed = urlparse(self.path)
            path = unquote(parsed.path)
            query = parsed.query
            if path in ("/health", "/health.json"):
                self._json(HTTPStatus.OK, {
                    "ok": True,
                    "archive": str(cfg.archive_dir),
                    "docs": index.count(),
                    "last_db_mtime": index.last_db_mtime(),
                    # A degraded read means the DB could only be opened with the
                    # immutable fallback (no live WAL): the index may be stale.
                    "degraded": index.degraded(),
                    "last_error": index.last_error(),
                })
                return
            if path in ("/records", "/records.json"):
                self._records(None, query)
                return
            if path in ("/", "/index.html"):
                self._home(query)
                return
            if path in ("/docs", "/docs/"):
                self._docs()
                return
            if not path.startswith("/doc/"):
                self._error(HTTPStatus.NOT_FOUND, "not found")
                return
            rest = path[len("/doc/"):]
            # `records` is a JSON suffix, like `meta.json`; slugs never contain
            # a slash, so `rsplit` yields exactly the document slug.
            if rest.endswith("/records") or rest.endswith("/records.json"):
                self._records(rest.rsplit("/", 1)[0], query)
                return
            if rest.endswith("/meta.json"):
                self._meta(rest[: -len("/meta.json")])
                return
            m = _PAGE_RE.match(rest)
            if m:
                self._image(m.group("slug"), int(m.group("page")))
                return
            m = _VIEW_RE.match(rest)
            if m:
                self._viewer(m.group("slug"), int(m.group("page")), query)
                return
            if rest.endswith("/go"):
                self._go(rest[: -len("/go")], urlparse(self.path).query)
                return
            slug = rest.rstrip("/")
            if slug and "/" not in slug:
                self._overview(slug)
                return
            self._error(HTTPStatus.NOT_FOUND, "not found")

        def _meta(self, slug: str) -> None:
            doc = index.get(slug)
            if doc is None:
                self._error(HTTPStatus.NOT_FOUND, f"unknown slug {slug!r}")
                return
            total = doc.get("page_count") or 0
            self._json(HTTPStatus.OK, {
                "ok": True,
                "slug": slug,
                "rel_path": doc.get("rel_path"),
                "filename": doc.get("filename"),
                "page_count": doc.get("page_count"),
                "sha256": doc.get("sha256"),
                "status": doc.get("status"),
                # The document's bibliographic reference, when it has a sidecar.
                "reference": _reference_of(doc),
                "reference_verified": _reference_verified(doc),
                "bibliography": _reference_record(doc),
                "variants": _document_variants(cfg, doc),
                # Navigable page addresses. `render_url` is the raw image; the
                # viewer wraps it with prev/next and a position. `{page}` is
                # substituted by the caller (zero-padding is optional).
                "render_url": f"/doc/{slug}/p{{page}}.jpg",
                "viewer_url": f"/doc/{slug}/p{{page}}",
                "overview_url": _overview_url(slug),
                # Encoder records (JSON): the whole document, and the records
                # that START on a page. `{page}` is substituted by the caller.
                "records_url": _records_url(slug),
                "page_records_url": f"/doc/{slug}/records.json?page={{page}}",
                "pages": {"first": 1, "last": total},
            })

        def _image(self, slug: str, page: int) -> None:
            doc = index.get(slug)
            if doc is None:
                self._error(HTTPStatus.NOT_FOUND, f"unknown slug {slug!r}")
                return
            total = doc.get("page_count") or 0
            if page < 1 or (total and page > total):
                self._error(HTTPStatus.NOT_FOUND,
                            f"page {page} out of range (1-{total or '?'})")
                return
            source_name = self._source_name(doc, page)
            render = addresses.render_path(cfg, doc, page, source_name)
            if render is None or not render.is_file():
                self._error(HTTPStatus.NOT_FOUND, "no render for this page")
                return
            try:
                blob = render.read_bytes()
            except OSError as e:
                self._error(HTTPStatus.INTERNAL_SERVER_ERROR, f"cannot read render: {e}")
                return
            # The URL is stable but the bytes behind it may change after a
            # re-process, so tell clients to revalidate rather than pin a copy.
            self._send(HTTPStatus.OK, blob, "image/jpeg",
                       {"Cache-Control": "no-cache"})

        def _viewer(self, slug: str, page: int, query: str = "") -> None:
            """The reading surface for one page: image + tabbed text + navigation.

            The image stays on the left; the right side is a no-JS tab strip
            (Raw / Edited / Records) selected with ``?view=``.  Works with
            JavaScript disabled (plain links and a GET form); JS only adds arrow
            keys and neighbour-image prefetch.  The DB is the authority for the
            text and the records, exactly as for `pha page` and the MCP tools.
            """
            doc = index.get(slug)
            if doc is None:
                self._not_found_html(f"unknown document {slug!r}")
                return
            total = doc.get("page_count") or 0
            if page < 1 or (total and page > total):
                self._not_found_html(_out_of_range(page, total))
                return
            name = doc.get("filename") or slug
            has_prev = page > 1
            has_next = page < total if total else True

            def control(label: str, url: str, enabled: bool) -> str:
                if enabled:
                    return f'<a class="btn" href="{url}">{label}</a>'
                return f'<span class="btn">{label}</span>'

            nav = " ".join((
                control("⤒ first", _viewer_url(slug, 1), has_prev),
                control("◀ prev", _viewer_url(slug, page - 1), has_prev),
                control("next ▶", _viewer_url(slug, page + 1), has_next),
                control("last ⤓", _viewer_url(slug, total), bool(total) and has_next),
            ))

            reading, read_error = self._page_reading(doc, page)
            if read_error and not quiet:
                sys.stderr.write(
                    f"pha serve: warning: page text read failed for {slug} "
                    f"p{page}: {read_error}\n")
            source_name = reading.get("source_name") if reading else None
            render = addresses.render_path(cfg, doc, page, source_name)
            if render is None or not render.is_file():
                # Navigation must never dead-end: say what is missing and keep
                # the controls (contrast /p{N}.jpg, which 404s).
                media = ('<div class="notice">'
                         f'<p><strong>No render for page {page}.</strong></p>'
                         '<p class="muted">This page has no image in the archive. '
                         'The prev/next controls still work.</p></div>')
            else:
                media = (f'<img class="page" src="{_jpg_url(slug, page)}" '
                         f'alt="{html.escape(name)} — page {page}">')

            records, records_error = self._page_records(doc, page)
            values = parse_qs(query)
            view = (values.get("view") or ["raw"])[0]
            if view not in ("raw", "edited", "records"):
                view = "raw"

            def tab(label: str, key: str) -> str:
                cls = "tab on" if view == key else "tab"
                return (f'<a class="{cls}" href="{_viewer_url(slug, page)}?view={key}">'
                        f'{html.escape(label)}</a>')

            tabs = ('<nav class="tabs">' + tab("Raw", "raw") + tab("Edited", "edited")
                    + tab(f"Records ({len(records)})", "records") + "</nav>")

            if read_error:
                raw_panel = ('<section class="reading"><h2>Page text</h2>'
                             '<p class="muted">Page text is temporarily unavailable.</p>'
                             '</section>')
                edited_panel = raw_panel
            else:
                status = reading.get("status") if reading else None
                if not reading or not reading.get("exists"):
                    empty = f"No page record is stored for page {page}."
                elif status and status != "done":
                    empty = (f"No transcription text is stored for this page "
                             f"(status: {status}).")
                else:
                    empty = "This page is marked done but has no transcription text."
                raw_panel = _reading_panel(
                    "Transcription (raw)", reading.get("raw_text") if reading else None,
                    _provenance(reading.get("raw_label") if reading else None,
                                pinned=bool(reading.get("raw_pinned")) if reading else False,
                                reviewed=bool(reading.get("raw_reviewed")) if reading else False),
                    empty)
                edited = reading.get("edited") if reading else None
                if edited:
                    edited_panel = _markdown_panel(
                        "Edited reading", edited["text"],
                        _provenance(edited["label"], pinned=edited["pinned"],
                                    reviewed=edited["reviewed"]),
                        "")
                elif reading and reading.get("text_error"):
                    edited_panel = ('<p class="muted">The edited reading could not '
                                    'be loaded.</p>')
                else:
                    edited_panel = ('<section class="reading"><h2>Edited reading</h2>'
                                    '<p class="muted">No filled edited reading for this '
                                    'page yet.</p></section>')

            if records_error:
                records_panel = ('<section class="reading"><h2>Encoder records</h2>'
                                 f'<p class="muted">Records are temporarily unavailable: '
                                 f'{html.escape(records_error)}</p></section>')
            elif not records:
                records_panel = ('<section class="reading"><h2>Encoder records</h2>'
                                 '<p class="muted">No encoder records START on this page.'
                                 '</p></section>')
            else:
                cards = []
                for rec in records:
                    data = rec.get("data") or {}
                    fields = []
                    for key, value in data.items():
                        if key == "text" or value is None or value == "":
                            continue
                        if isinstance(value, (dict, list)):
                            value = json.dumps(value, ensure_ascii=False)
                        fields.append(f'<tr><td class="muted">{html.escape(str(key))}</td>'
                                      f'<td>{html.escape(str(value))}</td></tr>')
                    page_no = rec.get("page_no")
                    where = f' · p.{page_no}' if page_no is not None else ''
                    cards.append(
                        '<div class="record">'
                        f'<h3>#{rec.get("id")} · '
                        f'{html.escape(str(rec.get("encoder") or "?"))}/'
                        f'{html.escape(str(rec.get("kind") or "?"))}{where}</h3>'
                        + (f'<pre class="transcript">{html.escape(data["text"])}</pre>'
                           if isinstance(data.get("text"), str) and data["text"].strip()
                           else "")
                        + (f'<table class="fields"><tbody>{"".join(fields)}</tbody></table>'
                           if fields else "")
                        + '</div>')
                records_panel = ('<section class="reading"><h2>Encoder records</h2>'
                                 + "".join(cards) + '</section>')

            text_panels = tabs + {
                "raw": raw_panel, "edited": edited_panel, "records": records_panel,
            }[view]

            main = (f'<main class="reader"><section class="reader-media">{media}</section>'
                    '<div class="splitter" role="separator" aria-orientation="vertical" '
                    'aria-label="resize the page image and the text" tabindex="0" '
                    'title="drag to resize · double-click to reset"></div>'
                    f'<section class="reader-text">{text_panels}</section></main>')

            of_total = f" of {total}" if total else ""
            max_attr = f' max="{total}"' if total else ''
            header = "".join((
                f'<header><a class="btn" href="{_home_url()}" '
                'title="go to a document and page">⌂</a>',
                f'<a class="btn" href="{_overview_url(slug)}" '
                'title="document overview">▤</a>',
                f'<strong>{html.escape(name)}</strong>',
                f'<span class="muted">p. {page}{of_total}</span>',
                '<span class="spacer"></span>',
                nav,
                f'<form class="inline-form" action="{_go_url(slug)}" method="get">'
                f'<input type="number" name="page" min="1"{max_attr} value="{page}" '
                'aria-label="page number"><button>go</button></form>',
                '</header>',
            ))
            footer = "".join((
                f'<footer><span class="muted">{html.escape(doc.get("rel_path") or "")}</span>',
                '<span class="spacer"></span>',
                f'<a href="{_jpg_url(slug, page)}">jpg</a>',
                f'<a href="{_records_url(slug, page)}">records</a>',
                f'<a href="{_meta_url(slug)}">meta.json</a>',
                f'<code>pha cite {doc.get("id")} {page}</code></footer>',
            ))

            pre = []
            if has_prev:
                pre.append(f'<link rel="prefetch" href="{_jpg_url(slug, page - 1)}" as="image">')
            if has_next:
                pre.append(f'<link rel="prefetch" href="{_jpg_url(slug, page + 1)}" as="image">')
            js_prev = json.dumps(_viewer_url(slug, page - 1)) if has_prev else "null"
            js_next = json.dumps(_viewer_url(slug, page + 1)) if has_next else "null"
            pre.append(SPLITTER_JS)
            pre.append("<script>const P=" + js_prev + ",N=" + js_next + ";"
                       "addEventListener('keydown',e=>{const t=e.target;"
                       "if(t&&(t.tagName==='INPUT'||t.tagName==='TEXTAREA'||"
                       "(t.closest&&t.closest('pre,[data-keys-off]'))))return;"
                       "if(e.key==='ArrowLeft'||e.key==='k'){if(P)location.href=P}"
                       "else if(e.key==='ArrowRight'||e.key==='j'){if(N)location.href=N}"
                       "});</script>")
            self._html(HTTPStatus.OK, _html_page(
                f"{name} — p. {page}", header + main + _reference_html(doc) + footer,
                head_extra="".join(pre)))

        def _overview(self, slug: str) -> None:
            """`/doc/{slug}/` — metadata, a page-range list and a jump box."""
            doc = index.get(slug)
            if doc is None:
                self._not_found_html(f"unknown document {slug!r}")
                return
            total = doc.get("page_count") or 0
            name = doc.get("filename") or slug
            variants = _document_variants(cfg, doc)
            max_attr = f' max="{total}"' if total else ''
            bits = [
                f'<header><a class="btn" href="{_home_url()}" '
                'title="go to a document and page">⌂</a>'
                f'<strong>{html.escape(name)}</strong>'
                f'<span class="muted">{total or "?"} pages</span></header>',
                '<main class="plain"><div class="wrap">',
                f'<p><a class="btn" href="{_viewer_url(slug, 1)}">▶ Start reading at p. 1</a></p>',
                f'<p class="muted">{html.escape(doc.get("rel_path") or "")}<br>'
                f'sha {html.escape((doc.get("sha256") or "")[:12])} · '
                f'{html.escape(doc.get("status") or "?")}</p>',
                _reference_html(doc),
                '<h2>Pages</h2>',
                f'<p class="ranges">{_range_links(slug, total)}</p>',
                f'<form class="inline-form" action="{_go_url(slug)}" method="get"><label>Go to page '
                f'<input type="number" name="page" min="1"{max_attr} required> '
                '<button>go</button></label></form>',
            ]
            if variants:
                bits.append('<h2>Variants</h2>'
                            f'<p class="muted">{html.escape(", ".join(variants))}</p>')
            bits.append('</div></main>')
            bits.append('<footer><span class="muted">pha serve</span>'
                        '<span class="spacer"></span>'
                        f'<a href="{_records_url(slug)}">records.json</a> '
                        f'<a href="{_meta_url(slug)}">meta.json</a></footer>')
            self._html(HTTPStatus.OK, _html_page(name, "".join(bits)))

        def _go(self, slug: str, query: str) -> None:
            """`/doc/{slug}/go?page=N` — the JS-free jump box, redirects to the viewer."""
            doc = index.get(slug)
            if doc is None:
                self._not_found_html(f"unknown document {slug!r}")
                return
            values = parse_qs(query).get("page") or []
            try:
                page = int(values[0])
            except (IndexError, ValueError):
                self._not_found_html("page must be a number")
                return
            total = doc.get("page_count") or 0
            if page < 1 or (total and page > total):
                self._not_found_html(_out_of_range(page, total))
                return
            self._redirect(_viewer_url(slug, page))

        def _goto(self, raw: str) -> tuple[str | None, str]:
            """Resolve one goto expression to a page URL, or to a result fragment.

            Returns ``(url, html)``: exactly one is set. The redirect targets the
            viewer when a page was given, the document overview when only the
            document was. Ambiguity is answered with the candidates, never with
            a guess.
            """
            s = raw.strip()
            if not s:
                return None, ""
            # Whole-string exact naming first: "141", a slug, a filename or a
            # path opens that document — even when the slug ends in digits
            # ("…-2008"), which a page split would otherwise turn into page 2008.
            exact = _exact_documents(index, s)
            if exact:
                matches, page = exact, None
            else:
                ref, page = _goto_expression(s)
                matches = _find_documents(index, ref)
                if page is not None:
                    # A hyphen/colon document name can itself end in digits:
                    # "lettere-1968" / "bcj-04" parse as a page split, but the
                    # WHOLE string may name exactly one document. Prefer that
                    # unless the split really lands on a unique document's page.
                    split_ok = (len(matches) == 1
                                and _page_fits(matches[0], page))
                    whole = _find_documents(index, s)
                    if whole and not split_ok and len(whole) == 1:
                        matches, page = whole, None
                    elif not matches and whole:
                        matches, page = whole, None
            if not matches:
                return None, (f'<p class="notice"><strong>No document matches '
                              f'“{html.escape(s)}”.</strong> '
                              'Give a document id, filename, slug or path '
                              '— or <a href="/docs">browse all documents</a>.</p>')
            if len(matches) > 1:
                return None, _candidates_html(matches, page, s)
            doc = matches[0]
            slug = str(doc.get("slug") or "")
            total = int(doc.get("page_count") or 0)
            if page is None:
                return _overview_url(slug), ""
            if page < 1 or (total and page > total):
                return None, (f'<p class="notice"><strong>'
                              f'{html.escape(_out_of_range(page, total))}</strong> '
                              f'for #{doc.get("id")} '
                              f'{html.escape(str(doc.get("filename") or slug))} — '
                              f'<a href="{_overview_url(slug)}">open its overview</a>.</p>')
            return _viewer_url(slug, page), ""

        def _home(self, query: str) -> None:
            """`/` — the goto page: one box for a document and a page.

            Accepts what an agent writes beside a citation (see
            `_goto_expression`) or a pasted page URL, and lands on the viewer
            (or the document overview when no page was named).
            """
            values = parse_qs(query, keep_blank_values=True)
            raw = (values.get("q") or [""])[0].strip()
            result = ""
            if raw:
                target, result = self._goto(raw)
                if target:
                    self._redirect(target)
                    return
            docs = index.documents()
            form = (
                '<form class="goto-form" action="/" method="get">'
                f'<input type="text" name="q" value="{html.escape(raw)}" '
                'placeholder="141-951 · 141:951 · #141 p951 · bcj-04 p951 · or a page URL" '
                'aria-label="document and page" autofocus>'
                '<button>go</button></form>')
            bits = [
                f'<header><a class="btn" href="{_home_url()}" title="home">⌂</a>'
                '<strong>pha serve</strong>'
                '<span class="muted">go to a document and page</span></header>',
                '<main class="plain"><div class="wrap">',
                '<h1>Go to a document and page</h1>',
                form,
                '<p class="muted">Give a document id, slug, filename or path and a page '
                '— <code>141-951</code> or <code>141:951</code> (no space needed on a '
                'phone), <code>#141 p951</code>, <code>doc 141 page 951</code>, '
                '<code>bcj-04 p951</code> — or paste a page URL. A document alone opens '
                'its overview.</p>',
                result,
                f'<p class="muted"><a href="{_docs_url()}">Browse all {len(docs)} '
                'documents</a> · <a href="/health">health</a> · '
                '<a href="/records.json">records.json</a></p>',
                '</div></main>',
            ]
            self._html(HTTPStatus.OK,
                       _html_page("pha serve — go to a page", "".join(bits)))

        def _docs(self) -> None:
            """`/docs` — every document by collection, linking to its overview."""
            docs = sorted(index.documents(),
                          key=lambda d: (str(d.get("rel_path") or ""),
                                         int(d.get("id") or 0)))
            groups: dict[str, list[dict]] = {}
            for d in docs:
                groups.setdefault(str(d.get("dir_path") or ""), []).append(d)
            bits = [
                f'<header><a class="btn" href="{_home_url()}" title="home">⌂</a>'
                '<strong>Documents</strong>'
                f'<span class="muted">{len(docs)} document(s)</span></header>',
                '<main class="plain"><div class="wrap">',
            ]
            for key in sorted(groups):
                display = (key[len("collections/"):] if key.startswith("collections/")
                           else key) or "(root)"
                bits.append(f'<h2>{html.escape(display)}</h2><ul class="matches">')
                for d in groups[key]:
                    bits.append(
                        f'<li><a href="{_overview_url(str(d.get("slug") or ""))}">'
                        f'#{d.get("id")} · '
                        f'{html.escape(str(d.get("filename") or ""))}</a> '
                        f'<span class="muted">· {d.get("page_count") or "?"} pages'
                        f'</span></li>')
                bits.append('</ul>')
            bits.append('</div></main>')
            self._html(HTTPStatus.OK, _html_page("pha serve — documents", "".join(bits)))

    return Handler


def make_server(cfg: Config, host: str = "127.0.0.1", port: int = 8765,
                quiet: bool = False) -> ThreadingHTTPServer:
    """Build (but do not start) the server. Tests pass port 0 for an ephemeral port."""
    index = _Index(cfg)
    index.reload()
    srv = ThreadingHTTPServer((host, port), make_handler(cfg, index, quiet=quiet))
    srv.daemon_threads = True
    return srv


def _is_loopback(host: str) -> bool:
    if host in ("", "localhost"):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def run_server(cfg: Config, host: str = "127.0.0.1", port: int = 8765,
               quiet: bool = False) -> None:
    if not _is_loopback(host):
        print(f"warning: binding to {host} exposes the archive to your network; "
              "use 127.0.0.1 unless you deliberately need LAN/mobile access",
              file=sys.stderr)
    srv = make_server(cfg, host=host, port=port, quiet=quiet)
    shown = host if host not in ("", "0.0.0.0", "::") else "127.0.0.1"
    base = f"http://{shown}:{srv.server_address[1]}"
    print(f"pha serve: read-only page viewer on {base}")
    print(f"  goto:    {base}/   (paste a document and page, or a page URL)")
    print(f"  health:  {base}/health")
    print(f"  example: {base}/doc/<slug>/p001   (image + transcription + edited reading)")
    print(f"  image:   {base}/doc/<slug>/p001.jpg")
    print(f"  records: {base}/doc/<slug>/records.json   (encoder output, JSON)")
    print("  Ctrl-C to stop")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\npha serve: stopped")
    finally:
        srv.server_close()
