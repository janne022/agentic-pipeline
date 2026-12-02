import json
import tomllib

import pytest

from agentic_pipeline import agent_render as ar
from agentic_pipeline.agent_roles import REQUIRED_ROLES, load_manifest
from agentic_pipeline.cli import main

ROLES = load_manifest()
READ_ONLY = [n for n in REQUIRED_ROLES if ROLES[n]["access"] == "read-only"]
WRITERS = [n for n in REQUIRED_ROLES if ROLES[n]["access"] == "write"]


def test_opencode_render_deterministic_and_complete():
    a = ar.render_opencode_agents()
    assert a == ar.render_opencode_agents()
    assert list(a) == list(REQUIRED_ROLES)
    for entry in a.values():
        assert entry["prompt"] and entry["description"]
        assert "model" not in entry


def test_opencode_permissions_read_only_vs_writer():
    a = ar.render_opencode_agents()
    for n in READ_ONLY:
        assert a[n]["permission"]["edit"] == "deny"
    for n in WRITERS:
        assert a[n]["permission"]["edit"] == "allow"
        assert a[n]["permission"]["bash"] == "allow"
    for entry in a.values():
        assert entry["permission"]["task"] == {"*": "deny"}
    assert a["planner"]["permission"]["bash"] == "deny"


def test_planner_prompt_has_prototype_tournament_step():
    prompt = ar.render_opencode_agents()["planner"]["prompt"]
    for needle in (
        "Prototype tournament at a fork",
        "prototype them first",
        "spike/",
        "--role prototype`",
        "--role prototype-judge",
    ):
        assert needle in prompt, needle


def test_opencode_permission_ignores_mcp_tools():
    role = dict(ROLES["frontend-worker"])
    base = ar.opencode_permission(role)
    role["tools"] = [t for t in role["tools"] if ":" not in t]
    assert ar.opencode_permission(role) == base
    assert not any(":" in k or "mcp" in k for k in base)


def test_codex_render_deterministic_and_sandbox_modes():
    assert ar.render_codex_block() == ar.render_codex_block()
    profiles = tomllib.loads(ar.render_codex_block())["profiles"]
    assert set(profiles) == set(REQUIRED_ROLES)
    for n in READ_ONLY:
        assert profiles[n]["sandbox_mode"] == "read-only"
    for n in WRITERS:
        assert profiles[n]["sandbox_mode"] == "workspace-write"
    assert profiles["planner"]["developer_instructions"].strip()


@pytest.mark.parametrize("harness", ar.HARNESSES)
def test_init_then_doctor_clean_and_idempotent(tmp_path, harness):
    assert main(["agent", "init", "--harness", harness, "--repo", str(tmp_path)]) == 0
    assert main(["agent", "doctor", "--harness", harness, "--repo", str(tmp_path)]) == 0
    assert ar.init(harness, tmp_path) == ([], [])


def test_opencode_merge_preserves_unrelated_keys(tmp_path):
    (tmp_path / "opencode.json").write_text(json.dumps(
        {"theme": "x", "agent": {"mine": {"mode": "primary"}}}), encoding="utf-8")
    assert ar.init("opencode", tmp_path)[1] == []
    data = json.loads((tmp_path / "opencode.json").read_text(encoding="utf-8"))
    assert data["theme"] == "x"
    assert data["agent"]["mine"] == {"mode": "primary"}
    assert set(REQUIRED_ROLES) <= set(data["agent"])


def test_overwrite_refused_then_forced(tmp_path, capsys):
    ar.init("opencode", tmp_path)
    path = tmp_path / "opencode.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["agent"]["planner"]["permission"]["edit"] = "allow"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert main(["agent", "init", "--harness", "opencode", "--repo", str(tmp_path)]) == 1
    assert "agent.planner" in capsys.readouterr().err
    assert json.loads(path.read_text(encoding="utf-8")) == data
    assert main(["agent", "init", "--harness", "opencode", "--repo", str(tmp_path), "--force"]) == 0
    assert ar.validate("opencode", tmp_path) == {"missing": [], "misconfigured": [], "unknown": [],
                                                       "removed": []}


def test_claude_overwrite_refused_then_forced(tmp_path):
    ar.init("claude", tmp_path)
    f = tmp_path / ".claude" / "agents" / "planner.md"
    f.write_text("tampered", encoding="utf-8")
    assert main(["agent", "init", "--harness", "claude", "--repo", str(tmp_path)]) == 1
    assert f.read_text(encoding="utf-8") == "tampered"
    assert main(["agent", "init", "--harness", "claude", "--repo", str(tmp_path), "--force"]) == 0
    assert main(["agent", "doctor", "--harness", "claude", "--repo", str(tmp_path)]) == 0


def test_codex_keeps_existing_toml_and_refuses_unmanaged_profile(tmp_path):
    cfg = tmp_path / ".codex" / "config.toml"
    cfg.parent.mkdir()
    cfg.write_text('model = "x"\n', encoding="utf-8")
    assert ar.init("codex", tmp_path)[1] == []
    assert tomllib.loads(cfg.read_text(encoding="utf-8"))["model"] == "x"
    cfg.write_text('[profiles.planner]\nsandbox_mode = "danger-full-access"\n', encoding="utf-8")
    assert main(["agent", "init", "--harness", "codex", "--repo", str(tmp_path), "--force"]) == 2
    assert "danger-full-access" in cfg.read_text(encoding="utf-8")


def test_codex_managed_block_conflict_and_force(tmp_path):
    ar.init("codex", tmp_path)
    cfg = tmp_path / ".codex" / "config.toml"
    cfg.write_text(cfg.read_text(encoding="utf-8").replace("read-only", "workspace-write", 1),
                   encoding="utf-8")
    assert ar.validate("codex", tmp_path)["misconfigured"]
    assert main(["agent", "init", "--harness", "codex", "--repo", str(tmp_path)]) == 1
    assert main(["agent", "init", "--harness", "codex", "--repo", str(tmp_path), "--force"]) == 0
    assert main(["agent", "doctor", "--harness", "codex", "--repo", str(tmp_path)]) == 0


def test_doctor_missing_wrong_permission_unknown(tmp_path, capsys):
    ar.init("opencode", tmp_path)
    path = tmp_path / "opencode.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["agent"]["qa-judge"]
    data["agent"]["researcher"]["permission"]["bash"] = "allow"
    data["agent"]["rogue"] = {}
    data["agent"]["apipe-reviewer"] = {}
    path.write_text(json.dumps(data), encoding="utf-8")
    report = ar.validate("opencode", tmp_path)
    assert report["missing"] == ["qa-judge"]
    assert report["misconfigured"] == ["researcher: permission differs from the manifest"]
    assert report["unknown"] == ["rogue"]
    assert main(["agent", "doctor", "--harness", "opencode", "--repo", str(tmp_path)]) == 1
    out = capsys.readouterr().out
    assert "missing: qa-judge" in out and "unknown: rogue" in out


def test_doctor_empty_project_reports_all_missing(tmp_path):
    for h in ar.HARNESSES:
        assert ar.validate(h, tmp_path)["missing"] == list(REQUIRED_ROLES)
        assert main(["agent", "doctor", "--harness", h, "--repo", str(tmp_path)]) == 1


def test_invalid_existing_config_is_an_error(tmp_path):
    (tmp_path / "opencode.json").write_text("{", encoding="utf-8")
    assert main(["agent", "doctor", "--harness", "opencode", "--repo", str(tmp_path)]) == 2
