"""Phase 4 of user extensions: the repo's `roles:` overlay is rendered and validated.

Design: docs/extending.md (roles), decision `user-extensions`. A repo can add a
role, extend a built-in, append house rules to a built-in, or remove a
replaceable built-in. `apipe agent init/validate`, `apipe install claude` and the
belt's preflight all see the same merged set, so an overlay edit is not
`misconfigured` while a hand edit of a rendered file still is.

Written by the planner before the implementation. Do not weaken these tests.
"""

from __future__ import annotations

import json
import tomllib
from pathlib import Path

import pytest

from agentic_pipeline import agent_render, agent_roles
from agentic_pipeline import extensions as ext

REPO = Path(__file__).resolve().parents[1]
BUILTIN = agent_roles.load_manifest()


def write(root: Path, rel: str, text: str) -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def manifest(root: Path, body: str) -> Path:
    return write(root, ".apipe/pipeline.yaml", "version: 1\n" + body)


def body_of(name: str) -> str:
    return (agent_roles.DATA / f"{name}.md").read_text(encoding="utf-8")


@pytest.fixture
def overlay(tmp_path):
    write(tmp_path, ".apipe/roles/db.md", "You implement schema migrations.\n")
    write(tmp_path, ".apipe/roles/house.md", "House rule: no ORMs.\n")
    write(tmp_path, ".apipe/roles/sec.md", "You review for security defects only.\n")
    manifest(tmp_path, """
roles:
  db-worker:
    slot: implementer
    extends: backend-worker
    description: "Implements schema migrations and RLS policies."
    body: .apipe/roles/db.md
    skills: [testing-integration, testing-security]
  sec-reviewer:
    slot: reviewer
    extends: qa-judge
    description: "Security-only reviewer."
    body: .apipe/roles/sec.md
  backend-worker:
    append: .apipe/roles/house.md
  frontend-worker:
    remove: true
""")
    return tmp_path


# --------------------------------------------------------------------------
# Merged role set
# --------------------------------------------------------------------------


def test_without_a_project_rendering_is_unchanged():
    assert agent_roles.render_all() == agent_roles.render_all(project=None)


def test_project_without_roles_renders_the_builtin_set(tmp_path):
    manifest(tmp_path, "")
    assert agent_roles.render_all(project=tmp_path) == agent_roles.render_all()


def test_overlay_names(overlay):
    names = set(agent_roles.render_all(project=overlay))
    assert names == (set(agent_roles.REQUIRED_ROLES) - {"frontend-worker"}) | {"db-worker", "sec-reviewer"}


def test_new_role_frontmatter_and_body(overlay):
    text = agent_roles.render_all(project=overlay)["db-worker"]
    head, _, body = text.partition("---\n")[2].partition("---\n")
    assert "name: db-worker\n" in head
    assert "description: Implements schema migrations and RLS policies.\n" in head
    tools = BUILTIN["backend-worker"]["tools"]
    assert f"tools: {', '.join(agent_roles._claude_tool(t) for t in tools)}\n" in head
    assert f"model: {BUILTIN['backend-worker']['claude_model']}\n" in head
    assert body.startswith("You implement schema migrations.\n")
    assert "testing-integration" in body and "testing-security" in body


def _planner_delegates(project):
    text = agent_roles.render_all(project=project)["planner"]
    line = next(x for x in text.splitlines() if x.startswith("tools: "))
    return line.partition("Agent(")[2].rstrip(")").split(", ")


def test_planner_may_delegate_to_the_added_roles(overlay):
    builtin = BUILTIN["planner"]["main_session"]["delegates_to"]
    assert _planner_delegates(overlay) == builtin + ["db-worker", "sec-reviewer"]
    assert agent_roles.load_manifest()["planner"]["main_session"]["delegates_to"] == builtin


def test_planner_never_delegates_to_a_claude_code_agent_name(tmp_path):
    manifest(tmp_path, """
roles:
  general-purpose: {slot: helper, extends: researcher, description: x}
  statusline-setup: {slot: helper, extends: researcher, description: x}
""")
    assert _planner_delegates(tmp_path) == BUILTIN["planner"]["main_session"]["delegates_to"]


def test_extends_without_body_inherits_the_builtin_body(tmp_path):
    manifest(tmp_path, 'roles:\n  helper-planner: {slot: helper, extends: planner, description: "P"}\n')
    text = agent_roles.render_all(project=tmp_path)["helper-planner"]
    assert text.endswith(body_of("planner"))


def test_append_adds_house_rules_after_the_builtin_body(overlay):
    text = agent_roles.render_all(project=overlay)["backend-worker"]
    builtin = agent_roles.render_all()["backend-worker"]
    assert text.startswith(builtin)
    assert text.endswith("House rule: no ORMs.\n")
    assert text != builtin


def test_reviewer_extension_stays_read_only_in_every_harness(overlay):
    claude = agent_roles.render_all(project=overlay)["sec-reviewer"]
    assert not any(t in claude.split("---\n")[1] for t in ("Edit", "Write", "NotebookEdit"))
    oc = agent_render.render_opencode_agents(project=overlay)["sec-reviewer"]
    assert oc["permission"]["edit"] == "deny"
    cx = agent_render.render_codex_profiles(project=overlay)["sec-reviewer"]
    assert cx["sandbox_mode"] == "read-only"


def test_invalid_overlay_refuses_to_render(tmp_path):
    manifest(tmp_path, "roles:\n  qa-judge: {remove: true}\n")
    with pytest.raises(agent_roles.RoleError) as ei:
        agent_roles.render_all(project=tmp_path)
    assert "reviewer" in str(ei.value)


def test_overlay_body_is_read_at_render_time(overlay):
    before = agent_roles.render_all(project=overlay)["db-worker"]
    write(overlay, ".apipe/roles/db.md", "Changed.\n")
    after = agent_roles.render_all(project=overlay)["db-worker"]
    assert before != after and after.split("---\n", 2)[2].startswith("Changed.\n")


# --------------------------------------------------------------------------
# init / validate per harness
# --------------------------------------------------------------------------


def test_claude_init_writes_the_overlay_and_validate_is_clean(overlay):
    written, conflicts = agent_render.init("claude", overlay)
    assert conflicts == []
    agents = overlay / ".claude" / "agents"
    assert (agents / "db-worker.md").is_file()
    assert (agents / "sec-reviewer.md").is_file()
    assert not (agents / "frontend-worker.md").exists()
    report = agent_render.validate("claude", overlay)
    assert report["missing"] == [] and report["misconfigured"] == []


def test_hand_edit_of_a_rendered_overlay_role_is_misconfigured(overlay):
    agent_render.init("claude", overlay)
    path = overlay / ".claude" / "agents" / "db-worker.md"
    path.write_text(path.read_text(encoding="utf-8") + "sneaky\n", encoding="utf-8")
    assert any(m.startswith("db-worker") for m in agent_render.validate("claude", overlay)["misconfigured"])


def test_missing_overlay_role_is_missing(overlay):
    agent_render.init("claude", overlay)
    (overlay / ".claude" / "agents" / "sec-reviewer.md").unlink()
    assert "sec-reviewer" in agent_render.validate("claude", overlay)["missing"]


def test_removed_builtin_left_on_disk_is_reported_not_misconfigured(tmp_path):
    agent_render.init("claude", tmp_path)  # no overlay: frontend-worker rendered
    manifest(tmp_path, "roles:\n  frontend-worker: {remove: true}\n")
    report = agent_render.validate("claude", tmp_path)
    assert report["removed"] == ["frontend-worker"]
    assert report["missing"] == [] and report["misconfigured"] == []


def test_claude_init_deletes_a_removed_builtin_only_if_untouched(tmp_path):
    agent_render.init("claude", tmp_path)
    agents = tmp_path / ".claude" / "agents"
    manifest(tmp_path, "roles:\n  frontend-worker: {remove: true}\n")
    written, conflicts = agent_render.init("claude", tmp_path)
    assert conflicts == [] and not (agents / "frontend-worker.md").exists()


def test_claude_init_keeps_a_hand_edited_removed_builtin_as_a_conflict(tmp_path):
    agent_render.init("claude", tmp_path)
    agents = tmp_path / ".claude" / "agents"
    (agents / "frontend-worker.md").write_text("my edits\n", encoding="utf-8")
    manifest(tmp_path, "roles:\n  frontend-worker: {remove: true}\n")
    written, conflicts = agent_render.init("claude", tmp_path)
    assert written == [] and any("frontend-worker" in c for c in conflicts)
    assert (agents / "frontend-worker.md").read_text(encoding="utf-8") == "my edits\n"


def test_opencode_init_and_validate_with_overlay(overlay):
    agent_render.init("opencode", overlay)
    data = json.loads((overlay / "opencode.json").read_text(encoding="utf-8"))
    assert {"db-worker", "sec-reviewer", "backend-worker"} <= set(data["agent"])
    assert "frontend-worker" not in data["agent"]
    assert data["agent"]["db-worker"]["prompt"].startswith("You implement schema migrations.\n")
    report = agent_render.validate("opencode", overlay)
    assert report == {"missing": [], "misconfigured": [], "unknown": [], "removed": []}


def test_codex_init_and_validate_with_overlay(overlay):
    agent_render.init("codex", overlay)
    profiles = tomllib.loads((overlay / ".codex" / "config.toml").read_text(encoding="utf-8"))["profiles"]
    assert profiles["db-worker"]["sandbox_mode"] == "workspace-write"
    assert profiles["sec-reviewer"]["sandbox_mode"] == "read-only"
    assert "frontend-worker" not in profiles
    report = agent_render.validate("codex", overlay)
    assert report == {"missing": [], "misconfigured": [], "unknown": [], "removed": []}


def test_invalid_overlay_is_a_render_error_for_init_and_validate(tmp_path):
    manifest(tmp_path, "roles:\n  qa-judge: {remove: true}\n")
    for call in (agent_render.init, agent_render.validate):
        with pytest.raises(agent_render.RenderError):
            call("claude", tmp_path)


# --------------------------------------------------------------------------
# The effective flow now reports roles as wired
# --------------------------------------------------------------------------


def test_effective_flow_reports_overlay_roles_as_wired(overlay):
    flow = ext.effective_flow(overlay)
    assert all(r["wired"] is True for r in flow["roles"])
    assert not any(n.startswith("roles:") for n in flow["not_wired"])


def test_this_repo_renders_unchanged():
    """This repo declares no roles overlay: the checked-in agents stay valid."""
    assert agent_roles.render_all(project=REPO) == agent_roles.render_all()
    assert agent_roles.drift(REPO / ".claude" / "agents") == []
