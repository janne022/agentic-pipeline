"""`hpipe install claude --design` (#301) on a throwaway target repo."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from hermes_pipeline import agent_roles, guard_hook, install_claude
from hermes_pipeline.cli import main

SKILL_FILE = ".claude/skills/impeccable/SKILL.md"
DESIGN_FILES = (".claude/agents/designer.md", ".claude/agents/impeccable-documenter.md",
                ".claude/skills/impeccable/VENDORED.md", SKILL_FILE,
                ".claude/skills/emil-design-eng/VENDORED.md")


@pytest.fixture
def target(tmp_path: Path) -> Path:
    repo = tmp_path / "target"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


@pytest.fixture(autouse=True)
def _no_graph_build(monkeypatch):
    """Never run a real (minutes-long) graph build from an install test."""
    calls: list[Path] = []
    monkeypatch.setattr(install_claude, "build_snapshot", calls.append)
    return calls


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(install_claude.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setenv("HPIPE_HOME", str(guard_hook.pipeline_root()))


def install(target: Path, *extra: str) -> int:
    return main(["install", "claude", "--repo", str(target), *extra])


def doctor(target: Path) -> int:
    return main(["install", "doctor", "--harness", "claude", "--repo", str(target)])


def with_manifest(target: Path) -> None:
    assert install(target) == 0
    proposed = target / ".hermes" / "pipeline.yaml.proposed"
    (target / ".hermes" / "pipeline.yaml").write_text(
        proposed.read_text(encoding="utf-8"), encoding="utf-8")


def snapshot(target: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in target.rglob("*") if p.is_file() and ".git" not in p.parts}


def git(target: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
        cwd=target, check=True, text=True, capture_output=True).stdout.strip()


def test_design_install_writes_agents_skills_penpot_and_hooks(target):
    with_manifest(target)
    assert install(target, "--design") == 0
    for rel in DESIGN_FILES:
        assert (target / rel).is_file(), rel
    root = guard_hook.pipeline_root()
    for rel in (".claude/agents/impeccable-finish-reviewer.md",
                ".claude/skills/impeccable/VENDORED.md",
                ".claude/skills/impeccable/scripts/impeccable"):
        assert (target / rel).read_bytes() == (root / rel).read_bytes(), rel
    mcp_text = (target / ".mcp.json").read_text()
    assert json.loads(mcp_text)["mcpServers"]["penpot"] == {
        "type": "http", "url": "http://localhost:9001/mcp/stream?userToken=${PENPOT_MCP_KEY}"}
    settings = json.loads((target / ".claude" / "settings.json").read_text())
    pre = settings["hooks"]["PreToolUse"]
    assert len(pre) == 1 and install_claude._is_our_hook(pre[0])
    for event in ("SessionStart", "PostToolUse", "Stop"):
        assert settings["hooks"][event] == [install_claude.DESIGN_HOOKS[event]]
        assert not install_claude._is_our_hook(settings["hooks"][event][0])
    assert settings["hooks"]["PostToolUse"][0]["matcher"] == "Edit|Write"
    assert doctor(target) == 0


def test_design_keeps_the_guard_hook_first_next_to_existing_hooks(target):
    other = {"matcher": "Bash", "hooks": [{"type": "command", "command": "echo mine"}]}
    (target / ".claude").mkdir()
    (target / ".claude" / "settings.json").write_text(
        json.dumps({"hooks": {"PreToolUse": [other], "Stop": [other]}}))
    assert install(target, "--design") == 0
    hooks = json.loads((target / ".claude" / "settings.json").read_text())["hooks"]
    assert hooks["PreToolUse"][-1] != other and hooks["PreToolUse"][0] == other
    assert sum(install_claude._is_our_hook(e) for e in hooks["PreToolUse"]) == 1
    assert hooks["Stop"][0] == other and hooks["Stop"][1] == install_claude.DESIGN_HOOKS["Stop"]


def test_second_run_changes_nothing(target, capsys):
    with_manifest(target)
    assert install(target, "--design") == 0
    before = snapshot(target)
    capsys.readouterr()
    assert install(target, "--design") == 0
    assert "wrote" not in capsys.readouterr().out.replace("would write", "")
    assert snapshot(target) == before


def test_no_design_flag_writes_no_design_files(target):
    with_manifest(target)
    assert install(target) == 0
    for rel in DESIGN_FILES:
        assert not (target / rel).exists(), rel
    assert not (target / ".claude" / "skills").exists()
    assert "penpot" not in (target / ".mcp.json").read_text()
    settings = json.loads((target / ".claude" / "settings.json").read_text())
    assert set(settings["hooks"]) == {"PreToolUse"}
    assert "vendored" not in (target / ".hermes" / "pipeline.yaml").read_text()
    assert doctor(target) == 0


def test_dry_run_writes_nothing_and_lists_items(target, capsys):
    assert install(target, "--design", "--dry-run") == 0
    out = capsys.readouterr().out
    assert "would write design workflow" in out
    assert ".claude/agents/designer.md" in out and SKILL_FILE in out
    assert not (target / ".claude").exists()
    assert not (target / ".mcp.json").exists()


def test_conflicts_need_force(target, capsys):
    with_manifest(target)
    assert install(target, "--design") == 0
    skill = target / SKILL_FILE
    original = skill.read_bytes()
    skill.write_bytes(original + b"local edit\n")
    mcp = json.loads((target / ".mcp.json").read_text())
    mcp["mcpServers"]["penpot"] = {"type": "http", "url": "http://elsewhere/mcp"}
    (target / ".mcp.json").write_text(json.dumps(mcp))
    capsys.readouterr()
    assert install(target, "--design") == 1
    err = capsys.readouterr().err
    assert f"{SKILL_FILE} differs" in err and "mcpServers.penpot differs" in err
    assert skill.read_bytes() == original + b"local edit\n"
    assert install(target, "--design", "--force") == 0
    assert skill.read_bytes() == original
    assert doctor(target) == 0


def test_vendored_list_is_added_and_the_secrets_gate_skips_it(target):
    git(target, "commit", "-q", "--allow-empty", "-m", "empty")
    with_manifest(target)
    manifest = target / ".hermes" / "pipeline.yaml"
    before = manifest.read_text(encoding="utf-8")
    git(target, "add", "-A")
    git(target, "commit", "-q", "-m", "plain install")
    base = git(target, "rev-parse", "HEAD")
    assert install(target, "--design") == 0
    text = manifest.read_text(encoding="utf-8")
    assert text.startswith(before.rstrip("\n"))
    listed = yaml.safe_load(text)["vendored"]
    assert ".claude/skills/impeccable" in listed and ".claude/skills/emil-design-eng" in listed
    for d in listed:
        assert (target / d / "VENDORED.md").is_file()
    git(target, "add", "-A")
    git(target, "commit", "-q", "-m", "design")
    env = {**os.environ, "HPIPE_DIFF_SOURCE": f"{base}...HEAD", "PYTHONUTF8": "1"}
    gate = subprocess.run([sys.executable, ".hermes/pipeline/run_gate.py", "secrets"],
                          cwd=target, env=env, text=True, capture_output=True, timeout=300)
    out = gate.stdout + gate.stderr
    assert gate.returncode == 0, out
    assert "vendored file(s) under .claude/skills/impeccable" in out


def test_add_vendored_keeps_the_rest_of_the_manifest():
    dirs = [".claude/skills/a", ".claude/skills/b"]
    text = "version: 1\nvendored:\n  - x/y  # keep\n  - z\n# tail\ngates: []\n"
    out, problem = install_claude.add_vendored(text, dirs)
    assert problem is None
    assert out == ("version: 1\nvendored:\n  - x/y  # keep\n  - z\n"
                   "  - .claude/skills/a\n  - .claude/skills/b\n# tail\ngates: []\n")
    assert install_claude.add_vendored(out, dirs) == (out, None)
    out2, problem = install_claude.add_vendored("a: 1\nvendored: []\n", dirs)
    assert problem is None and out2.startswith("a: 1\nvendored:\n  - .claude/skills/a")
    out3, _ = install_claude.add_vendored("a: 1", dirs)
    assert out3 == "a: 1\n\nvendored:\n  - .claude/skills/a\n  - .claude/skills/b\n"
    _, problem = install_claude.add_vendored("vendored: [q]\n", dirs)
    assert problem and "by hand" in problem


def test_without_manifest_it_notes_and_a_later_run_adds_vendored(target, capsys):
    assert install(target, "--design") == 0
    assert "no .hermes/pipeline.yaml yet" in capsys.readouterr().out
    proposed = target / ".hermes" / "pipeline.yaml.proposed"
    (target / ".hermes" / "pipeline.yaml").write_text(
        proposed.read_text(encoding="utf-8"), encoding="utf-8")
    assert install(target, "--design") == 0
    assert ".claude/skills/impeccable" in (target / ".hermes" / "pipeline.yaml").read_text()


def test_doctor_flags_design_drift(target, capsys):
    with_manifest(target)
    assert install(target, "--design") == 0
    assert doctor(target) == 0
    (target / SKILL_FILE).unlink()
    (target / ".claude" / "agents" / "designer.md").write_text("mine\n")
    mcp = json.loads((target / ".mcp.json").read_text())
    del mcp["mcpServers"]["penpot"]
    (target / ".mcp.json").write_text(json.dumps(mcp))
    settings_path = target / ".claude" / "settings.json"
    settings = json.loads(settings_path.read_text())
    del settings["hooks"]["Stop"]
    settings_path.write_text(json.dumps(settings))
    capsys.readouterr()
    assert doctor(target) == 1
    out = capsys.readouterr().out
    assert f"design file missing: {SKILL_FILE}" in out
    assert "design file differs: .claude/agents/designer.md" in out
    assert "mcpServers.penpot missing" in out
    assert "hooks.Stop impeccable hook missing" in out


def test_doctor_is_silent_about_design_on_a_plain_install(target, capsys):
    with_manifest(target)
    capsys.readouterr()
    assert doctor(target) == 0
    assert "design" not in capsys.readouterr().out.lower()


def test_designer_is_optional_and_matches_the_checked_in_agent():
    assert "designer" not in agent_roles.render_all()
    text = agent_roles.render_all(optional=True)["designer"]
    repo = Path(__file__).resolve().parents[1]
    checked_in = (repo / ".claude" / "agents" / "designer.md").read_bytes()
    assert text.encode("utf-8") == checked_in.replace(b"\r\n", b"\n")
