"""Tests for pha init-archive (creating a new self-contained archive)."""

from __future__ import annotations

import pytest

from personal_historical_archive.archive_init import init_archive
from personal_historical_archive.config import builtin_samples


def test_init_archive_creates_structure(tmp_path):
    p = tmp_path / "newarc"
    out = init_archive(p)
    assert out == p.resolve()
    for sub in ("dropbox/documents", "dropbox/collections", "library",
                "renders", "notes", "models", "palaeographers", "editors", "encoders",
                "skills"):
        assert (p / sub).is_dir(), f"missing {sub}"
    # notes folder carries the Obsidian-compatible human/agent instructions
    notes_readme = (p / "notes" / "README.md").read_text(encoding="utf-8")
    for marker in ("Obsidian", "[[wikilinks]]", "Malaca", "[^1]"):
        assert marker in notes_readme, f"notes/README.md missing {marker!r}"
    # zero-config defaults seeded
    assert (p / "palaeographers" / "default.md").exists()
    assert (p / "editors" / "default.md").exists()
    assert (p / "encoders" / "default.md").exists()
    # the builtin samples ship into a fresh archive too (never loaded: '_')
    for sub, fname, _content in builtin_samples():
        assert (p / sub / fname).exists(), f"missing builtin sample {sub}/{fname}"
    # agent guidance + gitignore
    agents = (p / "AGENTS.md").read_text(encoding="utf-8")
    assert "pha" in agents and "github.com" in agents
    readme = (p / "README.md").read_text(encoding="utf-8")
    assert "pha" in readme and "github.com" in readme
    # the archive README carries the install steps; both first-read files point
    # at this archive's path setting
    assert "uv tool install --editable" in readme
    for text in (agents, readme):
        assert "pha set archive-dir" in text
    # both must guide an agent to re-run ONE document/collection without
    # needing the source: find the path, target it, and force the pass.
    for text in (agents, readme):
        assert "--path" in text, "must document targeting one doc/collection"
        assert "reprocess" in text, "must warn that unchanged docs are skipped without --reprocess"
        assert "pha page" in text, "must show how to read a page to verify"
        assert "pha test" in text, "must show the config dry-run command"
    # both must direct agents to the archive's OWN skills folder (the agent may
    # have no access to the pha source repository)
    for text in (agents, readme):
        assert "skills/" in text, "must point agents at the archive's skills folder"
        assert "SKILL.md" in text, "must name the skill file to read"
    gitignore = (p / ".gitignore").read_text(encoding="utf-8")
    assert "archive.db" in gitignore
    assert "renders/" in gitignore
    # user-facing data (dropbox/, library/, palaeographers/...) is KEPT: there
    # must be no ignore rule for them (only comments may mention them)
    rules = [l for l in gitignore.splitlines()
             if l.strip() and not l.strip().startswith("#")]
    for kept in ("dropbox", "library", "palaeographers", "editors", "encoders"):
        assert not any(r.startswith(kept) for r in rules), f"ignored {kept}"


def test_init_archive_existing_empty_ok(tmp_path):
    p = tmp_path / "empty"
    p.mkdir()
    assert init_archive(p) == p.resolve()


def test_init_archive_nonempty_fails(tmp_path):
    p = tmp_path / "occupied"
    p.mkdir()
    (p / "file.txt").write_text("x")
    with pytest.raises(FileExistsError):
        init_archive(p)


def test_init_archive_existing_file_fails(tmp_path):
    p = tmp_path / "afile"
    p.write_text("x")
    with pytest.raises(NotADirectoryError):
        init_archive(p)
