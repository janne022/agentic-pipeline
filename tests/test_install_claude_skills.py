"""`apipe install claude` delivers the first-party skills its roles and `apipe run` need (#335)."""

from __future__ import annotations

import importlib.util
import re
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import agent_roles, guard_hook, install_claude, testing_contracts
from agentic_pipeline.cli import main

REPO = Path(__file__).resolve().parents[1]
SKILL = ".claude/skills/testing-unit/SKILL.md"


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


def with_manifest(target: Path) -> None:
    assert install(target) == 0
    proposed = target / ".apipe" / "pipeline.yaml.proposed"
    (target / ".apipe" / "pipeline.yaml").write_text(
        proposed.read_text(encoding="utf-8"), encoding="utf-8")


def snapshot(target: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in target.rglob("*") if p.is_file() and ".git" not in p.parts}


def _kanban_only() -> frozenset[str]:
    spec = importlib.util.spec_from_file_location(
        "sync_claude_skills", REPO / "scripts" / "sync_claude_skills.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.KANBAN_ONLY


def _all_skills() -> set[str]:
    return {p.parent.name for p in (REPO / "skills").glob("*/SKILL.md")}


def _vendored() -> set[str]:
    return {p.parent.name for p in (REPO / "skills").glob("*/VENDORED.md")}


def _skills_named_by_roles() -> set[str]:
    """Skill folder names a rendered role writes as `name`, `/name ...` or skills/name."""
    text = "\n".join(agent_roles.render_all(optional=True).values())
    named = re.findall(r"`/?([a-z0-9-]+)[` ]|skills/([a-z0-9-]+)", text)
    return {a or b for a, b in named} & _all_skills()


def test_the_list_is_every_first_party_skill_that_is_not_kanban_only():
    """A new skills/ folder must be added to the reviewed list (or be Kanban-only/vendored)."""
    expected = _all_skills() - _vendored() - _kanban_only()
    assert set(install_claude.FIRST_PARTY_SKILLS) == expected
    assert list(install_claude.FIRST_PARTY_SKILLS) == sorted(expected)


def test_the_run_strategy_skills_are_in_the_list():
    need = {f"testing-{layer}" for layer in ("foundations", *testing_contracts.LAYERS)}
    assert need <= set(install_claude.FIRST_PARTY_SKILLS)


def test_skills_named_by_roles_and_the_run_exist_after_install(target):
    assert install(target) == 0
    named = _skills_named_by_roles()
    assert not named & _kanban_only(), "a role refers to a Kanban-only skill, which is never installed"
    need = named - _vendored()
    need |= {f"testing-{layer}" for layer in ("foundations", *testing_contracts.LAYERS)}
    need.add("pipeline-init")
    for name in sorted(need):
        assert (target / ".claude" / "skills" / name / "SKILL.md").is_file(), name
    assert (target / ".claude/skills/pipeline-init/references/graph.md").is_file()
    for name in _kanban_only() | _vendored():
        assert not (target / ".claude" / "skills" / name).exists(), name


def test_vendored_skills_named_by_roles_arrive_with_the_design_flag(target):
    named = _skills_named_by_roles() & _vendored()
    assert {"emil-design-eng", "animate", "impeccable"} <= named
    assert install(target, "--design") == 0
    for name in sorted(named):
        assert (target / ".claude" / "skills" / name / "SKILL.md").is_file(), name


def test_second_install_changes_nothing(target, capsys):
    assert install(target) == 0
    before = snapshot(target)
    capsys.readouterr()
    assert install(target) == 0
    assert "unchanged first-party skills" in capsys.readouterr().out
    assert snapshot(target) == before


def test_user_edited_skill_is_not_overwritten_without_force(target, capsys):
    assert install(target) == 0
    mine = b"my own testing-unit rules\n"
    (target / SKILL).write_bytes(mine)
    (target / ".claude/skills/doc-index/SKILL.md").unlink()
    capsys.readouterr()
    assert install(target) == 1
    assert f"conflict: {SKILL} differs" in capsys.readouterr().err
    assert (target / SKILL).read_bytes() == mine
    assert not (target / ".claude/skills/doc-index/SKILL.md").exists()
    assert install(target, "--force") == 0
    assert (target / SKILL).read_bytes() != mine
    assert (target / ".claude/skills/doc-index/SKILL.md").is_file()


def test_dry_run_names_the_skills_and_writes_none(target, capsys):
    assert install(target, "--dry-run") == 0
    assert "would write first-party skills" in capsys.readouterr().out
    assert not (target / ".claude" / "skills").exists()


def test_doctor_reports_a_removed_skill_and_is_clean_after_reinstall(target, capsys):
    with_manifest(target)
    assert doctor(target) == 0
    (target / SKILL).unlink()
    capsys.readouterr()
    assert doctor(target) == 1
    out = capsys.readouterr().out
    assert f"skill file missing: {SKILL}; run `apipe install claude --repo " in out
    assert install(target) == 0
    assert doctor(target) == 0


def test_doctor_reports_a_drifted_skill_with_the_force_command(target, capsys):
    with_manifest(target)
    (target / SKILL).write_text("drifted\n", encoding="utf-8")
    capsys.readouterr()
    assert doctor(target) == 1
    out = capsys.readouterr().out
    assert f"skill file differs: {SKILL}; run `apipe install claude --force --repo " in out
    assert install(target, "--force") == 0
    assert doctor(target) == 0


def test_crlf_skill_copies_are_not_drift(target, capsys):
    with_manifest(target)
    for path in (target / ".claude" / "skills").rglob("*.md"):
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert doctor(target) == 0
    capsys.readouterr()
    assert install(target) == 0
    assert "unchanged first-party skills" in capsys.readouterr().out


def test_crlf_station_checkout_installs_lf(target, tmp_path):
    root = tmp_path / "station"
    for name in install_claude.FIRST_PARTY_SKILLS:
        path = root / ".claude" / "skills" / name / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"a\r\nb\r\n")
    files = install_claude.skill_files(root)
    assert files[SKILL] == (b"a\nb\n", True)


def test_a_missing_skill_source_fails_the_install_and_writes_nothing(target, monkeypatch, capsys):
    monkeypatch.setattr(install_claude, "FIRST_PARTY_SKILLS", ("no-such-skill",))
    assert install(target) == 2
    assert "no-such-skill" in capsys.readouterr().err
    assert not (target / ".claude").exists()


def test_doctor_reports_skills_it_cannot_check(target, monkeypatch, capsys):
    with_manifest(target)
    monkeypatch.setattr(install_claude, "FIRST_PARTY_SKILLS", ("no-such-skill",))
    capsys.readouterr()
    assert doctor(target) == 1
    assert "skills cannot be checked" in capsys.readouterr().out
