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
    except OSError:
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


def _opencode_match(text, pattern):
    """OpenCode 1.18.10 Wildcard.match: `*` is `.*` (newlines too), `?` is one
    character, a trailing " *" is optional (packages/core/src/util/wildcard.ts)."""
    import re
    esc = re.sub(r"[.+^${}()|\[\]\\]", lambda m: "\\" + m.group(0), pattern)
    esc = esc.replace("*", ".*").replace("?", ".")
    if esc.endswith(" .*"):
        esc = esc[:-3] + "( .*)?"
    return re.fullmatch(esc, text, re.S) is not None


def _opencode_verdict(table, command):
    """Last matching entry wins (permission/index.ts evaluate: findLast); no
    match means "ask", which an unattended role cannot answer."""
    verdict = "ask"
    for pattern, action in table.items():
        if _opencode_match(command, pattern):
            verdict = action
    return verdict


# OpenCode matches each parsed `command` node, redirection included, so these
# are the strings it would match for the redirected forms.
REDIRECTED = ("git status > out", "git diff main > out", "git log >> out", "git show x 2> err",
              "pytest &> out", "git diff>out", "gh pr view 5 > out",
              "git status 2>&1")


@pytest.mark.parametrize("role", READ_ONLY_BASH)
def test_read_only_bash_denies_redirection_and_keeps_allowed_commands(role):
    table = ar.render_opencode_agents()[role]["permission"]["bash"]
    for cmd in REDIRECTED:
        assert _opencode_verdict(table, cmd) == "deny", cmd
    allowed = [k for k, v in table.items() if v == "allow"]
    assert allowed
    for key in allowed:
        cmd = key.replace("*", "x") if key.endswith("*") else key
        cmd = cmd.replace("APIPE_DIFF_SOURCE=x", "APIPE_DIFF_SOURCE=refs/remotes/origin/main...HEAD")
        assert _opencode_verdict(table, cmd) == "allow", cmd
        assert _opencode_verdict(table, key.removesuffix(" *")) == "allow", key
    assert list(table)[-1] == "*>*" and table["*>*"] == "deny"


def test_redirection_on_a_skipped_command_is_a_named_accepted_gap():
    # OpenCode collects no pattern for `cd . > f`, `> f` or `x=1 > f`, so it
    # never consults the table; the gap cannot be closed from the config. It
    # must stay named in the doc and next to the table (issue #542).
    from pathlib import Path

    doc = (Path(__file__).parent.parent / "docs" / "opencode-integration.md").read_text(
        encoding="utf-8"
    )
    src = Path(ar.__file__).read_text(encoding="utf-8")
    assert "**Accepted gap.**" in doc and "cd . > file" in doc
    assert "Accepted gap:" in src and "cd . > f" in src


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
@pytest.mark.parametrize("umask,expected", [(0o022, 0o644), (0o077, 0o600)])
def test_new_opencode_json_gets_open_default_mode(tmp_path, umask, expected):
    old = os.umask(umask)
    try:
        ar.init("opencode", tmp_path)
    finally:
        os.umask(old)
    assert (tmp_path / "opencode.json").stat().st_mode & 0o7777 == expected
    assert [p.name for p in tmp_path.iterdir()] == ["opencode.json"]


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_existing_file_keeps_its_mode(tmp_path):
    path = tmp_path / "opencode.json"
    path.write_text("{}", encoding="utf-8")
    path.chmod(0o600)
    old = os.umask(0o022)
    try:
        ar.init("opencode", tmp_path)
    finally:
        os.umask(old)
    assert path.stat().st_mode & 0o7777 == 0o600
