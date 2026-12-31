"""`apipe install claude` keeps no CLAUDE.md: it migrates the shared ones into AGENTS.md."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import guard_hook, install_claude
from agentic_pipeline.cli import main

ROOT_MD, NESTED, LOCAL = "CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md"
BLOCK = install_claude.rules_block()


@pytest.fixture
def target(tmp_path: Path) -> Path:
    repo = tmp_path / "target"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(install_claude, "build_snapshot", lambda _target: None)
    monkeypatch.setattr(install_claude.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setenv("APIPE_HOME", str(guard_hook.pipeline_root()))


def install(target: Path, *extra: str) -> int:
    return main(["install", "claude", "--repo", str(target), *extra])


def doctor(target: Path) -> int:
    return main(["install", "doctor", "--harness", "claude", "--repo", str(target)])


def commit_manifest(target: Path) -> None:
    proposed = target / ".apipe" / "pipeline.yaml.proposed"
    (target / ".apipe" / "pipeline.yaml").write_text(
        proposed.read_text(encoding="utf-8"), encoding="utf-8")


def put(target: Path, rel: str, text: str | bytes) -> Path:
    path = target / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8") if isinstance(text, str) else text)
    return path


def link(path: Path, to: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.symlink_to(to)
    except OSError:
        pytest.skip("no symlinks here")


def snapshot(target: Path) -> dict[str, object]:
    return {p.relative_to(target).as_posix():
            os.readlink(p) if p.is_symlink() else p.read_bytes()
            for p in target.rglob("*")
            if (p.is_symlink() or p.is_file()) and ".git" not in p.relative_to(target).parts}


def clean(target: Path, capsys) -> None:
    commit_manifest(target)
    capsys.readouterr()
    assert doctor(target) == 0, capsys.readouterr().out


def no_claude_md(target: Path) -> bool:
    return not os.path.lexists(target / ROOT_MD) and not os.path.lexists(target / NESTED)


# --- nothing to lose ------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "@AGENTS.md\n", "@AGENTS.md\r\n", "\ufeff@./AGENTS.md\n", "", BLOCK, f"@AGENTS.md\n\n{BLOCK}",
    "<!-- apipe:agents-import BEGIN -->\n@AGENTS.md\n<!-- apipe:agents-import END -->\n",
], ids=["import", "crlf", "bom", "empty", "old-block", "both", "docs-agents-block"])
def test_a_claude_md_with_nothing_of_its_own_is_removed_without_force(target, capsys, text):
    put(target, ROOT_MD, text)
    assert install(target) == 0
    assert "removed CLAUDE.md (migrated to AGENTS.md" in capsys.readouterr().out
    assert no_claude_md(target)
    assert (target / "AGENTS.md").read_text(encoding="utf-8") == BLOCK
    clean(target, capsys)


def test_an_upgrade_of_a_target_installed_by_main(target, capsys):
    assert install(target) == 0
    put(target, ROOT_MD, "@AGENTS.md\n")  # what main wrote
    agents = (target / "AGENTS.md").read_bytes()
    commit_manifest(target)
    capsys.readouterr()
    assert doctor(target) == 1
    assert "CLAUDE.md: Claude Code reads AGENTS.md itself; run" in capsys.readouterr().out
    assert install(target) == 0
    assert no_claude_md(target) and (target / "AGENTS.md").read_bytes() == agents
    clean(target, capsys)
    before = snapshot(target)
    assert install(target) == 0  # a second install is a no-op
    assert snapshot(target) == before


# --- content of the shared files ------------------------------------------------------

def test_a_nested_claude_md_conflicts_then_force_moves_it(target, capsys):
    put(target, ROOT_MD, "root text\n")
    put(target, NESTED, f"nested text\n@~/mine.md\n\n{BLOCK}")
    before = snapshot(target)
    assert install(target) == 1
    err = capsys.readouterr().err
    assert "CLAUDE.md: holds content; --force moves it into AGENTS.md" in err
    assert ".claude/CLAUDE.md: does not import AGENTS.md" in err
    assert snapshot(target) == before
    assert install(target, "--force") == 0
    out = capsys.readouterr().out
    assert "removed .claude/CLAUDE.md (its content moved into AGENTS.md)" in out
    assert no_claude_md(target)
    assert (target / "AGENTS.md").read_text(encoding="utf-8") == (
        f"root text\n\nnested text\n@~/mine.md\n\n{BLOCK}")
    clean(target, capsys)


@pytest.mark.parametrize("text", [BLOCK, ""], ids=["old-block", "empty"])
def test_a_nested_claude_md_without_text_still_needs_force(target, text):
    put(target, NESTED, text)
    assert install(target) == 1
    assert (target / NESTED).exists()
    assert install(target, "--force") == 0
    assert no_claude_md(target)


@pytest.mark.parametrize("extra", [(), ("--force",)], ids=["plain", "force"])
def test_a_nested_claude_md_with_relative_imports_is_never_moved(target, capsys, extra):
    put(target, ROOT_MD, "@AGENTS.md\n")
    put(target, NESTED, "rules in @rules/a.md and @../docs/b.md\n")
    before = snapshot(target)
    assert install(target, *extra) == 1
    err = capsys.readouterr().err
    assert "@rules/a.md, @../docs/b.md" in err and "nothing was written" in err
    assert snapshot(target) == before


def test_a_nested_claude_md_that_imports_agents_md_is_left_alone(target, capsys):
    mine = put(target, NESTED, "more\n@../AGENTS.md\n@rules/a.md\n")
    assert install(target, "--force") == 0
    assert mine.read_bytes() == b"more\n@../AGENTS.md\n@rules/a.md\n"
    clean(target, capsys)


# --- CLAUDE.local.md ------------------------------------------------------------------

@pytest.mark.parametrize("extra", [(), ("--force",), ("--dry-run",)],
                         ids=["plain", "force", "dry-run"])
def test_a_local_file_is_only_warned_about(target, capsys, extra):
    mine = put(target, LOCAL, "private-words\n")
    put(target, ROOT_MD, "@AGENTS.md\n")
    assert install(target, *extra) == 0
    out, err = capsys.readouterr()
    assert "warning: CLAUDE.local.md does not import AGENTS.md" in err and "`@AGENTS.md`" in err
    assert "private-words" not in out + err
    assert mine.read_bytes() == b"private-words\n"
    agents = target / "AGENTS.md"
    assert not agents.exists() or "private-words" not in agents.read_text(encoding="utf-8")


def test_doctor_on_the_local_file(target, capsys):
    mine = put(target, LOCAL, "mine\n")
    assert install(target) == 0
    commit_manifest(target)
    capsys.readouterr()
    assert doctor(target) == 1
    assert "CLAUDE.local.md: hides AGENTS.md; add `@AGENTS.md` to it" in capsys.readouterr().out
    mine.write_text("mine\n@AGENTS.md\n", encoding="utf-8")
    assert install(target) == 0
    assert "warning: CLAUDE.local.md" not in capsys.readouterr().err
    clean(target, capsys)


def test_doctor_on_a_nested_file(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    mine = put(target, NESTED, "mine\n")
    capsys.readouterr()
    assert doctor(target) == 1
    assert ".claude/CLAUDE.md: hides AGENTS.md; add `@../AGENTS.md`" in capsys.readouterr().out
    mine.write_text("@../AGENTS.md\n", encoding="utf-8")
    assert doctor(target) == 0, capsys.readouterr().out


# --- order, safety and links ----------------------------------------------------------

def test_a_failing_agents_md_write_removes_nothing(target, capsys, monkeypatch):
    put(target, ROOT_MD, "root text\n")
    real = install_claude.atomic_write

    def fail(path, data, **kw):
        if path.name == "AGENTS.md":
            raise PermissionError(13, "Permission denied", str(path))
        real(path, data, **kw)

    monkeypatch.setattr(install_claude, "atomic_write", fail)
    assert install(target, "--force") == 2
    assert "AGENTS.md may be incomplete" in capsys.readouterr().err
    assert (target / ROOT_MD).read_bytes() == b"root text\n"
    assert not (target / "AGENTS.md").exists()


def test_a_failing_removal_is_reported_and_a_rerun_moves_nothing_twice(target, capsys,
                                                                      monkeypatch):
    put(target, ROOT_MD, "root text\n")
    put(target, NESTED, "nested text\n")
    real = Path.unlink
    stuck = target.resolve() / NESTED

    def fail(path, *a, **kw):
        if path == stuck:
            raise PermissionError(13, "Permission denied", str(path))
        real(path, *a, **kw)

    monkeypatch.setattr(Path, "unlink", fail)
    assert install(target, "--force") == 2
    err = capsys.readouterr().err
    assert "AGENTS.md" in err.split("already written: ", 1)[1]
    assert "removed: CLAUDE.md; .claude/CLAUDE.md was not removed" in err
    assert stuck.read_bytes() == b"nested text\n"
    monkeypatch.setattr(Path, "unlink", real)
    assert install(target, "--force") == 0
    text = (target / "AGENTS.md").read_text(encoding="utf-8")
    assert text.count("root text") == 1 and text.count("nested text") == 1
    assert no_claude_md(target)


@pytest.mark.parametrize("changed", [ROOT_MD, "AGENTS.md"])
def test_a_file_changed_between_plan_and_removal_is_kept(target, capsys, monkeypatch, changed):
    put(target, ROOT_MD, "root text\n")
    real = install_claude._remove_migrated

    def edit_first(where, *args):
        with open(where / changed, "ab") as fh:
            fh.write(b"new words\n")
        return real(where, *args)

    monkeypatch.setattr(install_claude, "_remove_migrated", edit_first)
    assert install(target, "--force") == 1
    assert "warning: kept CLAUDE.md" in capsys.readouterr().err
    assert (target / ROOT_MD).read_bytes().startswith(b"root text\n")


@pytest.mark.parametrize("rel,to,agents", [
    (ROOT_MD, "AGENTS.md", "mine\n"),
    (ROOT_MD, "AGENTS.md", None),  # dangling until the install writes AGENTS.md
    (ROOT_MD, NESTED, "mine\n"),
    (NESTED, "../CLAUDE.md", "mine\n"),
], ids=["to-agents", "to-absent-agents", "to-nested", "nested-to-root"])
def test_a_link_that_is_a_second_name_is_only_unlinked(target, capsys, rel, to, agents):
    if agents:
        put(target, "AGENTS.md", agents)
    if to == NESTED:
        put(target, NESTED, "x\n@../AGENTS.md\n")
    if rel == NESTED:
        put(target, ROOT_MD, "root text\n")
    link(target / rel, to)
    assert install(target, *(("--force",) if rel == NESTED else ())) == 0
    assert not os.path.lexists(target / rel)
    text = (target / "AGENTS.md").read_text(encoding="utf-8")
    assert text.endswith(BLOCK) and text.count("root text") == (rel == NESTED)
    if to == NESTED:
        assert (target / NESTED).read_bytes() == b"x\n@../AGENTS.md\n"
    clean(target, capsys)


def test_a_nested_link_to_agents_md_is_left_alone(target, capsys):
    put(target, "AGENTS.md", "mine\n")
    link(target / NESTED, "../AGENTS.md")
    assert install(target) == 0
    assert (target / NESTED).is_symlink()
    clean(target, capsys)


def test_a_link_to_the_local_file_moves_nothing_of_it(target):
    mine = put(target, LOCAL, "private-words\n")
    link(target / ROOT_MD, LOCAL)
    assert install(target, "--force") == 0
    assert not os.path.lexists(target / ROOT_MD)
    assert mine.read_bytes() == b"private-words\n"
    assert "private-words" not in (target / "AGENTS.md").read_text(encoding="utf-8")


def test_a_link_to_another_file_moves_its_text_and_keeps_that_file(target):
    doc = put(target, "docs/rules.md", "doc rules\n")
    link(target / ROOT_MD, "docs/rules.md")
    assert install(target) == 1
    assert install(target, "--force") == 0
    assert not os.path.lexists(target / ROOT_MD) and doc.read_bytes() == b"doc rules\n"
    assert (target / "AGENTS.md").read_text(encoding="utf-8").startswith("doc rules\n")


@pytest.mark.parametrize("extra", [(), ("--force",), ("--dry-run",)],
                         ids=["plain", "force", "dry-run"])
@pytest.mark.parametrize("to,via", [
    (ROOT_MD, None), (NESTED, None), ("alias.md", ROOT_MD)], ids=["root", "nested", "chain"])
def test_agents_md_as_a_link_to_a_claude_md_is_refused(target, capsys, to, via, extra):
    if via:
        put(target, "text.md", "the only text\n")
        link(target / via, "text.md")
        link(target / to, via)
    else:
        put(target, to, "the only text\n")
    link(target / "AGENTS.md", to)
    before = snapshot(target)
    assert install(target, *extra) == 2
    assert "AGENTS.md is a link to a CLAUDE.md" in capsys.readouterr().err
    assert snapshot(target) == before


@pytest.mark.parametrize("rel", [ROOT_MD, NESTED, "AGENTS.md", ".claude"])
def test_what_resolves_outside_the_repository_is_refused(target, tmp_path, capsys, rel):
    away = tmp_path / "away"
    away.mkdir()
    if rel == ".claude":
        put(away, "CLAUDE.md", "shared\n")
        link(target / rel, str(away))
    else:
        put(away, "file.md", "shared\n")
        link(target / rel, str(away / "file.md"))
        if rel == "AGENTS.md":
            put(target, ROOT_MD, "@AGENTS.md\n")
    before, outside = snapshot(target), snapshot(away)
    assert install(target, "--force") == 2
    assert "resolves outside the repository" in capsys.readouterr().err
    assert snapshot(target) == before and snapshot(away) == outside


def test_a_dry_run_says_what_it_would_remove_and_changes_nothing(target, capsys):
    put(target, ROOT_MD, "root text\n")
    put(target, NESTED, "nested text\n")
    before = snapshot(target)
    assert install(target, "--force", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "would remove CLAUDE.md" in out and "would remove .claude/CLAUDE.md" in out
    assert snapshot(target) == before


@pytest.mark.parametrize("to", ["gone.md", ROOT_MD], ids=["dangling", "loop"])
def test_a_claude_md_link_that_leads_nowhere_stays(target, capsys, to):
    link(target / ROOT_MD, to)
    before = snapshot(target)
    assert install(target, "--force") == 2
    assert ROOT_MD in capsys.readouterr().err
    assert snapshot(target) == before


# --- unreadable -----------------------------------------------------------------------

@pytest.mark.parametrize("name", [ROOT_MD, NESTED, LOCAL])
@pytest.mark.parametrize("bad", ["not-utf8", "a-directory"])
def test_an_unreadable_file_exits_2_and_removes_nothing(target, capsys, name, bad):
    if name != ROOT_MD:
        put(target, ROOT_MD, "@AGENTS.md\n")
    if bad == "not-utf8":
        put(target, name, b"\xff\xfe")
    else:
        (target / name).mkdir(parents=True)
    before = snapshot(target)
    assert install(target, "--force") == 2
    assert name in capsys.readouterr().err
    assert doctor(target) == 2
    assert name in capsys.readouterr().err
    assert snapshot(target) == before
