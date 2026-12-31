"""`apipe install claude` / `apipe install doctor` on a throwaway target repo."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from posix_shell import SH

from agentic_pipeline import guard_hook, install_claude
from agentic_pipeline.cli import main

SRC = Path(__file__).resolve().parents[1] / "src"
needs_sh = pytest.mark.skipif(
    SH is None, reason="the hook command runs under POSIX sh (Git Bash on Windows)")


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
def _uv_on_path(monkeypatch):
    monkeypatch.setattr(install_claude.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setenv("APIPE_HOME", str(guard_hook.pipeline_root()))


def run(*args: str) -> int:
    return main(list(args))


def install(target: Path, *extra: str) -> int:
    return run("install", "claude", "--repo", str(target), *extra)


def doctor(target: Path) -> int:
    return run("install", "doctor", "--harness", "claude", "--repo", str(target))


def commit_manifest(target: Path) -> None:
    proposed = target / ".apipe" / "pipeline.yaml.proposed"
    (target / ".apipe" / "pipeline.yaml").write_text(
        proposed.read_text(encoding="utf-8"), encoding="utf-8")


def test_rules_body_documents_gate_command_with_dash_b():
    assert "python -B .apipe/pipeline/run_gate.py <gate>" in install_claude.RULES_BODY
    assert "python .apipe/pipeline/run_gate.py" not in install_claude.RULES_BODY


def test_repo_agents_md_contains_installer_rules_block_verbatim():
    text = (Path(__file__).resolve().parents[1] / "AGENTS.md").read_text(encoding="utf-8")
    assert install_claude.rules_block() in text.replace("\r\n", "\n")


def test_install_into_empty_repo_writes_everything(target, capsys):
    assert install(target) == 0
    out = capsys.readouterr().out
    assert "apipe install doctor" in out
    assert "review it and commit as .apipe/pipeline.yaml" in out
    settings = json.loads((target / ".claude" / "settings.json").read_text())
    entry = settings["hooks"]["PreToolUse"][0]
    assert entry["matcher"] == "Bash|PowerShell|Write|Edit|MultiEdit|NotebookEdit|Agent|Task"
    assert "agentic_pipeline.guard_hook" in entry["hooks"][0]["command"]
    assert str(guard_hook.pipeline_root()) not in entry["hooks"][0]["command"]
    assert "uv run" not in entry["hooks"][0]["command"]
    assert '"$APIPE_HOME/.venv/bin/python"' in entry["hooks"][0]["command"]
    mcp = json.loads((target / ".mcp.json").read_text())
    assert mcp["mcpServers"]["apipe"]["args"] == [
        "run", "--quiet", "--project", "${APIPE_HOME}", "apipe-mcp"]
    assert set(mcp["mcpServers"]) == {"apipe", "apipe-dev"}
    assert (target / ".claude" / "agents" / "qa-judge.md").is_file()
    assert (target / ".apipe" / "pipeline" / "run_gate.py").is_file()
    assert (target / ".apipe" / "pipeline.yaml.proposed").is_file()
    assert not (target / ".apipe" / "pipeline.yaml").exists()
    assert not (target / "CLAUDE.md").exists()  # Claude Code reads AGENTS.md itself
    md = (target / "AGENTS.md").read_text()
    assert install_claude.rules_block() in md
    assert install_claude.BLOCK_BEGIN in md and install_claude.BLOCK_END in md
    for banned in ("WSL", "jev-decide", "Penpot", "hermes-d-wsl"):
        assert banned not in md


def test_dry_run_writes_nothing(target, capsys):
    assert install(target, "--dry-run") == 0
    assert "would write" in capsys.readouterr().out
    assert not (target / ".claude").exists()
    assert not (target / "CLAUDE.md").exists()
    assert not (target / "AGENTS.md").exists()
    assert not (target / ".apipe").exists()


def test_second_run_is_idempotent_and_ci_follows_manifest(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    assert install(target) == 0
    assert (target / ".github" / "workflows" / "pipeline.yml").is_file()
    before = {p: p.read_bytes() for p in target.rglob("*") if p.is_file() and ".git" not in p.parts}
    capsys.readouterr()
    assert install(target) == 0
    assert "wrote" not in capsys.readouterr().out.replace("would write", "")
    after = {p: p.read_bytes() for p in target.rglob("*") if p.is_file() and ".git" not in p.parts}
    assert before == after
    assert doctor(target) == 0


def test_refuses_differing_content_without_force(target, capsys):
    (target / ".mcp.json").write_text(json.dumps({"mcpServers": {"apipe": {"command": "x"}}}))
    assert install(target) == 1
    assert "mcpServers.apipe differs" in capsys.readouterr().err
    assert not (target / "CLAUDE.md").exists()  # nothing was written
    assert install(target, "--force") == 0
    mcp = json.loads((target / ".mcp.json").read_text())
    assert mcp["mcpServers"]["apipe"]["command"] == "uv"


def test_refuses_differing_guard_entry_gate_and_role(target):
    assert install(target) == 0
    path = target / ".claude" / "settings.json"
    settings = json.loads(path.read_text())
    settings["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] = 5
    path.write_text(json.dumps(settings))
    assert install(target) == 1
    assert install(target, "--force") == 0
    assert json.loads(path.read_text())["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"] == 1200
    (target / ".apipe" / "pipeline" / "run_gate.py").write_text("# local edit\n")
    assert install(target) == 1
    (target / ".claude" / "agents" / "planner.md").write_text("mine\n")
    assert install(target, "--force") == 0
    assert doctor(target) == 1  # only the missing pipeline.yaml remains
    commit_manifest(target)
    assert doctor(target) == 0


def test_merge_preserves_unrelated_keys(target):
    (target / ".claude").mkdir()
    (target / ".claude" / "settings.json").write_text(json.dumps({
        "env": {"A": "1"},
        "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "echo"}]}],
                  "PreToolUse": [{"matcher": "Read", "hooks": [{"type": "command", "command": "mine"}]}]},
    }))
    (target / ".mcp.json").write_text(json.dumps({"mcpServers": {"other": {"command": "o"}}, "x": 1}))
    assert install(target) == 0
    settings = json.loads((target / ".claude" / "settings.json").read_text())
    assert settings["env"] == {"A": "1"} and "Stop" in settings["hooks"]
    pre = settings["hooks"]["PreToolUse"]
    assert pre[0]["matcher"] == "Read" and len(pre) == 2
    mcp = json.loads((target / ".mcp.json").read_text())
    assert mcp["x"] == 1 and mcp["mcpServers"]["other"] == {"command": "o"}
    assert "apipe-dev" in mcp["mcpServers"]


def test_agents_md_block_replaced_only_between_markers(target):
    (target / "AGENTS.md").write_text("# Mine\n\nkeep this\n")
    assert install(target) == 0
    path = target / "AGENTS.md"
    text = path.read_text()
    assert text.startswith("# Mine\n\nkeep this\n")
    path.write_text(text.replace("One change, one branch", "EDITED") + "\ntrailer\n")
    assert install(target) == 1
    assert install(target, "--force") == 0
    new = path.read_text()
    assert "EDITED" not in new and "One change, one branch" in new
    assert new.startswith("# Mine\n\nkeep this\n") and new.endswith("\ntrailer\n")
    assert new.count(install_claude.BLOCK_BEGIN) == 1


#: The managed block as installed before #475 split it into rules and guidance.
OLD_RULES_BODY = """\
## Pipeline rules (Claude Code mode)

The guard hook and the gates enforce parts of this; the rest is expected.

1. **One change, one branch.** Work in a worktree (for example under
   `.worktrees/`). Push with `git push origin HEAD:refs/heads/<branch>` and
   open a PR. Never commit to or push `main`/`master`, and never push without
   an explicit refspec.
2. **PR body.** It needs `## Requirements` and `## Acceptance`, and
   `## Decisions` citing each accepted decision (backticked key) whose scope
   the diff touches, or `none`.
3. **Gates.** Run a gate locally with
   `APIPE_DIFF_SOURCE="refs/remotes/origin/<base>...HEAD" uv run --no-project --python 3.12 --with pyyaml==6.0.3 python -B .apipe/pipeline/run_gate.py <gate>`.
   An intentional finding gets a reviewed inline marker such as
   `# g0:allow:secrets <ref>`; do not weaken a gate.
4. **Generated CI.** Edit `.apipe/pipeline.yaml`, then regenerate
   `.github/workflows/pipeline.yml` with `apipe ci-template --repo .`. Never
   hand-edit the generated file.
5. **Independent review.** The agent that wrote a change does not approve it.
   Before merge, run the `qa-judge` subagent on the PR's exact head SHA; it
   never writes to GitHub, the requesting session posts the verdict.
   - **Merge bar.** A finding blocks only if it is a regression against the
     base branch or breaks a guarantee the PR itself states. Anything else
     becomes a follow-up issue and the reviewer approves.
   - **Round limit.** At most 3 review rounds per PR. If round 3 still
     requests changes, stop and put the remaining findings to the owner.
6. **Scope.** One concern per PR. Keep refactors of security-sensitive code
   separate from features.
7. **Acceptance items must be checkable:** a command, a test or an observable
   result. Open-ended investigation goes in a follow-up issue.
8. **Shallow stacks.** Base a PR on the default branch unless it truly needs
   another unmerged PR.
9. **Use the code graph and decision tools.** The `apipe` MCP server is
   read-only. Before changing or reviewing a symbol, use `graph_definition` to
   locate it and `graph_references` / `graph_neighbors` to find its callers
   and dependents; use `graph_imports` for module dependencies. Before writing
   a PR's `## Decisions`, check `decisions_list` / `decisions_get` for accepted
   decisions whose scope the diff touches. If a tool reports no snapshot, say
   so and fall back to Grep (`apipe graph build --repo .` builds one).
"""


def test_install_over_the_old_rules_block_replaces_it_and_keeps_user_text(target, capsys):
    path = target / "AGENTS.md"
    begin, end = install_claude.BLOCK_BEGIN, install_claude.BLOCK_END
    before = f"# Mine\n\nkeep this\n\n{begin}\n{OLD_RULES_BODY}{end}\n\n## Later\n\nand this\n"
    path.write_text(before)
    assert install(target) == 1  # a differing block is not overwritten silently
    assert path.read_text() == before
    assert "AGENTS.md: managed rules block differs" in capsys.readouterr().err
    doctor(target)
    assert "AGENTS.md rules block differs from this version" in capsys.readouterr().out
    assert install(target, "--force") == 0
    assert path.read_text() == (f"# Mine\n\nkeep this\n\n{install_claude.rules_block()}"
                                "\n## Later\n\nand this\n")
    assert "### Guidance" in path.read_text()


def test_clean_install_doctor_has_no_agents_or_claude_findings(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    capsys.readouterr()
    assert doctor(target) == 0
    out = capsys.readouterr().out
    assert "AGENTS.md" not in out and "CLAUDE.md" not in out


def test_claude_md_holding_only_old_block_migrates_without_force(target, capsys):
    (target / "CLAUDE.md").write_text(install_claude.rules_block())
    assert install(target) == 0
    assert (target / "CLAUDE.md").read_bytes() == b"@AGENTS.md\n"
    assert install_claude.rules_block() in (target / "AGENTS.md").read_text()
    capsys.readouterr()
    assert install(target) == 0
    out = capsys.readouterr().out
    assert "unchanged AGENTS.md" in out and "unchanged CLAUDE.md" in out


def test_claude_md_with_user_text_conflicts_then_force_moves_it(target, capsys):
    (target / "CLAUDE.md").write_text("# Mine\n\n@AGENTS.md\nkeep this\n\n"
                                      + install_claude.rules_block())
    (target / "AGENTS.md").write_text("existing\n")
    assert install(target) == 1
    assert "CLAUDE.md: holds content; --force moves it into AGENTS.md" in capsys.readouterr().err
    assert not (target / ".claude").exists()
    assert (target / "AGENTS.md").read_text() == "existing\n"
    assert install(target, "--force") == 0
    assert (target / "CLAUDE.md").read_bytes() == b"@AGENTS.md\n"
    text = (target / "AGENTS.md").read_text()
    assert text.startswith("existing\n\n# Mine\n\nkeep this\n\n" + install_claude.BLOCK_BEGIN)
    assert text.count(install_claude.BLOCK_BEGIN) == 1
    assert "@AGENTS.md" not in text


def test_doctor_flags_claude_md_with_extra_text(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    (target / "CLAUDE.md").write_text("@AGENTS.md\nextra\n")
    assert doctor(target) == 1
    assert "CLAUDE.md is not exactly @AGENTS.md" in capsys.readouterr().out


def test_an_existing_import_only_claude_md_is_kept_and_clean(target, capsys):
    (target / "CLAUDE.md").write_bytes(b"@AGENTS.md\n")
    assert install(target) == 0
    commit_manifest(target)
    assert (target / "CLAUDE.md").read_bytes() == b"@AGENTS.md\n"
    capsys.readouterr()
    assert doctor(target) == 0, capsys.readouterr().out


@pytest.mark.parametrize("name,imports", [
    (".claude/CLAUDE.md", "@../AGENTS.md"), ("CLAUDE.local.md", "@AGENTS.md")])
def test_doctor_flags_a_file_that_hides_agents_md(target, capsys, name, imports):
    assert install(target) == 0
    commit_manifest(target)
    (target / name).write_text("mine\n")
    capsys.readouterr()
    assert doctor(target) == 1
    assert f"{name}: hides AGENTS.md" in capsys.readouterr().out
    (target / name).write_text(f"mine\n{imports}\n")
    assert doctor(target) == 0, capsys.readouterr().out
    (target / name).write_text("mine\n")
    (target / "CLAUDE.md").write_text("@AGENTS.md\n")  # the root import loads it anyway
    assert doctor(target) == 0, capsys.readouterr().out


@pytest.mark.parametrize("name", [".claude/CLAUDE.md", "CLAUDE.local.md"])
def test_install_writes_claude_md_when_a_file_hides_agents_md(target, capsys, name):
    mine = target / name
    mine.parent.mkdir(exist_ok=True)
    mine.write_bytes(b"mine\n")
    assert install(target, "--dry-run") == 0
    out = capsys.readouterr().out
    assert [ln for ln in out.splitlines() if ln.startswith("would write CLAUDE.md") and name in ln]
    assert not (target / "CLAUDE.md").exists()
    assert install(target) == 0
    out = capsys.readouterr().out
    assert len([ln for ln in out.splitlines() if ln.startswith("wrote CLAUDE.md") and name in ln]) == 1
    assert (target / "CLAUDE.md").read_bytes() == b"@AGENTS.md\n"
    assert mine.read_bytes() == b"mine\n"
    commit_manifest(target)
    assert install(target) == 0
    capsys.readouterr()
    assert install(target) == 0
    assert "unchanged CLAUDE.md" in capsys.readouterr().out
    assert doctor(target) == 0, capsys.readouterr().out
    # doctor names the file and both remedies; running the installer again is one
    (target / "CLAUDE.md").unlink()
    capsys.readouterr()
    assert doctor(target) == 1
    out = capsys.readouterr().out
    assert f"{name}: hides AGENTS.md; run the installer again, or import AGENTS.md" in out
    assert install(target) == 0
    assert doctor(target) == 0, capsys.readouterr().out


@pytest.mark.parametrize("name", [".claude/CLAUDE.md", "CLAUDE.local.md"])
@pytest.mark.parametrize("bad", ["not-utf8", "a-directory"])
def test_an_unreadable_hiding_file_exits_2(target, capsys, name, bad):
    assert install(target) == 0
    commit_manifest(target)
    mine = target / name
    if bad == "not-utf8":
        mine.write_bytes(b"\xff\xfe")
    else:
        mine.mkdir()
    before = {p: p.read_bytes() for p in target.rglob("*") if p.is_file() and ".git" not in p.parts}
    capsys.readouterr()
    assert install(target) == 2
    assert name in capsys.readouterr().err
    assert doctor(target) == 2
    assert name in capsys.readouterr().err
    assert before == {p: p.read_bytes() for p in target.rglob("*")
                      if p.is_file() and ".git" not in p.parts}
    # with a root CLAUDE.md the file is not looked at, as before
    (target / "CLAUDE.md").write_bytes(b"@AGENTS.md\n")
    assert install(target) == 0
    assert doctor(target) == 0, capsys.readouterr().out


def test_unreadable_files_exit_2(target, capsys):
    (target / ".mcp.json").write_text("{not json")
    assert install(target) == 2
    assert doctor(target) == 2
    assert run("install", "claude", "--repo", str(target / "missing")) == 2


def test_doctor_reports_each_finding(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    assert doctor(target) == 0
    capsys.readouterr()

    (target / "AGENTS.md").unlink()
    (target / ".claude" / "agents" / "qa-judge.md").unlink()
    (target / ".apipe" / "pipeline" / "run_gate.py").unlink()
    (target / ".apipe" / "pipeline.yaml").unlink()
    (target / ".mcp.json").write_text(json.dumps({"mcpServers": {"apipe": {"command": "x"}}}))
    settings_path = target / ".claude" / "settings.json"
    settings_path.write_text(json.dumps({"hooks": {}}))
    assert doctor(target) == 1
    out = capsys.readouterr().out
    for expected in ("guard hook entry missing", "mcpServers.apipe differs",
                     "mcpServers.apipe-dev missing", "agent role missing: qa-judge",
                     "gate ladder file missing", "pipeline.yaml missing",
                     "AGENTS.md rules block missing"):
        assert expected in out


def test_install_prints_how_to_set_apipe_home(target, capsys):
    assert install(target) == 0
    assert f"export APIPE_HOME={guard_hook.pipeline_root()}" in capsys.readouterr().out


def test_doctor_flags_apipe_home_unset(target, monkeypatch, capsys):
    assert install(target) == 0
    commit_manifest(target)
    monkeypatch.delenv("APIPE_HOME")
    assert doctor(target) == 1
    assert "APIPE_HOME is not set" in capsys.readouterr().out


def test_doctor_flags_apipe_home_not_a_checkout(target, monkeypatch, tmp_path, capsys):
    assert install(target) == 0
    commit_manifest(target)
    monkeypatch.setenv("APIPE_HOME", str(tmp_path / "gone"))
    assert doctor(target) == 1
    assert "is not a agentic-pipeline checkout" in capsys.readouterr().out


def _write_old_form(target: Path) -> str:
    root = str(guard_hook.pipeline_root())
    path = target / ".claude" / "settings.json"
    settings = json.loads(path.read_text())
    hook = settings["hooks"]["PreToolUse"][0]["hooks"][0]
    hook["command"] = guard_hook.fail_closed_command(
        f'uv run --quiet --project "{root}" python -P -m agentic_pipeline.guard_hook')
    path.write_text(json.dumps(settings))
    mcp_path = target / ".mcp.json"
    mcp = json.loads(mcp_path.read_text())
    for server in mcp["mcpServers"].values():
        server["args"][3] = root
    mcp_path.write_text(json.dumps(mcp, indent=2))
    return root


def test_doctor_flags_absolute_path_and_force_migrates(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    root = _write_old_form(target)
    assert doctor(target) == 1
    out = capsys.readouterr().out
    assert ".mcp.json still contains an absolute pipeline path" in out
    assert ".claude/settings.json still contains an absolute pipeline path" in out
    assert install(target) == 1  # differing entries need --force
    assert install(target, "--force") == 0
    for rel in (".claude/settings.json", ".mcp.json"):
        assert root not in (target / rel).read_text()
    assert doctor(target) == 0


def test_committed_install_passes_the_targets_own_secrets_gate(target):
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
            cwd=target, check=True, text=True, capture_output=True).stdout.strip()

    git("commit", "-q", "--allow-empty", "-m", "base")
    base = git("rev-parse", "HEAD")
    assert install(target) == 0
    git("add", "-A")
    git("commit", "-q", "-m", "install")
    root = str(guard_hook.pipeline_root())
    for name in git("ls-files").splitlines():
        text = (target / name).read_bytes().decode("utf-8", "replace")
        assert root not in text and root.replace("\\", "/") not in text, name
    env = {**os.environ, "APIPE_DIFF_SOURCE": f"{base}...HEAD", "PYTHONUTF8": "1"}
    for name in ("secrets", "g0-laziness"):  # the second also covers the committed skills
        gate = subprocess.run([sys.executable, ".apipe/pipeline/run_gate.py", name],
                              cwd=target, env=env, text=True, capture_output=True, timeout=120)
        assert gate.returncode == 0, gate.stdout + gate.stderr


def _hook_argv(target: Path) -> list[str]:
    command = json.loads((target / ".claude" / "settings.json").read_text())[
        "hooks"]["PreToolUse"][0]["hooks"][0]["command"]
    # Same module the installed command runs; the venv interpreter only supplies the env.
    assert command.endswith('"$py" -P -m agentic_pipeline.guard_hook'
                            + guard_hook.FAIL_CLOSED_TAIL)
    return [sys.executable, "-P", "-m", "agentic_pipeline.guard_hook"]


def _run_hook(target: Path, command: str, **env: str):
    payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(target)}
    full_env = {k: v for k, v in os.environ.items() if k != "PIPELINE_GUARD_DISABLE"}  # g0:allow:secrets #265 env var name, not a credential
    full_env.update(PYTHONPATH=str(SRC), **env)
    return subprocess.run(_hook_argv(target), input=json.dumps(payload), text=True,
                          capture_output=True, cwd=target, env=full_env, timeout=120)


def test_installed_hook_blocks_push_to_main_and_allows_harmless(target):
    assert install(target) == 0
    blocked = _run_hook(target, "git push origin main")
    assert blocked.returncode == 2, blocked.stderr
    assert blocked.stderr.strip()
    assert _run_hook(target, "ls").returncode == 0
    assert _run_hook(target, "git push origin main", PIPELINE_GUARD_DISABLE="1").returncode == 0


def test_hook_matcher_names_every_tool_the_guard_judges():
    judged = {"Bash", "PowerShell"} | guard_hook.WRITE_TOOLS | guard_hook.SPAWN_TOOLS
    assert set(install_claude.HOOK_MATCHER.split("|")) == judged


def _spawn_through_installed_hook(target: Path, tool: str, role: str, **extra: str):
    entry = json.loads((target / ".claude" / "settings.json").read_text())[
        "hooks"]["PreToolUse"][0]
    assert re.fullmatch(entry["matcher"], tool), f"{entry['matcher']!r} does not match {tool}"
    payload = {"tool_name": tool, "tool_input": {"subagent_type": role, "prompt": "x"},
               "cwd": str(target), **extra}
    env = {k: v for k, v in os.environ.items() if k != "PIPELINE_GUARD_DISABLE"}  # g0:allow:secrets #809 env var name, not a credential
    env.update(PYTHONPATH=str(SRC), CLAUDE_PROJECT_DIR=str(target))
    return subprocess.run(_hook_argv(target), input=json.dumps(payload), text=True,
                          capture_output=True, cwd=target, env=env, timeout=120)


@pytest.mark.parametrize("tool", ["Agent", "Task"])
def test_installed_hook_judges_a_main_session_spawn(target, tool):
    assert install(target) == 0
    refused = _spawn_through_installed_hook(target, tool, "general-purpose")
    assert refused.returncode == 2, refused.stderr
    assert "may only spawn" in refused.stderr
    allowed = _spawn_through_installed_hook(target, tool, "backend-worker")
    assert allowed.returncode == 0, allowed.stderr
    inner = _spawn_through_installed_hook(target, tool, "general-purpose", agent_id="abc")
    assert inner.returncode == 0, inner.stderr


ADDED_ROLE = ("version: 1\nroles:\n  db-worker:\n    slot: implementer\n"
              "    extends: backend-worker\n    description: Implements migrations.\n")


def _write_manifest(target: Path, content: str | bytes) -> None:
    path = target / ".apipe" / "pipeline.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)


def test_installed_hook_lets_the_main_session_spawn_a_role_the_manifest_adds(target):
    _write_manifest(target, ADDED_ROLE)
    assert install(target) == 0
    planner = (target / ".claude" / "agents" / "planner.md").read_text(encoding="utf-8")
    tools = next(line for line in planner.splitlines() if line.startswith("tools: "))
    assert "db-worker" in tools.partition("Agent(")[2]
    added = _spawn_through_installed_hook(target, "Agent", "db-worker")
    assert added.returncode == 0, added.stderr
    for name in ("general-purpose", "other-agent"):
        refused = _spawn_through_installed_hook(target, "Agent", name)
        assert refused.returncode == 2, refused.stderr
        assert "list it under `roles:` in `.apipe/pipeline.yaml`" in refused.stderr
    inner = _spawn_through_installed_hook(target, "Agent", "other-agent", agent_id="abc")
    assert inner.returncode == 0, inner.stderr


@pytest.mark.parametrize("content", [
    None,
    "roles: [db-worker\n",
    b"roles:\n  db-worker: {}\n# \xff\n",
    "roles:\n  db-worker: {}\nx: 2020-13-01\n",
    "- db-worker\n",
    "version: 1\n",
    "roles:\n",
    "roles: db-worker\n",
    "roles: [db-worker]\n",
    "roles:\n  db-worker:\n",
    "roles:\n  db-worker: backend-worker\n",
    "roles:\n  db-worker: [backend-worker]\n",
    "roles:\n  db-worker: {remove: true}\n",
], ids=["no-manifest", "bad-yaml", "bad-encoding", "bad-date", "top-list", "no-roles",
        "null-roles", "str-roles", "list-roles", "null-entry", "str-entry", "list-entry",
        "removed"])
def test_installed_hook_allows_no_added_role_from_a_bad_manifest(target, content):
    assert install(target) == 0
    if content is not None:
        _write_manifest(target, content)
    refused = _spawn_through_installed_hook(target, "Agent", "db-worker")
    assert refused.returncode == 2, refused.stderr
    assert "may only spawn" in refused.stderr


@pytest.mark.parametrize("name", [
    "general-purpose", "statusline-setup", "output-style-setup", "fork", "claude",
    "Db-Worker", "db_worker", "1worker", "-worker", "db-worker\n", "plugin:agent",
])
def test_installed_hook_refuses_a_listed_name_that_is_not_an_added_role(target, name):
    assert install(target) == 0
    _write_manifest(target, json.dumps({"roles": {name: {}}}))
    refused = _spawn_through_installed_hook(target, "Agent", name)
    assert refused.returncode == 2, refused.stderr
    assert "may only spawn" in refused.stderr


def test_a_fixed_role_stays_allowed_when_the_manifest_removes_it(target):
    assert install(target) == 0
    _write_manifest(target, "roles:\n  frontend-worker: {remove: true}\n")
    allowed = _spawn_through_installed_hook(target, "Agent", "frontend-worker")
    assert allowed.returncode == 0, allowed.stderr


def test_an_allowed_spawn_does_not_read_the_manifest(target, monkeypatch):
    def fail(*_args):
        raise AssertionError("manifest read for an allowed name")

    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #809 env var name, not a credential
    monkeypatch.setattr(guard_hook, "_read_manifest", fail)
    payload = {"tool_name": "Agent", "tool_input": {"subagent_type": "backend-worker"},
               "cwd": str(target)}
    assert guard_hook.main_thread_fence(payload) is None


def test_doctor_flags_the_old_matcher_and_force_keeps_the_users_hook(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    assert install(target) == 0
    path = target / ".claude" / "settings.json"
    data = json.loads(path.read_text())
    data["hooks"]["PreToolUse"][0]["matcher"] = LEGACY_MATCHER
    data["hooks"]["PreToolUse"].append(UNRELATED)
    path.write_text(json.dumps(data, indent=2) + "\n")
    capsys.readouterr()
    assert doctor(target) == 1
    out = capsys.readouterr().out
    assert "matcher is outdated" in out and "apipe install claude --force" in out
    assert install(target) == 1  # differing guard entry needs --force
    assert install(target, "--force") == 0
    assert _settings(target)["hooks"]["PreToolUse"] == [
        install_claude.hook_entry("checkout"), UNRELATED]
    assert doctor(target) == 0


def test_target_cannot_shadow_the_guard_with_its_own_module(target):
    assert install(target) == 0
    shadow = target / "agentic_pipeline"
    shadow.mkdir()
    (shadow / "__init__.py").write_text("")
    (shadow / "guard_hook.py").write_text("import sys\nsys.exit(0)\n")
    blocked = _run_hook(target, "git push origin main")
    assert blocked.returncode == 2, blocked.stderr


def test_doctor_flags_missing_venv(target, monkeypatch, tmp_path, capsys):
    assert install(target) == 0
    commit_manifest(target)
    capsys.readouterr()
    home = tmp_path / "home"
    (home / "src" / "agentic_pipeline").mkdir(parents=True)
    (home / "src" / "agentic_pipeline" / "guard_hook.py").write_text("")
    (home / "src" / "agentic_pipeline" / "guard_plugin.py").write_text("")
    monkeypatch.setenv("APIPE_HOME", str(home))
    assert doctor(target) == 1
    assert "no virtualenv in" in capsys.readouterr().out


def test_install_runs_uv_sync_when_the_venv_is_missing(target, monkeypatch, tmp_path):
    root = tmp_path / "checkout"
    for rel in ("src/agentic_pipeline/guard_hook.py", "src/agentic_pipeline/guard_plugin.py"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("")
    for rel in install_claude.skill_files(guard_hook.pipeline_root()):  # a checkout has its skills
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text("")
    calls = []
    monkeypatch.setattr(install_claude.subprocess, "run",
                        lambda argv, **kw: calls.append((argv, kw.get("cwd"))) or
                        subprocess.CompletedProcess(argv, 0, stdout="", stderr=""))
    install_claude.install(target, root=root, graph=False, dry_run=True)
    assert not [a for a, _ in calls if a[:2] == ["uv", "sync"]]
    install_claude.install(target, root=root, graph=False)
    assert [(a, str(c)) for a, c in calls if a[:2] == ["uv", "sync"]] == [
        (["uv", "sync"], str(root))]


def test_install_skips_uv_sync_when_the_venv_exists(target, monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(install_claude.subprocess, "run",
                        lambda argv, **kw: calls.append(argv) or subprocess.CompletedProcess(argv, 0, stdout="", stderr=""))
    assert install_claude.venv_python(guard_hook.pipeline_root()) is not None
    install_claude.install(target, graph=False)
    assert not [a for a in calls if a[:2] == ["uv", "sync"]]


def test_doctor_flags_missing_uv(target, monkeypatch, capsys):
    assert install(target) == 0
    commit_manifest(target)
    monkeypatch.setattr(install_claude.shutil, "which", lambda name: None)
    assert doctor(target) == 1
    assert "uv is not on PATH" in capsys.readouterr().out


def test_doctor_flags_old_fail_open_hook_and_force_fixes_it(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    path = target / ".claude" / "settings.json"
    path.write_text(path.read_text().replace(
        guard_hook.FAIL_CLOSED_TAIL.replace('"', '\\"'), ""))
    assert guard_hook.FAIL_CLOSED_TAIL not in path.read_text()
    assert doctor(target) == 1
    assert "fails open" in capsys.readouterr().out
    assert install(target) == 1  # differing guard entry needs --force
    assert install(target, "--force") == 0
    assert doctor(target) == 0


def test_doctor_flags_hook_without_isolated_python(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    path = target / ".claude" / "settings.json"
    data = json.loads(path.read_text())
    hook = data["hooks"]["PreToolUse"][0]["hooks"][0]
    assert '"$py" -P -m' in hook["command"]
    hook["command"] = hook["command"].replace('"$py" -P -m', '"$py" -m')
    path.write_text(json.dumps(data))
    assert doctor(target) == 1
    assert "lacks `python -P`" in capsys.readouterr().out


def test_doctor_flags_apipe_home_env_in_project_settings(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    assert doctor(target) == 0
    capsys.readouterr()
    path = target / ".claude" / "settings.json"
    data = json.loads(path.read_text())
    data["env"] = {"APIPE_HOME": str(target / "decoy")}
    path.write_text(json.dumps(data))
    assert doctor(target) == 1
    assert ".claude/settings.json sets env.APIPE_HOME" in capsys.readouterr().out


def test_doctor_flags_apipe_home_env_in_local_settings(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    (target / ".claude" / "settings.local.json").write_text(
        json.dumps({"env": {"APIPE_HOME": "/x"}}))
    assert doctor(target) == 1
    assert ".claude/settings.local.json sets env.APIPE_HOME" in capsys.readouterr().out


def test_doctor_flags_hook_command_that_differs_from_installed_form(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    path = target / ".claude" / "settings.json"
    path.write_text(path.read_text().replace("-P -m", "-P -W error -m"))
    assert doctor(target) == 1
    assert "differs from the installed form" in capsys.readouterr().out


def _run_write_hook(target: Path, tool: str, tool_input: dict):
    payload = {"tool_name": tool, "tool_input": tool_input, "cwd": str(target)}
    full_env = {k: v for k, v in os.environ.items()
                if k not in ("PIPELINE_GUARD_DISABLE", "HERMES_KANBAN_WORKSPACE")}  # g0:allow:secrets #295 env var names, not credentials
    full_env.update(PYTHONPATH=str(SRC))
    return subprocess.run(_hook_argv(target), input=json.dumps(payload), text=True,
                          capture_output=True, cwd=target, env=full_env, timeout=120)


def test_installed_hook_refuses_edits_of_its_own_configuration(target):
    assert install(target) == 0
    # repo writes by the main thread are the main-thread fence's business (#311),
    # not this test's: opt out so the config-protection rule is what is exercised
    (target / ".apipe").mkdir(exist_ok=True)
    (target / ".apipe" / "pipeline.yaml").write_text(
        "claude:\n  main_thread_writes: allow\n", encoding="utf-8")
    for tool, key in (("Write", "file_path"), ("Edit", "file_path"),
                      ("MultiEdit", "file_path"), ("NotebookEdit", "notebook_path")):
        for name in (".claude/settings.json", ".mcp.json"):
            blocked = _run_write_hook(target, tool, {key: str(target / name)})
            assert blocked.returncode == 2, (tool, name, blocked.stderr)
            assert "configures the pipeline guard" in blocked.stderr
    ok = _run_write_hook(target, "Write", {"file_path": str(target / "src" / "a.py")})
    assert ok.returncode == 0, ok.stderr


def test_guard_hook_fails_closed_without_the_guard(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(guard_hook, "pipeline_root", lambda: tmp_path)
    assert guard_hook.main() == 2
    assert "fail-closed" in capsys.readouterr().err


# --- apipe MCP tools by default: allow-list, graph snapshot, doctor note ---

def _allow(target: Path) -> list[str]:
    return json.loads((target / ".claude" / "settings.json").read_text())["permissions"]["allow"]


def test_settings_allow_list_has_read_only_apipe_tools_once(target):
    assert install(target) == 0
    assert install(target) == 0
    allow = _allow(target)
    assert allow.count("mcp__apipe") == 1
    assert not any("apipe-dev" in a for a in allow)


def test_allow_list_merges_with_existing_entries(target):
    path = target / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"permissions": {"allow": ["Bash(ls:*)", "mcp__apipe"],
                                                "deny": ["WebFetch"]}}))
    assert install(target) == 0
    data = json.loads(path.read_text())
    assert data["permissions"]["deny"] == ["WebFetch"]
    allow = data["permissions"]["allow"]
    assert allow == ["Bash(ls:*)", "mcp__apipe"]


def test_malformed_allow_list_is_refused(target, capsys):
    path = target / ".claude" / "settings.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"permissions": {"allow": "oops"}}))
    assert install(target) == 2
    assert "permissions.allow must be a list" in capsys.readouterr().err


def test_install_builds_graph_snapshot_by_default(target, _no_graph_build):
    assert install(target) == 0
    assert _no_graph_build == [target.resolve()]


def test_no_graph_skips_the_build(target, _no_graph_build, capsys):
    assert install(target, "--no-graph") == 0
    assert _no_graph_build == []
    assert "skipped graph snapshot" in capsys.readouterr().out


def test_dry_run_reports_but_does_not_build(target, _no_graph_build, capsys):
    assert install(target, "--dry-run") == 0
    assert _no_graph_build == []
    assert "would build the graph snapshot" in capsys.readouterr().out


def test_build_failure_warns_and_install_succeeds(target, monkeypatch, capsys):
    def boom(_target):
        raise RuntimeError("index exploded")

    monkeypatch.setattr(install_claude, "build_snapshot", boom)
    assert install(target) == 0
    captured = capsys.readouterr()
    assert "warning: graph snapshot not built" in captured.err
    assert "index exploded" in captured.err
    assert (target / ".claude" / "settings.json").is_file()


def test_doctor_notes_missing_snapshot_with_build_command(target, monkeypatch, capsys):
    monkeypatch.setattr(install_claude, "snapshot_exists", lambda _t: False)
    install(target)
    commit_manifest(target)
    capsys.readouterr()
    rc = doctor(target)
    out = capsys.readouterr().out
    assert "note: no graph snapshot" in out
    assert f"apipe graph build --repo {target.resolve()}" in out
    assert rc == 0  # a note, not a finding


def test_doctor_silent_when_snapshot_exists(target, monkeypatch, capsys):
    monkeypatch.setattr(install_claude, "snapshot_exists", lambda _t: True)
    install(target)
    commit_manifest(target)
    capsys.readouterr()
    doctor(target)
    assert "no graph snapshot" not in capsys.readouterr().out


def test_rules_block_tells_agents_to_use_the_graph_tools():
    body = install_claude.RULES_BODY
    for name in ("graph_references", "graph_definition", "graph_imports", "decisions_list"):
        assert name in body


def test_doctor_flags_missing_allow_entry(target, capsys):
    install(target)
    commit_manifest(target)
    path = target / ".claude" / "settings.json"
    data = json.loads(path.read_text())
    data["permissions"]["allow"] = []
    path.write_text(json.dumps(data))
    capsys.readouterr()
    assert doctor(target) == 1
    assert "permissions.allow lacks 'mcp__apipe'" in capsys.readouterr().out


def _ladder_files(target: Path) -> list[Path]:
    return sorted((target / ".apipe" / "pipeline").glob("*.py"))


def test_doctor_accepts_crlf_ladder_copies(target, capsys):
    assert install(target) == 0
    for p in _ladder_files(target):
        p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n"))
    capsys.readouterr()
    doctor(target)
    assert "gate ladder file differs" not in capsys.readouterr().out


def test_doctor_still_flags_real_ladder_difference(target, capsys):
    assert install(target) == 0
    p = _ladder_files(target)[0]
    p.write_bytes(p.read_bytes().replace(b"\n", b"\r\n") + b"# tampered\r\n")
    capsys.readouterr()
    doctor(target)
    assert f"gate ladder file differs: .apipe/pipeline/{p.name}" in capsys.readouterr().out


def test_install_writes_lf_from_a_crlf_station_checkout(target, tmp_path, monkeypatch, capsys):
    from agentic_pipeline import init
    station = tmp_path / "station"
    station.mkdir()
    for name in init.VENDORED_MODULES:
        src = (Path(init.__file__).resolve().parent / name).read_bytes()
        (station / name).write_bytes(src.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    monkeypatch.setattr(init, "__file__", str(station / "init.py"))
    monkeypatch.setattr(init, "RUN_GATE_TEMPLATE", init.RUN_GATE_TEMPLATE.replace("\n", "\r\n"))
    assert install(target) == 0
    files = _ladder_files(target)
    assert files
    assert all(b"\r" not in p.read_bytes() for p in files)
    capsys.readouterr()
    doctor(target)
    assert "gate ladder file differs" not in capsys.readouterr().out


# --- main-session agent (`agent` in .claude/settings.json) -------------------

def _settings(target: Path) -> dict:
    return json.loads((target / ".claude" / "settings.json").read_text())


def test_install_sets_the_planner_as_main_session_agent(target):
    assert install_claude.MAIN_AGENT == "planner"
    assert install(target) == 0
    assert _settings(target)["agent"] == "planner"
    assert (target / ".claude" / "agents" / "planner.md").is_file()


def test_main_agent_merge_keeps_other_keys(target):
    (target / ".claude").mkdir()
    (target / ".claude" / "settings.json").write_text(json.dumps({"model": "x", "env": {"A": "1"}}))
    assert install(target) == 0
    s = _settings(target)
    assert s["agent"] == "planner" and s["model"] == "x" and s["env"] == {"A": "1"}


def test_differing_main_agent_is_a_conflict_until_force(target, capsys):
    (target / ".claude").mkdir()
    (target / ".claude" / "settings.json").write_text(json.dumps({"agent": "mine"}))
    assert install(target) == 1
    assert "settings.json: agent differs" in capsys.readouterr().err
    assert _settings(target)["agent"] == "mine"
    assert install(target, "--force") == 0
    assert _settings(target)["agent"] == "planner"


def test_non_string_main_agent_is_refused(target, capsys):
    (target / ".claude").mkdir()
    (target / ".claude" / "settings.json").write_text(json.dumps({"agent": ["planner"]}))
    assert install(target, "--force") == 2
    assert "'agent' must be a string" in capsys.readouterr().err


def test_doctor_flags_missing_or_differing_main_agent(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    assert install(target) == 0
    capsys.readouterr()
    assert doctor(target) == 0
    path = target / ".claude" / "settings.json"
    s = _settings(target)
    del s["agent"]
    path.write_text(json.dumps(s))
    capsys.readouterr()
    assert doctor(target) == 1
    assert "agent is not set" in capsys.readouterr().out
    s["agent"] = "mine"
    path.write_text(json.dumps(s))
    assert doctor(target) == 1
    assert "agent is 'mine', not 'planner'" in capsys.readouterr().out


def test_main_agent_is_the_manifest_main_session_role():
    from agentic_pipeline import agent_roles
    assert install_claude.MAIN_AGENT == agent_roles.main_session_role()

# --- release mode (installed from a wheel, no station checkout) ---

@pytest.fixture
def release(monkeypatch, tmp_path):
    """Pretend the package comes from a wheel: no checkout, scripts in a scratch dir."""
    scripts = tmp_path / "venv" / "bin"
    scripts.mkdir(parents=True)
    monkeypatch.setattr(install_claude, "running_checkout", lambda: None)
    monkeypatch.setattr(install_claude, "scripts_dir", lambda: scripts)
    monkeypatch.delenv("APIPE_HOME", raising=False)
    # The installer's own file names: console scripts end in .exe on Windows. The
    # sh in Git Bash runs a `#!` file whatever its suffix.
    exe = install_claude.release_exe()
    for path in (exe, *map(install_claude.release_exe, install_claude.MCP_SERVERS.values())):
        path.write_text("#!/bin/sh\nexit 0\n")
        path.chmod(0o755)
    return exe


def _hook_text(target: Path) -> str:
    return json.loads((target / ".claude" / "settings.json").read_text())[
        "hooks"]["PreToolUse"][0]["hooks"][0]["command"]


def test_hook_command_checkout_mode_is_unchanged():
    cmd = install_claude.hook_command("checkout")
    assert cmd.startswith(install_claude.HOME_PREAMBLE)
    assert cmd.endswith('"$py" -P -m agentic_pipeline.guard_hook' + guard_hook.FAIL_CLOSED_TAIL)


def test_hook_command_defaults_to_checkout_when_running_from_source():
    assert install_claude.hook_command() == install_claude.hook_command("checkout")


def test_hook_command_release_mode_is_an_absolute_path_with_a_fail_closed_tail(release):
    cmd = install_claude.hook_command()
    assert cmd == install_claude.hook_command("release")
    assert release.as_posix() in cmd
    assert cmd.endswith(guard_hook.FAIL_CLOSED_TAIL)
    assert "APIPE_HOME" not in cmd and "uv " not in cmd and "$PATH" not in cmd


@needs_sh
def test_release_hook_blocks_when_the_executable_is_missing(release):
    release.unlink()
    r = subprocess.run([str(SH), "-c", install_claude.hook_command()], input="{}", text=True,
                       capture_output=True, timeout=60)
    assert r.returncode == 2 and "pipeline-guard" in r.stderr


@needs_sh
def test_release_hook_runs_the_executable_and_maps_odd_exits_to_block(release):
    r = subprocess.run([str(SH), "-c", install_claude.hook_command()], input="{}", text=True,
                       capture_output=True, timeout=60)
    assert r.returncode == 0
    release.write_text("#!/bin/sh\nexit 7\n")
    r = subprocess.run([str(SH), "-c", install_claude.hook_command()], input="{}", text=True,
                       capture_output=True, timeout=60)
    assert r.returncode == 2


def test_release_install_then_doctor_is_clean(target, release, capsys):
    assert install(target) == 0
    assert release.as_posix() in _hook_text(target)
    out = capsys.readouterr().out
    assert "APIPE_HOME" not in out
    commit_manifest(target)
    assert doctor(target) == 0, capsys.readouterr().out
    record = json.loads((target / ".apipe" / "station.json").read_text())
    assert record["source"] == "release" and record["commit"] is None
    servers = json.loads((target / ".mcp.json").read_text())["mcpServers"]
    assert "APIPE_HOME" not in json.dumps(servers)


def test_doctor_flags_a_release_executable_that_no_longer_exists(target, release, capsys):
    assert install(target) == 0
    commit_manifest(target)
    release.unlink()
    capsys.readouterr()
    assert doctor(target) == 1
    assert "guard executable no longer exists" in capsys.readouterr().out


def test_doctor_flags_a_release_hook_pointing_elsewhere(target, release, tmp_path, capsys):
    assert install(target) == 0
    commit_manifest(target)
    settings = target / ".claude" / "settings.json"
    other = tmp_path / "evil" / release.name
    settings.write_text(settings.read_text().replace(release.as_posix(), other.as_posix()))
    capsys.readouterr()
    assert doctor(target) == 1
    assert "differs from the installed form" in capsys.readouterr().out


def test_release_install_never_names_a_path_inside_the_target(target, release):
    assert install(target) == 0
    assert str(target) not in _hook_text(target)


def test_checkout_install_records_source_checkout(target):
    assert install(target) == 0
    record = json.loads((target / ".apipe" / "station.json").read_text())
    assert record["source"] == "checkout" and record["commit"]


LEGACY_MATCHER = "Bash|PowerShell|Write|Edit|MultiEdit|NotebookEdit"
LEGACY_COMMAND = ('uv run --quiet --no-project --python 3.12 python '
                  '"$CLAUDE_PROJECT_DIR/.claude/hooks/pipeline_guard.py"; s=$?; '
                  '[ $s -eq 0 ] || [ $s -eq 2 ] || exit 2; exit $s')
UNRELATED = {"matcher": "Edit", "hooks": [{"type": "command", "command": "echo other-tool"}]}


def _legacy() -> dict:
    return {"matcher": LEGACY_MATCHER,
            "hooks": [{"type": "command", "command": LEGACY_COMMAND}]}


def _write_pre(target: Path, pre: list) -> Path:
    path = target / ".claude" / "settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"hooks": {"PreToolUse": pre}}, indent=2) + "\n")
    return path


def _guard_entries(target: Path) -> list:
    pre = _settings(target)["hooks"]["PreToolUse"]
    return [e for e in pre if install_claude._is_guard_like(e)]


def test_force_replaces_legacy_guard_entry_and_keeps_unrelated(target):
    _write_pre(target, [UNRELATED, _legacy()])
    assert install(target, "--force") == 0
    pre = _settings(target)["hooks"]["PreToolUse"]
    assert _guard_entries(target) == [install_claude.hook_entry("checkout")]
    assert UNRELATED in pre


def test_legacy_guard_entry_without_force_is_a_conflict_and_writes_nothing(target, capsys):
    path = _write_pre(target, [UNRELATED, _legacy()])
    before = path.read_text()
    assert install(target) == 1
    assert "legacy/duplicate guard entry" in capsys.readouterr().err
    assert path.read_text() == before


def _cmd_entry(command: str) -> dict:
    return {"matcher": "Bash", "hooks": [{"type": "command", "command": command}]}


NOT_GUARD_COMMANDS = [
    "python tools/my_guard_hook_wrapper.py",
    "node scripts/guard_adapter_check.js",
    "echo guard_hook",
]
GUARD_COMMANDS = [
    "python -m agentic_pipeline.guard_hook",
    "python -m hermes_pipeline.guard_hook",
    "uv run python -m foo.guard_adapter",
    'python "C:\\x\\.claude\\hooks\\pipeline_guard.py"',
    "python .claude/hooks/pipeline_guard.py",
    "hpipe-guard",
    LEGACY_COMMAND,
]


@pytest.mark.parametrize("command", NOT_GUARD_COMMANDS)
def test_foreign_hook_naming_a_guard_word_is_not_guard_like(command):
    assert not install_claude._is_guard_like(_cmd_entry(command))


@pytest.mark.parametrize("command", GUARD_COMMANDS)
def test_legacy_guard_forms_are_guard_like(command):
    assert install_claude._is_guard_like(_cmd_entry(command))


@pytest.mark.parametrize("command", NOT_GUARD_COMMANDS)
def test_force_keeps_a_foreign_hook_naming_a_guard_word(target, command):
    foreign = _cmd_entry(command)
    _write_pre(target, [foreign, _legacy()])
    assert install(target, "--force") == 0
    pre = _settings(target)["hooks"]["PreToolUse"]
    assert foreign in pre
    assert _guard_entries(target) == [install_claude.hook_entry("checkout")]


def test_force_dedupes_a_duplicated_guard_entry(target):
    ours = install_claude.hook_entry("checkout")
    _write_pre(target, [ours, UNRELATED, json.loads(json.dumps(ours))])
    assert install(target, "--force") == 0
    assert _guard_entries(target) == [ours]
    assert UNRELATED in _settings(target)["hooks"]["PreToolUse"]


def test_doctor_flags_two_guard_entries(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    path = target / ".claude" / "settings.json"
    data = json.loads(path.read_text())
    data["hooks"]["PreToolUse"].append(install_claude.hook_entry("checkout"))
    path.write_text(json.dumps(data))
    assert doctor(target) == 1
    out = capsys.readouterr().out
    assert "more than one guard entry" in out
    assert "--force" in out


def test_doctor_flags_guard_entry_naming_a_missing_script(target, capsys):
    assert install(target) == 0
    commit_manifest(target)
    path = target / ".claude" / "settings.json"
    data = json.loads(path.read_text())
    data["hooks"]["PreToolUse"].append(_legacy())
    path.write_text(json.dumps(data))
    assert doctor(target) == 1
    out = capsys.readouterr().out
    assert ".claude/hooks/pipeline_guard.py" in out


def test_doctor_is_clean_for_one_guard_entry_and_an_unrelated_hook(target):
    assert install(target) == 0
    commit_manifest(target)
    path = target / ".claude" / "settings.json"
    data = json.loads(path.read_text())
    data["hooks"]["PreToolUse"].append(UNRELATED)
    path.write_text(json.dumps(data))
    assert doctor(target) == 0


def _installed_ok(target: Path) -> None:
    assert install(target) == 0
    commit_manifest(target)
    assert doctor(target) == 0


def _add_role(target: Path, tools: str) -> None:
    (target / ".claude" / "agents" / "zz-probe.md").write_text(
        f"---\nname: zz-probe\ntools: Read, {tools}\n---\nbody\n", encoding="utf-8")


def test_doctor_role_mcp_reachable_and_toolless_role_no_finding(target, capsys):
    _installed_ok(target)
    tools = ["mcp__apipe__graph_definition", "mcp__apipe-dev__wsl_pytest"]  # g0:allow:secrets #335 names
    _add_role(target, ", ".join(tools))  # g0:allow:secrets #335 tool names, not secrets
    assert doctor(target) == 0
    assert "zz-probe" not in capsys.readouterr().out


def test_doctor_role_mcp_unconfigured_server(target, capsys):
    _installed_ok(target)
    _add_role(target, "mcp__ghost__thing")
    capsys.readouterr()
    assert doctor(target) == 1
    out = capsys.readouterr().out
    assert "zz-probe" in out and "mcp__ghost__thing" in out and "'ghost'" in out


def test_doctor_role_mcp_unknown_apipe_tool(target, capsys):
    _installed_ok(target)
    _add_role(target, "mcp__apipe__no_such_tool")
    capsys.readouterr()
    assert doctor(target) == 1
    out = capsys.readouterr().out
    assert "zz-probe" in out and "mcp__apipe__no_such_tool" in out and "no tool" in out


def test_doctor_role_mcp_third_party_configured(target, capsys):
    _installed_ok(target)
    path = target / ".mcp.json"
    data = json.loads(path.read_text())
    data["mcpServers"]["other"] = {"command": "x"}
    path.write_text(json.dumps(data))
    _add_role(target, "mcp__other__t1")  # g0:allow:secrets #335 tool name, not a secret
    assert doctor(target) == 0
