"""`--repo` names the remote, and `--no-<bool>` options are known (#439)."""

from __future__ import annotations

import subprocess

import pytest

from agentic_pipeline import guard_plugin

PUSH = "git pu" + "sh"


@pytest.fixture
def guard(monkeypatch, tmp_path):
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #439 env var name, not a credential
    monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", str(tmp_path))  # g0:allow:secrets #439 env var name, not a credential
    return guard_plugin


def _run(guard, command):
    return guard._on_pre_tool_call(tool_name="terminal", args={"command": command})


@pytest.mark.parametrize("tail", [
    "--repo origin main:main",
    "--repo=origin main",
    "--repo origin HEAD:main",
    "--repo=origin HEAD:refs/heads/main",
    "--rep origin main",
    "--rep=origin main",
    "main --repo=origin",
    "--repo=fork --repo=origin main",
    "--repo origin",  # same as a bare `git push origin`
    "--repo=origin",
])
def test_repo_option_origin_is_blocked(guard, tail):
    result = _run(guard, f"{PUSH} {tail}")
    assert result is not None and result["action"] == "block", tail
    assert "G-A" in result["message"]


def test_repo_option_keeps_existing_messages(guard):
    explicit = _run(guard, f"{PUSH} --repo=origin HEAD:main")
    assert "refused a git push targeting origin/main" in explicit["message"]
    bare = _run(guard, f"{PUSH} --repo origin")
    assert "ambiguous git push to origin" in bare["message"]


@pytest.mark.parametrize("tail", [
    "--repo=fork HEAD:main",
    "--repo fork HEAD:main",
    "--repo=origin HEAD:refs/heads/feat/x",
    "--repo origin feat/x",
])
def test_repo_option_other_remote_or_feature_branch_is_allowed(guard, tail):
    assert _run(guard, f"{PUSH} {tail}") is None, tail


@pytest.mark.parametrize("option", [
    "--no-progress", "--no-verify", "--no-tags", "--no-dry-run", "--no-quiet",
    "--no-atomic", "--no-force-with-lease", "--no-prog",  # g0:allow:secrets #439 git option names, not credentials
])
def test_no_negation_of_boolean_option_is_allowed(guard, option):
    assert _run(guard, f"{PUSH} {option} origin HEAD:refs/heads/x") is None, option


@pytest.mark.parametrize("option", ["--no-zzz", "--no-all", "--no-mirror", "--no-repo", "--no-p"])
def test_unknown_or_unsafe_negation_stays_blocked(guard, option):
    result = _run(guard, f"{PUSH} {option} origin HEAD:refs/heads/x")
    assert result is not None and result["action"] == "block", option


def test_no_negation_still_blocks_default_branch(guard):
    result = _run(guard, f"{PUSH} --no-verify origin HEAD:main")
    assert result is not None and result["action"] == "block"


def test_git_accepts_the_options_used_here(tmp_path):
    """Sanity check against real git: the `--no-<bool>` options parse."""
    run = lambda *args: subprocess.run(  # noqa: E731
        ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=False)
    assert run("init", "-q", "--bare", "remote.git").returncode == 0
    assert run("init", "-q", "work").returncode == 0
    work = tmp_path / "work"
    git = lambda *args: subprocess.run(  # noqa: E731
        ["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
        cwd=work, capture_output=True, text=True, check=False)
    assert git("commit", "-q", "--allow-empty", "-m", "x").returncode == 0
    done = git("push", "--no-verify", "--no-progress", "--no-tags",
               str(tmp_path / "remote.git"), "HEAD:refs/heads/x")
    assert done.returncode == 0, done.stderr
