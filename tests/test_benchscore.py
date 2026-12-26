"""P4 scoring and P5 export."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from personal_historical_archive import bench, benchexport, benchui

HEADER = """# Benchmark: {page} — Model {r}

Source: book.pdf (pha page 1)
Model: Model {r} via api (model `m-{r}`); pha palaeographer rules, editor pass OFF

## Transcription

```
{body}
```
"""

COMPARISON = """# 001 — Comparative readings (1. Model A · 2. Model B)

Context: two entries.

## Entry-by-entry comparison

```
[1] = all readings: P. Manuel Rodrigues, professo.

[2] 1. P. Juan Correa, Ministro
    2. P. Juan Correa, Praepositus
```

## Key differences on this page

- [2] role differs
"""

GOLD_BODY = """# 001 — Corrected text

Context: two entries.

## Corrected text

```
[1] P. Manuel Rodrigues, professo.
[2] P. Juan Correa, Ministro
```

## Notes

Reviewed.
"""


def make_corpus(cfg, name="c"):
    root = cfg.bench_root / "collections" / name
    root.mkdir(parents=True, exist_ok=True)
    for r in ("A", "B"):
        (root / r).mkdir(exist_ok=True)
    (root / "bench.yaml").write_text(yaml.safe_dump({
        "title": "Test corpus",
        "palaeographer": "rules",
        "document": {"path": ""},
        "readings": [{"dir": "A", "label": "Model A", "model": "m-A"},
                     {"dir": "B", "label": "Model B", "model": "m-B"}],
        "gold": {"reviewer": "Reviewer"},
    }, sort_keys=False), encoding="utf-8")
    (root / "A" / "001.md").write_text(HEADER.format(
        page="001", r="A", body="P. Manuel Rodrigues, professo.\n"
                                "P. Juan Correa, Ministro"), encoding="utf-8")
    (root / "B" / "001.md").write_text(HEADER.format(
        page="001", r="B", body="P. Manuel Rodrigues, professo.\n"
                                "P. Juan Correa, Praepositus"), encoding="utf-8")
    (root / "comparison").mkdir(exist_ok=True)
    (root / "comparison" / "001.md").write_text(COMPARISON, encoding="utf-8")
    return bench.load_corpus(root)


def write_gold(corpus, page="001", status=bench.STATUS_GOLD, hash_=None, body=None):
    meta = {
        "page": page,
        "status": status,
        "reviewed_by": "Reviewer",
        "reviewed_at": "2026-11-14",
        "readings": [r.dir for r in corpus.readers],
        "readings_hash": hash_ if hash_ is not None else corpus.readings_hash(page),
    }
    p = corpus.gold_path(page)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("---\n" + yaml.safe_dump(meta, sort_keys=False) + "---\n\n"
                 + (GOLD_BODY if body is None else body), encoding="utf-8")
    return p


def add_page(corpus, page, gold_entry, body_a, body_b):
    """Add one page with a custom gold entry and readings for A and B."""
    for reader, body in (("A", body_a), ("B", body_b)):
        (corpus.root / reader / f"{page}.md").write_text(
            HEADER.format(page=page, r=reader, body=body), encoding="utf-8")
    body = (f"# {page} — Corrected text\n\n## Corrected text\n\n```\n"
            f"[1] {gold_entry}\n```\n\n## Notes\n\nReviewed.\n")
    return write_gold(corpus, page=page, body=body)


# --------------------------------------------------------------------------- profiles


def test_normalisation_profiles():
    assert bench.norm_diplomatic("P. Gonçalo  DEL Rego") == "p. gonçalo del rego"
    modern = bench.norm_modern("Gonçalo uſque")
    assert modern == "goncalo vsqve"        # diacritics stripped, long-s folded, u→v
    assert "ç" in bench.norm_diplomatic("Gonçalo")
    assert "ç" not in bench.norm_modern("Gonçalo")


def test_cer():
    assert bench.cer("abc def", "abc def", "diplomatic") == 0.0
    assert bench.cer("abc", "abc", "modern") == 0.0
    assert 0 < bench.cer("abcdef", "abcxef", "diplomatic") < 1
    assert bench.cer("", "abc", "diplomatic") is None
    # an insertion is an error, so a long addition can push CER above 1
    assert bench.cer("a", "a" + "b" * 10, "diplomatic") > 1


def test_wer():
    assert bench.wer("alpha beta", "alpha beta") == 0.0
    assert bench.wer("alpha beta", "alpha delta") == 0.5
    assert bench.wer("alpha beta", "alpha beta extra") == 0.5  # insertion
    assert bench.wer("alpha beta", "alpha") == 0.5              # deletion
    assert bench.wer("alpha beta", "") == 1.0
    assert bench.wer("", "anything") is None
    # modern normalisation (case, diacritics, long-s, u/v, punctuation)
    assert bench.wer("Gonçalo uſque", "Goncalo vsqve.") == 0.0


def test_name_tokens():
    names = bench.name_tokens("P. Manuel Rodrigues professo de Coimbra. Do Estado.")
    assert "Manuel" in names and "Rodrigues" in names and "Coimbra" in names
    assert "professo" not in names
    assert "Estado" not in names            # stop list
    assert all(not n.isupper() for n in bench.name_tokens("IESVS TEXTUS"))


# --------------------------------------------------------------------------- page scores


def test_score_page(cfg):
    corpus = make_corpus(cfg)
    write_gold(corpus)
    row = bench.score_page(corpus, "001")
    assert row["scored"] is True
    a = row["readers"]["A"]
    b = row["readers"]["B"]
    assert a["cer_diplomatic"] == 0.0 and a["cer_modern"] == 0.0
    assert a["wer"] == 0.0 and a["word_errors"] == 0
    assert a["word_errors"] is not None and row["gold_words"] > 0
    assert b["cer_diplomatic"] > 0
    assert b["wer"] > 0
    assert a["entry_exact"] == [2, 2]
    assert b["entry_exact"] == [1, 2]
    assert a["names"][1] >= 3
    assert 0 <= a["names"][0] <= a["names"][1]


def test_score_page_excludes_stale_and_pending(cfg):
    corpus = make_corpus(cfg)
    write_gold(corpus)
    # change a reading → the recorded hash no longer matches
    (corpus.root / "A" / "001.md").write_text(HEADER.format(
        page="001", r="A", body="totally different"), encoding="utf-8")
    assert corpus.is_stale("001")
    row = bench.score_page(corpus, "001")
    assert row["scored"] is False and "stale" in row["reason"]

    write_gold(corpus, status=bench.STATUS_PENDING, hash_="")
    row = bench.score_page(corpus, "001")
    assert row["scored"] is False and "pending" in row["reason"]


def test_score_corpus_writes_artefacts_and_caveats(cfg):
    corpus = make_corpus(cfg)
    write_gold(corpus)
    res = bench.score_corpus(corpus, write=True)
    assert res["schema"] == bench.SCORE_VERSION
    assert len(res["pages"]) == 1
    assert "reference" not in res["aggregates"]      # no reference/ built
    assert any("n_pages=1" in c for c in res["caveats"])
    files = corpus.root / "scores"
    assert (files / "results.json").is_file()
    assert (files / "results.csv").is_file()
    loaded = json.loads((files / "results.json").read_text())
    assert loaded["aggregates"]["A"]["pages"] == 1
    assert loaded["aggregates"]["A"]["entry_exact"] == 1.0
    csv_text = (files / "results.csv").read_text()
    assert csv_text.splitlines()[0].startswith("page,reader,cer_diplomatic")
    assert "001,A," in csv_text


def test_score_corpus_pools_cer_over_gold_characters(cfg):
    corpus = make_corpus(cfg)
    write_gold(corpus)
    gold2 = "a" * 60
    add_page(corpus, "002", gold2, gold2, "b" * 120)
    res = bench.score_corpus(corpus, write=True)
    assert len(res["pages"]) == 2
    assert all(not p["nearly_blank"] for p in res["pages"])
    for key in ("A", "B"):
        included = [p for p in res["pages"] if key in p["readers"]]
        errors = sum(p["readers"][key]["char_errors_diplomatic"] for p in included)
        chars = sum(p["gold_chars"]["diplomatic"] for p in included)
        agg = res["aggregates"][key]
        assert agg["char_errors_diplomatic"] == errors
        assert agg["gold_chars_diplomatic"] == chars
        assert agg["cer_diplomatic"] == round(errors / chars, 6)
        word_errors = sum(p["readers"][key]["word_errors"] for p in included)
        gold_words = sum(p["gold_words"] for p in included)
        assert agg["word_errors"] == word_errors
        assert agg["gold_words"] == gold_words
        assert agg["wer"] == round(word_errors / gold_words, 6)
    # It is a pooled rate, not the arithmetic mean of the page rates.
    rates = [p["readers"]["B"]["cer_diplomatic"] for p in res["pages"]]
    assert (res["aggregates"]["B"]["cer_diplomatic"]
            != round(sum(rates) / len(rates), 6))
    csv_text = (corpus.root / "scores" / "results.csv").read_text()
    assert "gold_chars_diplomatic" in csv_text.splitlines()[0]
    assert "char_errors_diplomatic" in csv_text.splitlines()[0]


def test_nearly_blank_page_is_reported_apart(cfg):
    corpus = make_corpus(cfg)
    write_gold(corpus)
    add_page(corpus, "002", "[empty]", "[empty]", "junk " * 50)
    res = bench.score_corpus(corpus, write=True)
    page2 = next(p for p in res["pages"] if p["page"] == "002")
    assert page2["nearly_blank"] is True
    assert page2["gold_chars"]["diplomatic"] < bench.NEARLY_BLANK_MAX_CHARS
    assert res["nearly_blank"]["pages"] == ["002"]
    assert res["nearly_blank"]["threshold_chars"] == bench.NEARLY_BLANK_MAX_CHARS
    assert res["aggregates"]["A"]["pages"] == 1
    assert res["aggregates"]["A"]["cer_diplomatic"] == 0.0
    assert res["nearly_blank"]["aggregates"]["A"]["pages"] == 1
    assert res["nearly_blank"]["aggregates"]["B"]["cer_diplomatic"] > 1
    assert any("nearly blank" in c for c in res["caveats"])

    html_text = benchui.render_corpus(benchui.Workbench(cfg), corpus).decode()
    assert "Nearly blank pages" in html_text and "002" in html_text
    assert "WER" in html_text
    table = benchexport._score_table(res)
    assert "Nearly blank pages" in table and "002" in table
    assert "WER" in table


def test_scores_render_in_the_workbench(cfg):
    corpus = make_corpus(cfg)
    write_gold(corpus)
    bench.score_corpus(corpus, write=True)
    wb = benchui.Workbench(cfg)
    html_text = benchui.render_corpus(wb, corpus).decode()
    assert "Scores" in html_text and "CER dipl." in html_text and "WER" in html_text
    assert "Model A" in html_text or "A" in html_text
    assert "screen for failure" in html_text
    assert "What the scores mean" in html_text
    assert "word error rate" in html_text


def test_cli_score_prints_metric_explanations(cfg, capsys):
    corpus = make_corpus(cfg)
    write_gold(corpus)
    assert bench.cmd_score(
        cfg, SimpleNamespace(corpus=str(corpus.root), dry_run=True, json=False)) == 0
    out = capsys.readouterr().out
    assert "What the scores mean" in out
    assert "character error rate" in out and "word error rate" in out


# --------------------------------------------------------------------------- export


def _export_corpus(cfg, with_image=True, with_gold=True):
    corpus = make_corpus(cfg)
    if with_gold:
        write_gold(corpus)
    if with_image:
        (corpus.root / "images").mkdir()
        (corpus.root / "images" / "001.jpg").write_bytes(b"jpeg-bytes")
    return corpus


def test_export_site(cfg, tmp_path):
    corpus = _export_corpus(cfg)
    out = tmp_path / "site"
    res = benchexport.export_site(corpus, cfg, out=out)
    assert res["pages"] == 1 and res["images"] == 1 and res["scores"] is True
    for name in ("index.html", "style.css", "manifest.json",
                 "pages/001.html", "images/001.jpg",
                 "data/results.json", "data/results.csv"):
        assert (out / name).is_file(), name
    page_html = (out / "pages" / "001.html").read_text()
    assert "P. Manuel Rodrigues, professo." in page_html
    assert "../images/001.jpg" in page_html
    assert "human-corrected" in page_html
    assert str(cfg.data) not in page_html
    index = (out / "index.html").read_text()
    assert "Test corpus" in index and "CER dipl." in index
    assert "What the scores mean" in index and "word error rate" in index
    assert "data/results.json" in index
    assert "What the scores mean" in page_html
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["pages"] == ["001"] and manifest["scores"] is True
    assert str(cfg.data) not in json.dumps(manifest)


def test_export_refuses_nonempty_without_force(cfg, tmp_path):
    corpus = _export_corpus(cfg)
    out = tmp_path / "site"
    out.mkdir()
    (out / "keep.txt").write_text("x")
    with pytest.raises(SystemExit):
        benchexport.export_site(corpus, cfg, out=out)
    assert (out / "keep.txt").exists()
    benchexport.export_site(corpus, cfg, out=out, force=True)
    assert not (out / "keep.txt").exists()
    assert (out / "index.html").is_file()


def test_export_without_gold_labels_machine_merge(cfg, tmp_path):
    corpus = _export_corpus(cfg, with_image=False, with_gold=False)
    # a machine merge exists, no gold
    (corpus.root / "reference").mkdir()
    (corpus.root / "reference" / "001.md").write_text(
        "---\npage: '001'\nstatus: machine-merged\n---\n\n# 001\n\n"
        "## Reference text (variants in slashes)\n\n```\n[1] merge one\n```\n",
        encoding="utf-8")
    res = benchexport.export_site(corpus, cfg, out=tmp_path / "site")
    assert res["scores"] is False
    html_text = (tmp_path / "site" / "pages" / "001.html").read_text()
    assert "Machine merge (not reviewed)" in html_text
    assert "no page has a valid gold" in " ".join(res["warnings"])


def test_export_text_only(cfg, tmp_path):
    corpus = _export_corpus(cfg)
    res = benchexport.export_site(corpus, cfg, out=tmp_path / "site", images=False)
    assert res["images"] == 0
    assert any("text-only" in w for w in res["warnings"])
    assert not any((tmp_path / "site" / "images").iterdir())


def test_export_labels_a_draft_and_never_as_gold(cfg, tmp_path):
    corpus = make_corpus(cfg)
    gold = corpus.gold_path("001")
    gold.parent.mkdir(parents=True, exist_ok=True)
    gold.write_text("---\npage: '001'\nstatus: draft\nreviewed_by: Reviewer\n"
                    "readings_hash: ''\n---\n\n## Corrected text\n\n```\n"
                    "[1] P. Manuel Rodrigues, professo.\n\n[2]\n```\n",
                    encoding="utf-8")
    corpus.comparison_path("001").parent.mkdir(parents=True, exist_ok=True)
    corpus.comparison_path("001").write_text(COMPARISON, encoding="utf-8")
    res = benchexport.export_site(corpus, cfg, out=tmp_path / "site")
    page = (tmp_path / "site" / "pages" / "001.html").read_text()
    assert "Draft (not validated)" in page
    assert "<h2>Gold</h2><pre>" not in page
    assert res["scores"] is False
    st = bench.corpus_status(corpus)
    assert st["gold"] == 0 and st["drafts"] == 1


def test_reference_entry_exact_is_computed_from_its_entries(cfg):
    corpus = make_corpus(cfg)
    write_gold(corpus)
    (corpus.root / "reference").mkdir()
    (corpus.root / "reference" / "001.md").write_text(
        "---\npage: '001'\nstatus: machine-merged\n---\n\n"
        "## Reference text (variants in slashes)\n\n```\n"
        "[1] P. Manuel Rodrigues, professo.\n"
        "[2] P. Juan Correa, Ministro/Praepositus\n```\n", encoding="utf-8")
    row = bench.score_page(corpus, "001")
    ref = row["readers"]["reference"]
    assert ref["entry_exact"] == [2, 2]
    assert ref["cer_diplomatic"] < 0.1
