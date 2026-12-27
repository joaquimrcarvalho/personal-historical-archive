"""The archive's owner/agent docs (README.md, AGENTS.md, PIPELINE.md) must stay
current with the installed pha version: seeded at init-archive time, then
refreshed into an existing dedicated archive on every run — without clobbering a
user's edits, and without touching the project checkout's own docs.
"""

from __future__ import annotations

import re
from pathlib import Path

from personal_historical_archive import archive_init as ai
from personal_historical_archive.config import Config


def _stamped_current(doc: str, project_root=None) -> str:
    return ai._stamp(getattr(ai, doc))


def test_archive_docs_tell_agents_the_user_is_a_historian():
    """The archive-facing docs carry the communication rule: inside an archive
    the person is a historian, not a programmer, and any extra permission is
    asked for in plain language first."""
    for doc in (ai.ARCHIVE_AGENTS_MD, ai.ARCHIVE_README_MD):
        assert "not a programmer" in doc, "archive docs must name the audience"
    agents = ai.ARCHIVE_AGENTS_MD
    # the escalation rule, phrased plainly (what / why / what changes / narrowest)
    assert "more rights" in agents
    assert "what will change" in agents
    assert "narrowest permission" in agents


def test_archive_agents_md_carries_the_ocr_install_advice():
    """The OCR engines are installed BY the agent running in the archive, so
    the Python-package-first LiteParse advice lives in the archive README.md
    (not in the historian-facing guide)."""
    readme = ai.ARCHIVE_README_MD
    assert "pip install liteparse" in readme
    assert "frequently fails on Windows" in readme
    assert "do NOT give up" in readme


def test_init_archive_stamps_the_docs(tmp_path):
    p = tmp_path / "arc"
    ai.init_archive(p)
    for name in ("README.md", "AGENTS.md", "PIPELINE.md"):
        text = (p / name).read_text(encoding="utf-8")
        assert text.startswith(ai._DOC_MARKER), f"{name} missing template marker"
        body, recorded = ai._split_marker(text)
        assert body is not None and ai._sha256(body) == recorded


def test_init_archive_seeds_the_pipeline_explanation(tmp_path):
    """`PIPELINE.md` is what a historian is pointed at when they ask how pha
    works, and what an agent is told to read; in a checkout it is the repo-root
    file, byte for byte."""
    p = tmp_path / "arc"
    ai.init_archive(p)
    seeded = (p / "PIPELINE.md").read_text(encoding="utf-8")
    body, _ = ai._split_marker(seeded)
    canonical = Path(__file__).resolve().parents[1] / "PIPELINE.md"
    assert canonical.is_file()
    assert body == canonical.read_text(encoding="utf-8")


def test_the_archive_docs_point_at_the_pipeline_explanation():
    """Both docs an agent reads first must send owner and agent to PIPELINE.md
    when the question is 'explain how this works'."""
    assert "PIPELINE.md" in ai.ARCHIVE_AGENTS_MD
    assert "PIPELINE.md" in ai.ARCHIVE_README_MD
    assert "explain how" in ai.ARCHIVE_AGENTS_MD.lower()


def test_archive_agents_md_does_not_sign_for_the_owner():
    """The standard file speaks for any archive owner, so it names no person.
    The checkout's own contract keeps the GitHub signature rule."""
    agents = ai.ARCHIVE_AGENTS_MD
    assert "on behalf of Joaquim Carvalho" not in agents
    assert "DeepSeek V4-1017" not in agents


def test_archive_agents_md_opens_with_the_answer_rules():
    """The viewer link is the first rule, before anything about the archive."""
    first_section = ai.ARCHIVE_AGENTS_MD.split("\n## 2.", 1)[0]
    assert "viewer link" in first_section
    assert "pha cite" in first_section
    assert "http://127.0.0.1:8765/doc/" in first_section


def test_archive_agents_md_names_archive_rules_and_refresh_leaves_it_alone(tmp_path):
    """Owner rules live in ARCHIVE-RULES.md: the standard file sends the agent
    there, init-archive does not create it, and a refresh never touches it."""
    assert "ARCHIVE-RULES.md" in ai.ARCHIVE_AGENTS_MD
    assert "wins over this file" in ai.ARCHIVE_AGENTS_MD
    p = tmp_path / "arc"
    ai.init_archive(p)
    assert not (p / "ARCHIVE-RULES.md").exists()
    rules = p / "ARCHIVE-RULES.md"
    content = "# Rules for this archive\n\nDo not scan without a clear yes.\n"
    rules.write_text(content, encoding="utf-8")
    ai.refresh_archive_agent_docs(p)
    assert rules.read_text(encoding="utf-8") == content


def _pha_commands(text: str) -> set[str]:
    """Every `pha <command>` written as inline code or as a fenced-block line."""
    found: set[str] = set()
    in_fence = False
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            m = re.match(r"(?:\$\s+)?pha\s+([a-z][a-z0-9_-]*)", stripped)
            if m:
                found.add(m.group(1))
        for span in re.findall(r"`([^`\n]+)`", line):
            m = re.match(r"pha\s+([a-z][a-z0-9_-]*)", span.strip())
            if m:
                found.add(m.group(1))
    return found


def test_every_pha_command_in_archive_docs_and_skills_exists():
    """No shipped instruction may name a subcommand pha does not have
    (the old template named the non-existent `pha documents`)."""
    cli = (Path(__file__).resolve().parents[1] /
           "src" / "personal_historical_archive" / "cli.py").read_text(encoding="utf-8")
    real = set(re.findall(r'sub\.add_parser\(\s*"([a-z0-9_-]+)"', cli))
    texts = [ai.ARCHIVE_AGENTS_MD, ai.ARCHIVE_README_MD]
    texts += [p.read_text(encoding="utf-8")
              for p in sorted((Path(__file__).resolve().parents[1] / "skills").glob("*/SKILL.md"))]
    unknown = {cmd for text in texts for cmd in _pha_commands(text)} - real
    assert not unknown, f"archive docs name non-existent pha commands: {sorted(unknown)}"


def test_standard_agents_md_lists_every_bundled_skill():
    """Every skill shipped in skills/ has a row in the 'Which skill to read' table."""
    section = ai.ARCHIVE_AGENTS_MD.split("## 5. Which skill to read", 1)[1]
    section = section.split("## 6.", 1)[0]
    root = Path(__file__).resolve().parents[1]
    for skill_dir in sorted(p for p in (root / "skills").iterdir() if p.is_dir()):
        assert f"`{skill_dir.name}`" in section, f"skill {skill_dir.name} missing from the table"


def test_standard_agents_md_says_where_housekeeping_material_goes():
    """Scratch, derived files and durable material have explicit homes."""
    agents = ai.ARCHIVE_AGENTS_MD
    assert "## 7. Housekeeping: what belongs where" in agents
    assert ".pha/tmp/<session>/" in agents
    assert ".pha/scripts/" in agents
    assert ".pha/derived/" in agents
    assert "notes/research/" in agents and "notes/attachments/" in agents
    assert "Before deleting any hidden directory" in agents


def test_repo_contract_documents_the_same_signature():
    """The checkout's always-loaded AGENTS.md carries the same rule as the
    archive template, and the release runbook points at it."""
    root = Path(__file__).resolve().parents[1]
    contract = (root / "AGENTS.md").read_text(encoding="utf-8")
    releasing = (root / "RELEASING.md").read_text(encoding="utf-8")
    assert "on behalf of Joaquim Carvalho" in contract
    assert f"({ai.PHA_GITHUB})" in contract
    assert "DeepSeek V4-1017" in contract
    assert "signature line" in releasing


def test_pyproject_ships_the_pipeline_doc_in_the_wheel():
    """A built install has no repo root to read, so the wheel must carry
    PIPELINE.md under the package — archive_init.pipeline_doc_template reads it
    there via importlib.resources (the sidecar-schema pattern)."""
    import tomllib

    root = Path(__file__).resolve().parents[1]
    cfg = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    force = cfg["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert force.get("PIPELINE.md") == "personal_historical_archive/PIPELINE.md"


def test_refresh_pristine_archive_is_a_noop(tmp_path):
    p = tmp_path / "arc"
    ai.init_archive(p)
    res = ai.refresh_archive_agent_docs(p)
    assert res == [("README.md", "kept"), ("AGENTS.md", "kept"),
                   ("PIPELINE.md", "kept")]


def test_refresh_creates_missing_docs(tmp_path):
    p = tmp_path / "arc"
    p.mkdir()
    res = ai.refresh_archive_agent_docs(p)
    assert res == [("README.md", "created"), ("AGENTS.md", "created"),
                   ("PIPELINE.md", "created")]
    assert (p / "README.md").exists() and (p / "AGENTS.md").exists()
    assert (p / "PIPELINE.md").exists()


def test_refresh_migrates_legacy_unmarked_doc(tmp_path):
    """An archive created by an older pha (docs written WITHOUT the marker) is
    still refreshed, because the file begins like the template."""
    p = tmp_path / "arc"
    ai.init_archive(p)
    # strip the marker -> simulate an old generation
    for name, tmpl in (("README.md", ai.ARCHIVE_README_MD),
                       ("AGENTS.md", ai.ARCHIVE_AGENTS_MD)):
        (p / name).write_text(tmpl, encoding="utf-8")
    res = ai.refresh_archive_agent_docs(p)
    assert res == [("README.md", "updated"), ("AGENTS.md", "updated"),
                   ("PIPELINE.md", "kept")]
    # now current -> subsequent reflections no-op
    assert ai.refresh_archive_agent_docs(p) == [
        ("README.md", "kept"), ("AGENTS.md", "kept"), ("PIPELINE.md", "kept")]


def test_refresh_preserves_user_edited_doc(tmp_path):
    """A doc that carries the marker but no longer matches the recorded hash
    (i.e. a human edited it) is left untouched."""
    p = tmp_path / "arc"
    ai.init_archive(p)
    custom = (ai._DOC_MARKER + "deadbeef" + ai._DOC_MARKER_END +
              "\n\n# My own AGENTS\ncustom\n")
    (p / "AGENTS.md").write_text(custom, encoding="utf-8")
    res = ai.refresh_archive_agent_docs(p)
    assert ("AGENTS.md", "kept") in res
    assert (p / "AGENTS.md").read_text(encoding="utf-8") == custom


def test_refresh_preserves_user_replaced_doc(tmp_path):
    """A doc with no marker and a different opening line is a user replacement."""
    p = tmp_path / "arc"
    ai.init_archive(p)
    (p / "AGENTS.md").write_text("# My own conventions\nstuff\n", encoding="utf-8")
    res = ai.refresh_archive_agent_docs(p)
    assert ("AGENTS.md", "kept") in res
    assert (p / "AGENTS.md").read_text(encoding="utf-8") == "# My own conventions\nstuff\n"


def test_ensure_dirs_refreshes_dedicated_archive_but_not_project_root(tmp_path):
    """ensure_dirs refreshes the docs in a real (dedicated) archive, but never
    creates/overwrites README.md / AGENTS.md at the project root in the legacy
    archive_dir == project-dir layout."""
    root = tmp_path / "proj"
    root.mkdir()
    arc = tmp_path / "arc"
    (root / "config.yaml").write_text(f"paths:\n  archive_dir: {arc}\n")
    cfg = Config.load(root)
    cfg.ensure_dirs()
    # dedicated archive got its agent docs seeded
    assert (arc / "README.md").exists() and (arc / "AGENTS.md").exists()
    # project-checkout docs are NOT auto-created (it may carry its own)
    assert not (root / "AGENTS.md").exists()
    assert not (root / "README.md").exists()

    # simulate an older pha's archive doc, then a later run refreshes it
    (arc / "AGENTS.md").write_text(ai.ARCHIVE_AGENTS_MD, encoding="utf-8")
    cfg.ensure_dirs()
    text = (arc / "AGENTS.md").read_text(encoding="utf-8")
    assert text.startswith(ai._DOC_MARKER), "ensure_dirs should re-stamp a legacy doc"


def test_ensure_dirs_leaves_project_root_docs_in_place(tmp_path):
    """When archive_dir == project dir (the legacy single-dropbox layout), the
    repo's own README.md/AGENTS.md must never be replaced by the archive ones."""
    root = tmp_path / "proj"
    root.mkdir()
    (root / "config.yaml").write_text("paths:\n  archive_dir: .\n")
    cfg = Config.load(root)
    sentinel = "# my project's hand-written AGENTS"
    (root / "AGENTS.md").write_text(sentinel, encoding="utf-8")
    cfg.ensure_dirs()
    assert (root / "AGENTS.md").read_text(encoding="utf-8") == sentinel
