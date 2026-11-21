"""The canonical agent-role manifest and its Claude renderer."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from hermes_pipeline import agent_roles as ar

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
    ("dev:wsl_pytest", "mcp__hpipe-dev__wsl_pytest"),  # g0:allow:secrets #311 tool name, not a secret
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
