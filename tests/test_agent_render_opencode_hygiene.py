import fnmatch
import json
import os

import pytest

from agentic_pipeline import agent_render as ar
from agentic_pipeline.agent_roles import REQUIRED_ROLES, load_manifest
from agentic_pipeline.cli import main

ROLES = load_manifest()
READ_ONLY_BASH = [n for n in REQUIRED_ROLES
                  if ROLES[n]["access"] == "read-only" and "Bash" in ROLES[n]["tools"]]
WRITERS = [n for n in REQUIRED_ROLES if ROLES[n]["access"] == "write"]


def _last_match(table, command):
    verdict = None
    for pattern, action in table.items():
        if fnmatch.fnmatchcase(command, pattern):
            verdict = action
    return verdict


def test_key_order_preserved_and_up_to_date_file_byte_identical(tmp_path):
    path = tmp_path / "opencode.json"
    path.write_text(json.dumps({"zeta": 1, "agent": {"mine": {"mode": "primary"}}, "alpha": 2},
                               indent=2) + "\n", encoding="utf-8")
    assert ar.init("opencode", tmp_path)[1] == []
    data = json.loads(path.read_text(encoding="utf-8"))
    assert list(data) == ["zeta", "agent", "alpha", "$schema"]
    assert list(data["agent"])[0] == "mine"
    before = path.read_bytes()
    assert ar.init("opencode", tmp_path) == ([], [])
    assert path.read_bytes() == before


def test_failed_replace_keeps_old_bytes_and_no_temp_file(tmp_path, monkeypatch):
    path = tmp_path / "opencode.json"
    path.write_text('{"theme": "x"}\n', encoding="utf-8")
    old = path.read_bytes()

    def boom(src, dst):
        raise OSError("disk gone")

    monkeypatch.setattr(ar.os, "replace", boom)
    with pytest.raises(OSError):
        ar.init("opencode", tmp_path)
    assert path.read_bytes() == old
    assert [p.name for p in tmp_path.iterdir()] == ["opencode.json"]


def test_symlink_target_stays_symlink(tmp_path):
    real = tmp_path / "real.json"
    real.write_text("{}\n", encoding="utf-8")
    link = tmp_path / "opencode.json"
    try:
        os.symlink(real, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert ar.init("opencode", tmp_path)[1] == []
    assert link.is_symlink()
    assert set(REQUIRED_ROLES) <= set(json.loads(real.read_text(encoding="utf-8"))["agent"])


def test_allow_agent_hides_only_the_named_unknown(tmp_path, capsys):
    ar.init("opencode", tmp_path)
    path = tmp_path / "opencode.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["agent"]["mine"] = {}
    data["agent"]["rogue"] = {}
    path.write_text(json.dumps(data), encoding="utf-8")
    assert ar.validate("opencode", tmp_path, allow=["mine"])["unknown"] == ["rogue"]
    assert ar.validate("opencode", tmp_path)["unknown"] == ["mine", "rogue"]
    assert main(["agent", "doctor", "--harness", "opencode", "--repo", str(tmp_path),
                 "--allow-agent", "mine"]) == 1
    out = capsys.readouterr().out
    assert "unknown: rogue" in out and "unknown: mine" not in out
    assert main(["agent", "doctor", "--harness", "opencode", "--repo", str(tmp_path),
                 "--allow-agent", "mine", "--allow-agent", "rogue"]) == 0


def test_allowing_a_builtin_name_hides_nothing(tmp_path):
    ar.init("opencode", tmp_path)
    path = tmp_path / "opencode.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    del data["agent"]["qa-judge"]
    data["agent"]["planner"]["permission"]["edit"] = "allow"
    path.write_text(json.dumps(data), encoding="utf-8")
    report = ar.validate("opencode", tmp_path, allow=["qa-judge", "planner"])
    assert report["missing"] == ["qa-judge"]
    assert report["misconfigured"] == ["planner: permission differs from the manifest"]


@pytest.mark.parametrize("role", READ_ONLY_BASH)
def test_read_only_bash_is_a_deny_first_pattern_table(role):
    table = ar.render_opencode_agents()[role]["permission"]["bash"]
    assert isinstance(table, dict)
    assert next(iter(table)) == "*" and table["*"] == "deny"
    for cmd in ("git diff main...HEAD", "git log --oneline", "git show abc123",
                "gh pr view 5", "gh pr diff 5", "gh pr checks 5", "gh run view 9",
                "uv run pytest -q tests/x.py", "pytest tests/x.py"):
        assert _last_match(table, cmd) == "allow", cmd
    for cmd in ("git push origin HEAD:refs/heads/x", "git commit -m x", "gh pr merge 5",
                "rm -rf x", "rm file", "tee out.txt", "git checkout main", "git reset --hard",
                "curl http://x", "cat file | tee out"):
        assert _last_match(table, cmd) == "deny", cmd


@pytest.mark.parametrize("role", WRITERS)
def test_write_roles_keep_bash_allow(role):
    assert ar.render_opencode_agents()[role]["permission"]["bash"] == "allow"


def test_old_bash_allow_on_read_only_role_is_misconfigured(tmp_path):
    ar.init("opencode", tmp_path)
    path = tmp_path / "opencode.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    data["agent"]["qa-judge"]["permission"]["bash"] = "allow"
    path.write_text(json.dumps(data), encoding="utf-8")
    assert ar.validate("opencode", tmp_path)["misconfigured"] == [
        "qa-judge: permission differs from the manifest"]
