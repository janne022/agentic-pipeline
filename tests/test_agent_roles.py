"""The canonical agent-role manifest and its Claude renderer."""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from agentic_pipeline import agent_roles as ar
from agentic_pipeline import feature_surfaces

ROOT = Path(__file__).resolve().parents[1]
AGENTS = ROOT / ".claude" / "agents"


def _copy_data(tmp_path: Path) -> Path:
    dest = tmp_path / "data"
    shutil.copytree(ar.DATA, dest)
    return dest / "manifest.json"


def _mutate(tmp_path: Path, fn) -> Path:
    manifest = _copy_data(tmp_path)
    raw = json.loads(manifest.read_text(encoding="utf-8"))
    fn(raw["roles"])
    manifest.write_text(json.dumps(raw), encoding="utf-8")
    return manifest


def _role(roles: list, name: str) -> dict:
    return next(r for r in roles if r["name"] == name)


def test_six_required_roles_present() -> None:
    assert set(ar.load_manifest()) >= set(ar.REQUIRED_ROLES)
    assert len(ar.REQUIRED_ROLES) == 6


def test_workers_cannot_delegate() -> None:
    roles = ar.load_manifest()
    for name in ("backend-worker", "frontend-worker"):
        assert roles[name]["may_delegate"] is False
        assert not ar.DELEGATE_TOOLS & set(roles[name]["tools"])


@pytest.mark.parametrize("name", ["backend-worker", "frontend-worker"])
def test_workers_run_focused_tests_before_pushing(name: str) -> None:
    """Owner rule (2026-11-21): a worker runs and fixes its own focused tests
    before it pushes; CI's full suite is not the worker's first test run."""
    body = " ".join((ar.DATA / f"{name}.md").read_text(encoding="utf-8").split())
    assert "run the focused tests yourself" in body
    assert "Do not push to let CI find failures" in body
    assert "exact command and its pass/fail counts" in body
    rendered = " ".join((AGENTS / f"{name}.md").read_text(encoding="utf-8").split())
    assert "run the focused tests yourself" in rendered


@pytest.mark.parametrize("name", ["spec-verifier", "qa-judge"])
def test_reviewers_are_read_only(name: str) -> None:
    role = ar.load_manifest()[name]
    assert role["access"] == "read-only"
    assert not ar.WRITE_TOOLS & set(role["tools"])


def test_model_binding_is_empty() -> None:
    assert all(r["model_binding"] == "" for r in ar.load_manifest().values())


def test_render_matches_checked_in_files() -> None:
    assert ar.drift(AGENTS) == []


def test_check_detects_drift(tmp_path: Path) -> None:
    for name in ar.REQUIRED_ROLES:
        shutil.copy(AGENTS / f"{name}.md", tmp_path / f"{name}.md")
    (tmp_path / "planner.md").write_text("stale\n", encoding="utf-8")
    assert ar.drift(tmp_path) == ["planner.md"]
    assert ar.main(["--check", "--target", str(tmp_path)]) == 1


def test_extra_agents_untouched(tmp_path: Path) -> None:
    (tmp_path / "designer.md").write_text("mine\n", encoding="utf-8")
    assert ar.main(["--target", str(tmp_path)]) == 0
    assert (tmp_path / "designer.md").read_text(encoding="utf-8") == "mine\n"
    assert ar.main(["--check", "--target", str(tmp_path)]) == 0


def test_missing_role_refused(tmp_path: Path) -> None:
    manifest = _mutate(tmp_path, lambda roles: roles.remove(_role(roles, "qa-judge")))
    with pytest.raises(ar.RoleError, match="qa-judge"):
        ar.load_manifest(manifest)


def test_unknown_tool_fails_closed(tmp_path: Path) -> None:
    manifest = _mutate(tmp_path, lambda roles: _role(roles, "planner")["tools"].append("Teleport"))
    with pytest.raises(ar.RoleError, match="Teleport"):
        ar.load_manifest(manifest)


@pytest.mark.parametrize("short,full", [
    ("dev:wsl_pytest", "mcp__apipe-dev__wsl_pytest"),  # g0:allow:secrets #311 tool name, not a secret
    ("penpot:execute_code", "mcp__penpot__execute_code"),
    ("browser:navigate", "mcp__Claude_Browser__navigate"),  # g0:allow:secrets #311 tool name, not a secret
    ("Read", "Read"),
])
def test_claude_tool_prefix_mapping(short: str, full: str) -> None:
    assert ar._claude_tool(short) == full


@pytest.mark.parametrize("bad", ["foo:bar", "penpot:", "browser:", "dev:", "penpot:a-b",
                                 "browser:a b", "penpot:x:y", "mcp__penpot__x"])
def test_bad_mcp_shorthand_refused(tmp_path: Path, bad: str) -> None:
    manifest = _mutate(tmp_path, lambda roles: _role(roles, "designer")["tools"].append(bad))
    with pytest.raises(ar.RoleError, match="cannot be represented"):
        ar.load_manifest(manifest)


def test_designer_and_frontend_worker_render_mcp_tools() -> None:
    roles = ar.load_manifest()
    designer = ar.render(roles["designer"], "body\n")
    assert "mcp__penpot__execute_code" in designer
    for name in ("navigate", "get_page_text", "read_page", "computer", "resize_window"):
        assert f"mcp__Claude_Browser__{name}" in designer  # g0:allow:secrets #311 tool name, not a secret
    assert "javascript_tool" not in designer
    front = ar.render(roles["frontend-worker"], "body\n")
    assert "mcp__Claude_Browser__navigate" in front  # g0:allow:secrets #311 tool name, not a secret
    assert "mcp__Claude_Browser__browser_batch" in front  # g0:allow:secrets #311 tool name, not a secret
    assert "javascript_tool" not in front


def test_read_only_with_write_tool_refused(tmp_path: Path) -> None:
    manifest = _mutate(tmp_path, lambda roles: _role(roles, "qa-judge")["tools"].append("Edit"))
    with pytest.raises(ar.RoleError, match="write tool"):
        ar.load_manifest(manifest)


def test_delegation_refused(tmp_path: Path) -> None:
    manifest = _mutate(tmp_path, lambda roles: _role(roles, "backend-worker").update(may_delegate=True))
    with pytest.raises(ar.RoleError, match="may_delegate"):
        ar.load_manifest(manifest)


def test_unknown_access_refused(tmp_path: Path) -> None:
    manifest = _mutate(tmp_path, lambda roles: _role(roles, "planner").update(access="admin"))
    with pytest.raises(ar.RoleError, match="access"):
        ar.load_manifest(manifest)


def test_model_name_in_binding_refused(tmp_path: Path) -> None:
    manifest = _mutate(tmp_path, lambda roles: _role(roles, "planner").update(model_binding="x"))
    with pytest.raises(ar.RoleError, match="model_binding"):
        ar.load_manifest(manifest)


def test_main_reports_refusal_with_exit_2(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    manifest = _mutate(tmp_path, lambda roles: roles.clear())
    monkeypatch.setattr(ar, "DATA", manifest.parent)
    assert ar.main(["--check", "--target", str(tmp_path)]) == 2


def test_every_role_holds_every_apipe_mcp_tool() -> None:
    from agentic_pipeline.mcp_server import TOOLS

    names = {t["name"] for t in TOOLS}
    assert {"graph_definition", "graph_references", "decisions_get"} <= names
    for role_name, role in ar.load_manifest().items():
        rendered = {ar._claude_tool(t) for t in role["tools"]}
        missing = {f"mcp__apipe__{n}" for n in names} - rendered
        assert not missing, f"{role_name} lacks {sorted(missing)}"
        assert not any(t.startswith("mcp__apipe-dev__") and "graph" in t for t in rendered)


def test_render_lists_apipe_tools_in_frontmatter() -> None:
    text = ar.render_all(optional=True)["planner"]
    tools_line = next(line for line in text.splitlines() if line.startswith("tools:"))
    assert "mcp__apipe__graph_references" in tools_line
    assert "apipe:" not in tools_line


def test_every_role_prompt_mentions_the_graph_tools() -> None:
    for name in (*ar.REQUIRED_ROLES, "designer"):
        body = " ".join((ar.DATA / f"{name}.md").read_text(encoding="utf-8").split())
        assert "decisions_list" in body, name
        assert "no snapshot" in body, name
        if name != "designer" and name != "researcher":
            assert "graph_references" in body, name


def test_unknown_apipe_shorthand_is_not_expanded_silently(tmp_path: Path) -> None:
    manifest = _mutate(tmp_path, lambda roles: _role(roles, "planner")["tools"].append("apipe:"))
    with pytest.raises(ar.RoleError, match="cannot be represented"):
        ar.load_manifest(manifest)


@pytest.mark.parametrize("name", [*ar.REQUIRED_ROLES, "designer"])
def test_role_prompts_reference_no_pipeline_repo_only_files(name: str) -> None:
    """`install claude` copies roles into a target that has no skills/, docs/ or src/agentic_pipeline/."""
    body = (ar.DATA / f"{name}.md").read_text(encoding="utf-8")
    for prefix in ("skills/", "docs/", "src/agentic_pipeline/", "plugins/", "scripts/"):  # g0:allow:secrets docs/decisions/agentic-pipeline-rename.md: package path, not a secret
        assert prefix not in body, f"{name}.md references {prefix}"


# --- the main-session role (Claude Code `agent` setting) ---------------------

MAIN_TOOLS = {"Bash", "Edit", "Write"}
DELEGATES = {"researcher", "spec-verifier", "backend-worker", "frontend-worker",
             "qa-judge", "designer"}


def _frontmatter_tools(text: str) -> str:
    line = next(ln for ln in text.splitlines() if ln.startswith("tools: "))
    return line[len("tools: "):]


def test_planner_is_the_only_main_session_role() -> None:
    roles = ar.load_manifest()
    assert [n for n, r in roles.items() if r.get("main_session")] == ["planner"]
    assert ar.main_session_role() == "planner"


def test_planner_role_tools_stay_read_only() -> None:
    """Headless/kanban runs use `tools`, which stay read-only; only the rendered
    Claude agent file gains the main-session tools."""
    from agentic_pipeline.claude_adapter import role_configuration
    role = ar.load_manifest()["planner"]
    assert role["access"] == "read-only"
    assert not (ar.WRITE_TOOLS | ar.DELEGATE_TOOLS) & set(role["tools"])
    conf = role_configuration("planner")
    assert not {"Edit", "Write", "Agent"} & set(conf["builtin_tools"])


def test_rendered_planner_can_orchestrate_as_main_session() -> None:
    text = ar.render_all()["planner"]
    tools = _frontmatter_tools(text)
    for t in MAIN_TOOLS:
        assert f", {t}," in f", {tools},"
    assert "mcp__apipe-dev__pr_state" in tools
    agent = tools[tools.index("Agent("):]
    agent = agent[len("Agent("):agent.index(")")]
    names = {n.strip() for n in agent.split(",")}
    assert DELEGATES <= names
    assert "planner" not in names and "general-purpose" not in names
    assert (AGENTS / "planner.md").read_text(encoding="utf-8").replace("\r\n", "\n") == text


def test_other_roles_render_without_main_session_tools() -> None:
    for name, text in ar.render_all().items():
        if name != "planner":
            assert "Agent(" not in _frontmatter_tools(text)


def test_planner_body_states_what_the_main_session_may_do() -> None:
    body = " ".join((ar.DATA / "planner.md").read_text(encoding="utf-8").split())
    assert "When you are the main session" in body
    assert "Do not edit files in the repository yourself" in body
    assert "When you were spawned as a subagent" in body
    assert "bounded final report" in body


def test_planner_dispatches_through_tickets() -> None:
    # #397: the ticket is the only channel between the planner and its subagents
    body = " ".join((ar.DATA / "planner.md").read_text(encoding="utf-8").split())
    assert "apipe ticket new" in body
    assert "apipe ticket brief" in body
    assert "apipe ticket check-report" in body
    assert "do not fill the gaps yourself" in body


def _main(roles: list, name: str = "planner") -> dict:
    return _role(roles, name)["main_session"]


def test_second_main_session_role_refused(tmp_path: Path) -> None:
    manifest = _mutate(tmp_path, lambda roles: _role(roles, "researcher").update(
        main_session={"tools": ["Bash"], "delegates_to": ["qa-judge"]}))
    with pytest.raises(ar.RoleError, match="main_session"):
        ar.load_manifest(manifest)


@pytest.mark.parametrize("bad", ["planner", "general-purpose", "nobody", "a, b"])
def test_bad_delegate_refused(tmp_path: Path, bad: str) -> None:
    manifest = _mutate(tmp_path, lambda roles: _main(roles)["delegates_to"].append(bad))
    with pytest.raises(ar.RoleError, match="delegates_to"):
        ar.load_manifest(manifest)


@pytest.mark.parametrize("bad", ["Agent", "Task", "Nope"])
def test_bad_main_session_tool_refused(tmp_path: Path, bad: str) -> None:
    manifest = _mutate(tmp_path, lambda roles: _main(roles)["tools"].append(bad))
    with pytest.raises(ar.RoleError, match="main_session"):
        ar.load_manifest(manifest)


# --- apipe commands named in role bodies (#624, #335) ------------------------

_COMMAND_RE = re.compile(
    r"(?:`|^[ \t]*)(?:uv run )?apipe\s+([a-z][a-z0-9-]*)(?:\s+([a-z][a-z0-9-]*))?",
    re.MULTILINE)

# command -> the one role that names it
ADVISORY = {
    "advise": "planner",
    "conventions": "backend-worker",
    "deps scan": "backend-worker",
    "impact": "qa-judge",
    "probe facts": "planner",
    "spec lint": "planner",
    "ux-report": "frontend-worker",
    "worktrees": "planner",
}


def _unknown_commands(body: str, ids: set[str]) -> list[str]:
    groups = {i.split()[0] for i in ids if " " in i}
    bad = []
    for first, second in _COMMAND_RE.findall(body.replace("\r\n", "\n")):
        if first in groups and second:
            command = f"{first} {second}"
            if command not in ids:
                bad.append(command)
        elif first not in ids and first not in groups:
            bad.append(first)
    return bad


def _command_ids() -> set[str]:
    return {i.removeprefix("cli:") for i in feature_surfaces.cli_call_ids()}


def test_role_files_name_only_existing_apipe_commands() -> None:
    ids = _command_ids()
    for path in sorted(ar.DATA.glob("*.md")):
        assert _unknown_commands(path.read_text(encoding="utf-8"), ids) == [], path.name


@pytest.mark.parametrize("body,found", [
    ("Run `apipe frobnicate --x`.", ["frobnicate"]),
    ("Run `apipe deps frob`.", ["deps frob"]),
    ("Run `apipe ticket\n  frob <id>`.", ["ticket frob"]),
    ("```\nuv run apipe frobnicate\n```", ["frobnicate"]),
    ("`apipe impact src`, `apipe ticket --help`, the apipe MCP tools", []),
])
def test_unknown_apipe_command_is_reported(body: str, found: list[str]) -> None:
    assert _unknown_commands(body, _command_ids()) == found


@pytest.mark.parametrize("command,role", sorted(ADVISORY.items()))
def test_advisory_command_is_named_once_by_a_role_with_a_shell(command: str, role: str) -> None:
    pattern = re.compile(rf"`apipe {re.escape(command)}\b")
    named = {p.stem: len(pattern.findall(p.read_text(encoding="utf-8")))
             for p in ar.DATA.glob("*.md")}
    assert {name: n for name, n in named.items() if n} == {role: 1}
    spec = ar.load_manifest()[role]
    assert "Bash" in spec["tools"] + spec.get("main_session", {}).get("tools", [])


def test_planner_advisory_commands_sit_in_the_main_session_section() -> None:
    """Only the main session gives the planner a shell."""
    body = (ar.DATA / "planner.md").read_text(encoding="utf-8").replace("\r\n", "\n")
    main = body[:body.index("When you were spawned as a subagent")]
    for command, role in ADVISORY.items():
        if role == "planner":
            assert f"`apipe {command}" in main, command
