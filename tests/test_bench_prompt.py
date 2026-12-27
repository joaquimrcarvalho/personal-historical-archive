"""The benchmark's own palaeographer prompt: a corpus is self-contained.

A benchmark is an experiment. If its prompt is the archive's
`palaeographers/<id>.md`, that file can be edited after the run (or between two
runs of the same corpus) and the two readings stop being comparable; tuning a
benchmark prompt would also change every document using the same rules id.

So the prompt is copied INTO the corpus once, and `pha bench run` reads only
the corpus copy: `palaeographer.md` (the rules prompt, front matter included)
and `prompt.md` (the document prompt appended after it).
"""
from __future__ import annotations

import hashlib
import json
import threading
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from personal_historical_archive import bench, benchui
from personal_historical_archive import testrun

READING = """# Benchmark: 001 — Model A

Source: book.pdf (pha page 1)
Model: Model A via api (model `model-A`); pha palaeographer rules, editor pass OFF

## Transcription

```
old reading
```
"""


def make_corpus(cfg, name="pc", palaeographer="default", readers=("A", "B")):
    root = cfg.bench_root / "collections" / name
    root.mkdir(parents=True, exist_ok=True)
    for r in readers:
        (root / r).mkdir(exist_ok=True)
        (root / r / "001.md").write_text(READING.replace("Model A", f"Model {r}"),
                                        encoding="utf-8")
    data = {
        "title": "Prompt test corpus",
        "palaeographer": palaeographer,
        "document": {"path": "dropbox/book.pdf", "pages": {"1": "001"}},
        "images": {"mode": "render"},
        "readings": [{"dir": r, "label": f"Model {r}", "model": f"model-{r}",
                      "access": "api"} for r in readers],
        "gold": {"reviewer": "Reviewer"},
    }
    (root / "bench.yaml").write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    doc = cfg.data / "dropbox" / "book.pdf"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_bytes(b"%PDF fake")
    return bench.load_corpus(root)


def _fake_run(calls):
    """Stands in for testrun.run_test: records the prompt args, writes a page."""
    def fake(cfg, target, *, pages=1, palaeographer=None, editor=None, encoder=None,
             model=None, prompt=None, temperature=None, max_tokens=None, verbose=True,
             page=None, palaeographer_file=None):
        calls.append({"palaeographer_file": palaeographer_file, "prompt": prompt,
                      "model": model, "page": page})
        scratch = Path(cfg.data) / ".fake-test" / f"run-{len(calls)}"
        docdir = scratch / "book"
        docdir.mkdir(parents=True, exist_ok=True)
        (docdir / f"page-{page}-transcription.md").write_text(
            f"new transcription page {page} from {model}", encoding="utf-8")
        return {"scratch": str(scratch)}
    return fake


# --------------------------------------------------------------------------- seeding

def test_install_copies_the_archive_prompt_into_the_corpus(cfg):
    corpus = make_corpus(cfg)
    archive = cfg.palaeographers["default"].prompt_file
    assert bench.corpus_prompt_path(corpus) is None

    path = bench.install_corpus_prompt(corpus, cfg)
    assert path == corpus.root / "palaeographer.md"
    assert path.read_text(encoding="utf-8") == archive.read_text(encoding="utf-8")
    assert bench.corpus_prompt_sha(corpus) == hashlib.sha256(path.read_bytes()).hexdigest()


def test_the_copy_is_never_overwritten_a_second_time(cfg):
    corpus = make_corpus(cfg)
    path = bench.install_corpus_prompt(corpus, cfg)
    path.write_text("my tuned benchmark prompt\n", encoding="utf-8")
    again = bench.install_corpus_prompt(corpus, cfg)
    assert again == path
    assert path.read_text(encoding="utf-8") == "my tuned benchmark prompt\n"
    # ... unless explicitly forced (the --from path)
    forced = bench.install_corpus_prompt(corpus, cfg, force=True)
    assert forced.read_text(encoding="utf-8") == cfg.palaeographers["default"].prompt_file.read_text(encoding="utf-8")


def test_install_with_an_unknown_palaeographer_is_an_error(cfg):
    corpus = make_corpus(cfg, palaeographer="no-such-rules")
    with pytest.raises(SystemExit) as exc:
        bench.install_corpus_prompt(corpus, cfg)
    assert "no-such-rules" in str(exc.value)


def test_seeded_from_the_sidecar_when_bench_yaml_names_no_rules(cfg):
    """The 1577 case: bench.yaml has `palaeographer: ''`; the document sidecar
    is what a run would have used, so that is the prompt copied in."""
    corpus = make_corpus(cfg, palaeographer="")
    col = cfg.dropbox / "collections" / "c2"
    col.mkdir(parents=True, exist_ok=True)
    (col / "pha.yaml").write_text(
        "palaeographer:\n  rules: default\n  model: default\n", encoding="utf-8")
    (col / "book.pdf").write_bytes(b"%PDF")
    corpus.document = "dropbox/collections/c2/book.pdf"
    corpus.palaeographer = ""
    path = bench.install_corpus_prompt(corpus, cfg)
    assert path.read_text(encoding="utf-8") == cfg.palaeographers["default"].prompt_file.read_text(encoding="utf-8")


# --------------------------------------------------------------------------- harvest

def test_harvest_uses_the_corpus_prompt_and_records_its_sha(cfg, monkeypatch):
    corpus = make_corpus(cfg)
    calls = []
    monkeypatch.setattr(testrun, "run_test", _fake_run(calls))
    res = bench.harvest(corpus, cfg, pages=["001"], force=True)
    assert res["written"] == 2
    # the prompt was seeded from the archive, then used by path
    prompt = bench.corpus_prompt_path(corpus)
    doc_prompt = bench.corpus_document_prompt_path(corpus)
    assert prompt is not None and doc_prompt is not None
    assert calls and all(c["palaeographer_file"] == str(prompt) for c in calls)
    assert all(c["prompt"] == str(doc_prompt) for c in calls)
    # the reading header names the corpus prompt and its sha
    text = (corpus.root / "A" / "001.md").read_text(encoding="utf-8")
    sha = bench.corpus_prompt_sha(corpus)
    assert f"Palaeographer prompt: palaeographer.md (sha256 {sha})" in text
    assert "pha palaeographer" not in text


def test_editing_the_archive_prompt_afterwards_does_not_change_the_corpus(cfg, monkeypatch):
    corpus = make_corpus(cfg)
    calls = []
    monkeypatch.setattr(testrun, "run_test", _fake_run(calls))
    bench.harvest(corpus, cfg, pages=["001"], force=True)
    corpus_text = (corpus.root / "palaeographer.md").read_text(encoding="utf-8")

    archive = cfg.palaeographers["default"].prompt_file
    archive.write_text("EDITED ARCHIVE PROMPT\n", encoding="utf-8")
    calls.clear()
    bench.harvest(corpus, cfg, pages=["001"], force=True)
    assert (corpus.root / "palaeographer.md").read_text(encoding="utf-8") == corpus_text
    assert all(c["palaeographer_file"] == str(corpus.root / "palaeographer.md")
               for c in calls)


def test_a_prompt_edit_changes_only_the_benchmark(cfg, monkeypatch):
    corpus = make_corpus(cfg)
    calls = []
    monkeypatch.setattr(testrun, "run_test", _fake_run(calls))
    bench.harvest(corpus, cfg, pages=["001"], force=True)
    archive = cfg.palaeographers["default"].prompt_file
    archive_text = archive.read_text(encoding="utf-8")

    (corpus.root / "palaeographer.md").write_text("TUNED BENCH PROMPT\n", encoding="utf-8")
    bench.harvest(corpus, cfg, pages=["001"], force=True)
    assert archive.read_text(encoding="utf-8") == archive_text, "the archive prompt must not move"
    # the new reading carries the sha of the tuned prompt
    sha = hashlib.sha256(b"TUNED BENCH PROMPT\n").hexdigest()
    assert f"sha256 {sha}" in (corpus.root / "A" / "001.md").read_text(encoding="utf-8")


# --------------------------------------------------------------------------- CLI

def test_cli_bench_prompt_shows_and_installs(cfg, capsys):
    corpus = make_corpus(cfg)
    rc = bench.cmd_prompt(cfg, SimpleNamespace(corpus=str(corpus.root),
                                              from_palaeographer=None, json=True))
    assert rc == 1
    assert "no corpus prompt" in capsys.readouterr().out

    rc = bench.cmd_prompt(cfg, SimpleNamespace(corpus=str(corpus.root),
                                              from_palaeographer="default", json=False))
    assert rc == 0
    assert (corpus.root / "palaeographer.md").is_file()
    capsys.readouterr()

    rc = bench.cmd_prompt(cfg, SimpleNamespace(corpus=str(corpus.root),
                                              from_palaeographer=None, json=True))
    out = json.loads(capsys.readouterr().out)
    assert out["sha256"] == bench.corpus_prompt_sha(corpus)
    assert "palaeographer" in out["text"] or out["text"]


# --------------------------------------------------------------------------- bench serve

def test_bench_serve_shows_the_prompt(cfg):
    corpus = make_corpus(cfg)
    bench.install_corpus_prompt(corpus, cfg)
    bench.install_corpus_document_prompt(corpus, cfg)
    body = benchui.render_corpus(benchui.Workbench(cfg), corpus).decode("utf-8")
    assert "Palaeographer prompt" in body
    assert "palaeographer.md" in body
    assert "document prompt" in body.lower()
    # the textarea carries the prompt text (escaped)
    assert "You are" in body or bench.corpus_prompt_path(corpus).read_text()[:20] in body


def test_bench_serve_prompt_save_writes_only_this_corpus(cfg):
    corpus = make_corpus(cfg)
    bench.install_corpus_prompt(corpus, cfg)
    archive = cfg.palaeographers["default"].prompt_file
    archive_text = archive.read_text(encoding="utf-8")
    server = benchui.make_server(cfg, port=0, quiet=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        wb = server.wb
        rel = str(corpus.root.relative_to(cfg.bench_root))
        data = urllib.parse.urlencode({
            "token": wb.token, "c": rel, "which": "palaeographer",
            "text": "MY BENCH PROMPT\n",
        }).encode()
        req = urllib.request.Request(base + "/prompt", data=data, method="POST")
        body = urllib.request.urlopen(req).read().decode("utf-8")
        assert "saved palaeographer.md" in body
        assert (corpus.root / "palaeographer.md").read_text(encoding="utf-8") == "MY BENCH PROMPT\n"
        assert archive.read_text(encoding="utf-8") == archive_text
    finally:
        server.shutdown()
        server.server_close()


def test_bench_serve_prompt_save_needs_the_form_token(cfg):
    corpus = make_corpus(cfg)
    bench.install_corpus_prompt(corpus, cfg)
    server = benchui.make_server(cfg, port=0, quiet=True)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{port}"
    try:
        rel = str(corpus.root.relative_to(cfg.bench_root))
        data = urllib.parse.urlencode({
            "token": "wrong", "c": rel, "which": "palaeographer", "text": "x",
        }).encode()
        req = urllib.request.Request(base + "/prompt", data=data, method="POST")
        with pytest.raises(urllib.error.HTTPError) as exc:
            urllib.request.urlopen(req)
        assert exc.value.code == 409
    finally:
        server.shutdown()
        server.server_close()


def test_run_test_resolves_a_palaeographer_from_the_corpus_file(cfg):
    """`palaeographer_file=` builds the stage from the corpus copy — its front
    matter (temperature, max_tokens) and body — not from the archive."""
    from personal_historical_archive import testrun

    path = cfg.bench_root / "collections" / "pw" / "palaeographer.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("---\ndescription: tuned\ntemperature: 0.0\nmax_tokens: 1234\n---\n"
                    "MY BENCH PROMPT TEXT\n", encoding="utf-8")
    doc = cfg.data / "dropbox" / "book.pdf"
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_bytes(b"%PDF")
    pal, pal_id, source = testrun._resolve_palaeographer(
        cfg, doc, None, None, "default", None, None,
        palaeographer_file=str(path))
    assert pal.prompt_text.strip() == "MY BENCH PROMPT TEXT"
    assert pal.temperature == 0.0 and pal.max_tokens == 1234
    assert source == str(path)
