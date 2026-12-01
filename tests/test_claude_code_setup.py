"""The Claude Code wiring: guard hook, settings, agents, MCP and rendered skills."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

from agentic_pipeline import guard_adapter, install_claude

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / ".claude" / "agents"
ROLES = {"planner", "researcher", "spec-verifier", "backend-worker",
         "frontend-worker", "qa-judge", "designer"}
READ_ONLY = {"planner", "researcher", "spec-verifier"}
WRITE_TOOLS = {"Edit", "Write", "NotebookEdit"}


def _run_hook(payload: object, *, env_extra: dict[str, str] | None = None,
              cwd: Path = ROOT, main_thread: bool = False) -> subprocess.CompletedProcess[str]:
    """Run the packaged guard (`python -m agentic_pipeline.guard_hook`) on a payload.

    Payloads are subagent calls (``agent_id`` set) unless ``main_thread`` is true, so the
    main-thread fence (#311) does not refuse the rules under test by accident.
    """
    env = {k: v for k, v in os.environ.items()
           if k not in {"PIPELINE_GUARD_DISABLE", "HERMES_KANBAN_WORKSPACE"}}  # g0:allow:secrets #146 env var name, not a credential
    env["PYTHONPATH"] = str(ROOT / "src")
    env.update(env_extra or {})
    if isinstance(payload, dict) and not main_thread:
        payload = {"agent_id": "t1", **payload}
    return subprocess.run(
        [sys.executable, "-m", "agentic_pipeline.guard_hook"],
        input=payload if isinstance(payload, str) else json.dumps(payload),
        capture_output=True, text=True, env=env, cwd=cwd, timeout=60,
    )


def _shell(command: str, tool: str = "Bash") -> dict[str, object]:
    return {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(ROOT)}


@pytest.mark.parametrize("tool", ["Bash", "PowerShell"])
@pytest.mark.parametrize("command", [
    "git push origin main",
    "git push origin HEAD:main",
    "git push",
    # Forms the first review found passing (options before the remote, a
    # forced or fully qualified refspec, git's own -C, a trailing separator,
    # line continuations).
    "git push -u origin main",
    "git push --force origin main",
    "git push origin +main",
    "git push origin refs/heads/main",
    "git -C . push origin main",
    "git push origin main; echo hi",
    "git push origin `\nmain",
    "git push origin \\\nmain",
    "git push --all origin",
])
def test_hook_blocks_default_branch_and_ambiguous_pushes(tool: str, command: str) -> None:
    proc = _run_hook(_shell(command, tool))
    assert proc.returncode == 2, proc.stderr
    assert "[G-A]" in proc.stderr


def test_hook_resolves_the_workspace_from_a_subdirectory_cwd(tmp_path: Path) -> None:
    """A session that `cd`-ed into src/ is still fenced to the whole work tree."""
    for command in (f'git -C "{tmp_path}" status', f"cd {tmp_path.as_posix()} && git status",
                    "git -C C:/Windows status" if sys.platform == "win32"
                    else "git -C /etc status"):
        payload = {"tool_name": "Bash", "tool_input": {"command": command},
                   "cwd": str(ROOT / "src")}
        proc = _run_hook(payload, cwd=ROOT / "src")
        assert proc.returncode == 2, (command, proc.stderr)
        assert "[G-B3]" in proc.stderr


def test_push_gates_diff_the_ref_being_pushed() -> None:
    pipeline_guard = guard_adapter
    assert pipeline_guard.pushed_source("git push origin other:refs/heads/other") == "other"
    assert pipeline_guard.pushed_source("git push -u origin feat/x") == "feat/x"
    assert pipeline_guard.pushed_source("git push origin +feat/x") == "feat/x"
    assert pipeline_guard.pushed_source("git push origin HEAD:refs/heads/x") == "HEAD"
    assert pipeline_guard.is_push("git -c core.x=1 push origin feat/x")
    assert not pipeline_guard.is_push("git commit -m 'push docs'")
    assert not pipeline_guard.is_push("git stash push -m wip")


def test_hook_timeout_exceeds_the_worst_case_push_gate_time() -> None:
    pipeline_guard = guard_adapter
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    timeout = settings["hooks"]["PreToolUse"][0]["hooks"][0]["timeout"]
    worst = 30 + 20 + 120 + len(pipeline_guard.PUSH_GATES) * pipeline_guard.GATE_TIMEOUT_S
    assert timeout > worst


def test_hook_blocks_destructive_sql_on_a_non_test_database() -> None:
    proc = _run_hook(_shell('psql -c "DROP DATABASE prod_orders"'))  # db-guard:allow:db-name-guard #146 fixture the guard must refuse
    assert proc.returncode == 2
    assert "[G-C]" in proc.stderr


def test_hook_blocks_git_aimed_outside_the_workspace(tmp_path: Path) -> None:
    proc = _run_hook(_shell(f'git -C "{tmp_path}" status'))
    assert proc.returncode == 2
    assert "[G-B3]" in proc.stderr


def test_hook_blocks_a_write_to_an_installed_profile_skill() -> None:
    payload = {"tool_name": "Write", "cwd": str(ROOT), "tool_input": {
        "file_path": "/home/u/.hermes/profiles/qa-judge/skills/gatekeeper/SKILL.md"}}
    proc = _run_hook(payload)
    assert proc.returncode == 2
    assert "[G-D]" in proc.stderr


@pytest.mark.parametrize("payload", [
    _shell("git status"),
    _shell("uv run pytest -q tests/test_g0.py"),
    {"tool_name": "Edit", "cwd": str(ROOT),
     "tool_input": {"file_path": str(ROOT / "src" / "agentic_pipeline" / "g0.py")}},
    {"tool_name": "Read", "cwd": str(ROOT), "tool_input": {"file_path": "README.md"}},
])
def test_hook_allows_ordinary_calls(payload: dict[str, object]) -> None:
    proc = _run_hook(payload)
    assert proc.returncode == 0, proc.stderr


def test_hook_fails_closed_on_an_unreadable_payload() -> None:
    assert _run_hook("{not json").returncode == 2
    assert _run_hook({"tool_name": "Bash", "tool_input": ["x"]}).returncode == 2


def test_hook_fails_closed_on_a_non_string_command() -> None:
    proc = _run_hook({"tool_name": "Bash", "tool_input": {"command": 7}, "cwd": str(ROOT)})
    assert proc.returncode == 2


def test_the_documented_bypass_disables_the_hook() -> None:
    proc = _run_hook(_shell("git push origin main"), env_extra={"PIPELINE_GUARD_DISABLE": "1"})  # g0:allow:secrets #146 env var name, not a credential
    assert proc.returncode == 0


def test_push_gates_block_a_branch_that_adds_a_secret(tmp_path: Path) -> None:
    """A feature push runs the diff gates; a committed fake key is refused."""
    pipeline_guard = guard_adapter
    if subprocess.run(["uv", "--version"], capture_output=True).returncode != 0:
        pytest.skip("uv is not on PATH")

    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True,
                   capture_output=True)

    def git(*args: str) -> None:
        subprocess.run(["git", *args], cwd=work, check=True, capture_output=True)

    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    # The pushed repository's own vendored runner is what the hook runs.
    shutil.copytree(ROOT / ".apipe" / "pipeline", work / ".apipe" / "pipeline",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (work / "README.md").write_text("x\n")
    git("add", ".")
    git("commit", "-qm", "base")
    git("push", "-q", "origin", "HEAD:refs/heads/main")
    git("checkout", "-qb", "feat")
    key = "AKIA" + "ABCDEFGHIJKLMNOP"  # assembled so this file holds no literal key
    (work / "config.py").write_text(f'AWS_KEY = "{key}"\n')
    git("add", ".")
    git("commit", "-qm", "add key")

    import os
    os.environ["APIPE_PUSH_BASE"] = "main"
    try:
        failures = pipeline_guard.push_gate_failures(str(work))
    finally:
        del os.environ["APIPE_PUSH_BASE"]
    assert any(f.startswith("[secrets]") for f in failures), failures

    # The same push, located from the command rather than the session cwd (below).
    _assert_push_directory(pipeline_guard, work, tmp_path)


def test_first_push_in_a_master_default_repo_diffs_against_master(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#307: no PR and no origin/main; the base is the repo's own default branch."""
    pipeline_guard = guard_adapter
    if subprocess.run(["uv", "--version"], capture_output=True).returncode != 0:
        pytest.skip("uv is not on PATH")
    monkeypatch.delenv("APIPE_PUSH_BASE", raising=False)

    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "-q", "--bare", "-b", "master", str(origin)], check=True)
    seed = tmp_path / "seed"
    subprocess.run(["git", "init", "-q", "-b", "master", str(seed)], check=True)

    def git(cwd: Path, *args: str) -> None:
        subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)

    git(seed, "config", "user.email", "t@example.invalid")
    git(seed, "config", "user.name", "t")
    shutil.copytree(ROOT / ".apipe" / "pipeline", seed / ".apipe" / "pipeline",
                    ignore=shutil.ignore_patterns("__pycache__"))
    (seed / ".apipe" / "pipeline.yaml").write_text(
        "version: 1\nrepo: { owner: o, name: n, default_branch: master }\n", encoding="utf-8")
    (seed / "README.md").write_text("x\n")
    git(seed, "add", ".")
    git(seed, "commit", "-qm", "base")
    git(seed, "push", "-q", str(origin), "HEAD:refs/heads/master")

    work = tmp_path / "work"
    subprocess.run(["git", "clone", "-q", str(origin), str(work)], check=True,
                   capture_output=True)
    git(work, "config", "user.email", "t@example.invalid")
    git(work, "config", "user.name", "t")
    git(work, "checkout", "-qb", "feat")
    (work / "notes.md").write_text("harmless\n")
    git(work, "add", ".")
    git(work, "commit", "-qm", "feat")

    assert pipeline_guard._push_base(str(work)) == "master"
    assert pipeline_guard.push_gate_failures(str(work)) == []


def _assert_push_directory(pipeline_guard: object, work: Path, tmp_path: Path) -> None:
    assert pipeline_guard.push_directory(f'git -C "{work}" push origin feat', "/elsewhere") == str(work)
    assert pipeline_guard.push_directory(f"cd {work} && git push origin feat", "/elsewhere") == str(work)
    assert pipeline_guard.push_directory("git push origin feat", str(work)) == str(work)
    # A directory that is not a pipeline repository has no gates to run.
    assert pipeline_guard.push_gate_failures(str(tmp_path)) == []


def _import_adapter() -> object:
    return guard_adapter


def test_push_directory_falls_back_to_cwd_for_a_missing_target(tmp_path: Path) -> None:
    """#316: a cd target that does not exist must not crash the hook (a false refusal)."""
    pipeline_guard = _import_adapter()
    missing = tmp_path / "does-not-exist"
    cmd = f"cd {missing.as_posix()} && git push origin HEAD:refs/heads/feat"
    assert pipeline_guard.push_directory(cmd, str(tmp_path)) == str(tmp_path)
    assert pipeline_guard.push_directory(f"git -C {missing.as_posix()} push origin feat",
                                         str(tmp_path)) == str(tmp_path)


def test_push_directory_converts_git_bash_drive_paths_on_windows(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """#316: on Windows, ``cd /c/...`` names the drive, as G-B3's resolver reads it."""
    pipeline_guard = _import_adapter()
    seen = {}

    def fake(target: str, windows: bool) -> str:
        seen["args"] = (target, windows)
        return str(tmp_path) if target == "/c/Users/x/repo" else target

    # The adapter loads the plugin afresh on each call, so stub the loader.
    stub = types.SimpleNamespace(_msys_drive_path=fake)
    monkeypatch.setattr(pipeline_guard, "_load_plugin", lambda: stub)
    cmd = "cd /c/Users/x/repo && git push origin HEAD:refs/heads/feat"
    assert pipeline_guard.push_directory(cmd, "/elsewhere") == str(tmp_path)
    # The Windows flag is the host's, exactly as G-B3's resolver passes it.
    assert seen["args"] == ("/c/Users/x/repo", os.name == "nt")


def test_msys_drive_path_spelling() -> None:
    plugin = _import_adapter()._load_plugin()
    assert plugin._msys_drive_path("/c/Users/x", True) == "C:/Users/x"
    assert plugin._msys_drive_path("/c/Users/x", False) == "/c/Users/x"


def test_settings_wire_the_hook_and_the_mcp_server() -> None:
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    (entry,) = settings["hooks"]["PreToolUse"]
    assert set(entry["matcher"].split("|")) >= {"Bash", "PowerShell", "Write", "Edit"}
    (hook,) = entry["hooks"]
    assert "agentic_pipeline.guard_hook" in hook["command"]
    mcp = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))
    assert mcp["mcpServers"]["apipe"]["args"][-1] == "apipe-mcp"
    penpot = mcp["mcpServers"]["penpot"]
    assert penpot["url"].endswith("/mcp/stream?userToken=${PENPOT_MCP_KEY}")
    assert settings["env"]["IMPECCABLE_LIVE_COPY_AGENT"] == "chat"  # g0:allow:secrets design-workflow env var name and value "chat", not a credential
    for event in ("SessionStart", "PostToolUse", "Stop"):
        commands = [h["command"] for e in settings["hooks"][event] for h in e["hooks"]]
        assert any("impeccable/scripts/impeccable" in c and c.endswith("hook")
                   for c in commands), event


def test_this_repo_runs_the_installed_guard_and_nothing_else() -> None:
    """Drift guard (#484): one PreToolUse guard entry, the checkout-mode install, no dev hook."""
    settings = json.loads((ROOT / ".claude" / "settings.json").read_text(encoding="utf-8"))
    (entry,) = settings["hooks"]["PreToolUse"]  # a second guard entry fails the unpack
    assert entry["matcher"] == install_claude.HOOK_MATCHER
    (hook,) = entry["hooks"]
    assert hook["command"] == install_claude.hook_command("checkout")
    assert settings["agent"] == "planner"
    assert "mcp__apipe" in settings["permissions"]["allow"]
    servers = json.loads((ROOT / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert servers["apipe"] == install_claude.mcp_entry("apipe-mcp", "checkout")
    assert servers["apipe-dev"] == install_claude.mcp_entry("apipe-dev-mcp", "checkout")
    assert not (ROOT / ".claude" / "hooks" / "pipeline_guard.py").exists()


def _frontmatter(path: Path) -> dict[str, str]:
    match = re.match(r"---\n(.*?)\n---\n", path.read_text(encoding="utf-8"), re.DOTALL)
    assert match, f"{path.name} has no frontmatter"
    return dict(line.split(": ", 1) for line in match.group(1).splitlines())


def test_agents_define_the_canonical_roles_with_least_privilege() -> None:
    # impeccable-* are vendored upstream subagents (skills/impeccable/VENDORED.md).
    found = {p.stem: _frontmatter(p) for p in AGENTS.glob("*.md")
             if not p.stem.startswith("impeccable-")}
    assert set(found) == ROLES
    assert list(AGENTS.glob("impeccable-*.md")), "vendored impeccable agents missing"
    from agentic_pipeline import agent_roles

    main = agent_roles.main_session_role()
    spec = agent_roles.load_manifest()[main]["main_session"]
    for role, meta in found.items():
        assert meta["name"] == role
        # split on commas outside parentheses so Agent(a, b) is one token
        tokens = [t.strip() for t in re.split(r",(?![^()]*\))", meta["tools"])]
        delegations = [t for t in tokens if t.startswith("Agent(")]
        tools = set(tokens) - set(delegations)
        assert "Agent" not in tools and "Task" not in tools, f"{role} can delegate"
        if role == main:
            assert len(delegations) == 1 and delegations[0].endswith(")"), role
            names = [n.strip() for n in delegations[0][len("Agent("):-1].split(",")]
            assert names == spec["delegates_to"], role
            allowed = {agent_roles._claude_tool(t) for t in spec["tools"]}
            held = tools & (WRITE_TOOLS | {"Bash", "PowerShell"})
            assert held <= allowed, f"{role} holds unlisted tools {held - allowed}"
        else:
            assert not delegations, f"{role} can delegate"
            if role in READ_ONLY:
                assert not tools & (WRITE_TOOLS | {"Bash", "PowerShell"}), role
        if role == "qa-judge":
            assert not tools & WRITE_TOOLS


def test_designer_has_no_shell_or_network_tools() -> None:
    tools = {t.strip() for t in _frontmatter(AGENTS / "designer.md")["tools"].split(",")}
    builtin = {t for t in tools if not t.startswith("mcp__")}
    mcp = tools - builtin
    assert builtin == {"Read", "Grep", "Glob", "Write", "Edit"}  # no Bash, WebFetch, WebSearch
    assert not any("apipe-dev" in t for t in tools)
    browser = {f"mcp__Claude_Browser__{n}" for n in ("navigate", "get_page_text", "read_page", "computer", "resize_window")}  # g0:allow:secrets #311 tool names, not secrets
    assert any(t.startswith("mcp__penpot__") for t in mcp), "designer should hold Penpot tools"
    assert all(t.startswith(("mcp__penpot__", "mcp__apipe__")) or t in browser for t in mcp), sorted(mcp)  # nothing else


def test_committed_config_holds_only_the_penpot_key_placeholder() -> None:
    tracked = subprocess.run(["git", "ls-files", "*.json", "*.yaml", "*.yml", "*.md"],
                             cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()
    matched = 0
    for name in tracked:
        path = ROOT / name
        if not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for match in re.finditer(r"userToken=([^\s\"&`)]+)", text):
            matched += 1
            assert match.group(1) in {"${PENPOT_MCP_KEY}", "...", "YOUR_MCP_KEY"}, f"literal token in {name}"
    assert matched, "no tracked file carries a userToken= reference; the scan is vacuous"


PENPOT_2_19_1_COMMIT = "5e5722dfe7f2f92c5b9a10d74ef7030bd641b2b7"  # g0:allow:secrets #193 public git commit sha of penpot tag 2.19.1, not a credential


def test_penpot_compose_has_vendored_provenance() -> None:
    text = (ROOT / "tools" / "penpot" / "upstream" / "VENDORED.md").read_text(encoding="utf-8")
    assert re.search(r"^source: https://github\.com/penpot/penpot$", text, re.M)
    assert re.search(rf"^commit: {PENPOT_2_19_1_COMMIT}$", text, re.M)
    assert "2.19.1" in text


def test_penpot_vendored_dir_holds_only_vendored_content_and_is_listed() -> None:
    import yaml
    config = yaml.safe_load((ROOT / ".apipe" / "pipeline.yaml").read_text(encoding="utf-8"))
    assert "tools/penpot/upstream" in config["vendored"]
    names = {p.name for p in (ROOT / "tools" / "penpot" / "upstream").iterdir()}
    assert names == {"VENDORED.md", "docker-compose.yaml"}
    up = (ROOT / "tools" / "penpot" / "up.sh").read_text(encoding="utf-8")
    assert "upstream/docker-compose.yaml" in up


def _designer_write(path: str, tool: str = "Write", agent: str | None = "designer") -> dict[str, object]:
    payload: dict[str, object] = {"tool_name": tool, "cwd": str(ROOT), "tool_input": {"file_path": path}}
    if agent:
        payload["agent_type"] = agent
    return payload


@pytest.mark.parametrize("path", [
    "design/tokens/color.json", "PRODUCT.md", "DESIGN.md", str(ROOT / "design" / "frames" / "a.png"),
])
def test_designer_may_write_inside_its_scope(path: str) -> None:
    assert _run_hook(_designer_write(path)).returncode == 0


@pytest.mark.parametrize("path", [
    "src/app.tsx", "README.md", "design", "design/../src/x.py", "docs/DESIGN.md",
    "../outside.md", ".claude/settings.json",
])
def test_designer_write_outside_its_scope_is_blocked(path: str) -> None:
    proc = _run_hook(_designer_write(path, tool="Edit"))
    assert proc.returncode == 2
    assert "designer may write only" in proc.stderr


def test_designer_scope_does_not_bind_other_agents_or_the_main_session(tmp_path: Path) -> None:
    assert _run_hook(_designer_write("src/app.tsx", agent="backend-worker")).returncode == 0
    # No agent_id: a main-session call. The fence looks only at a git work tree, so aim it
    # at a directory that is none (a main-session write inside this tree is refused by it).
    nogit = {"CLAUDE_PROJECT_DIR": str(tmp_path)}
    assert _run_hook(_designer_write("src/app.tsx", agent=None), main_thread=True,
                     env_extra=nogit).returncode == 0


def test_rendered_skills_match_their_sources() -> None:
    proc = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "sync_claude_skills.py"), "--check"],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, (
        f"{proc.stderr}\nrun `python scripts/sync_claude_skills.py`"
    )
    rendered = {p.parent.name for p in (ROOT / ".claude" / "skills").glob("*/SKILL.md")}
    assert "repo-graph" in rendered
    assert not rendered & {"gatekeeper", "pipeline-intake", "pipeline-worker"}


def test_rendered_skills_carry_the_reference_files_they_cite() -> None:
    rendered = ROOT / ".claude" / "skills"
    for skill in rendered.glob("*/SKILL.md"):
        body = skill.read_text(encoding="utf-8")
        for rel in re.findall(r"\breferences/[\w./-]+\.md\b", body):
            assert (skill.parent / rel).is_file(), f"{skill.parent.name} cites missing {rel}"


def test_vendored_skills_are_rendered_byte_for_byte() -> None:
    vendored = sorted(
        p.parent for p in (ROOT / "skills").glob("*/VENDORED.md")
    )
    assert {p.name for p in vendored} >= {"impeccable", "emil-design-eng"}
    for source in vendored:
        rendered = ROOT / ".claude" / "skills" / source.name
        for src in source.rglob("*"):
            if not src.is_file() or src.name == "VENDORED.md":
                continue
            dst = rendered / src.relative_to(source)
            assert dst.is_file(), f"{dst} missing"
            assert dst.read_bytes() == src.read_bytes(), f"{dst} differs from {src}"
        notice = (rendered / "VENDORED.md").read_text(encoding="utf-8")
        assert "Generated from" in notice
    launcher = ROOT / ".claude" / "skills" / "impeccable" / "scripts" / "impeccable"
    assert b"\r\n" not in launcher.read_bytes(), "launcher must keep LF endings"
