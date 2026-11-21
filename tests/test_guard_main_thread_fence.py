"""The main-thread fence in guard_hook (#311): the main session delegates."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from hermes_pipeline import guard_hook
from hermes_pipeline.guard_hook import main_thread_fence

GIT = shutil.which("git")
pytestmark = pytest.mark.skipif(GIT is None, reason="needs git")
ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def repo(tmp_path, monkeypatch):
    top = tmp_path / "repo"
    top.mkdir()
    subprocess.run(["git", "init", "-q", str(top)], check=True)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(top))
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #311 env var name, not a credential
    return top.resolve()


def write(path, **extra):
    payload = {"tool_name": "Write", "tool_input": {"file_path": str(path)}}
    payload.update(extra)
    return payload


def spawn(subagent_type=None, **extra):
    tool_input = {"prompt": "x"}
    if subagent_type is not None:
        tool_input["subagent_type"] = subagent_type
    return {"tool_name": "Agent", "tool_input": tool_input, **extra}


def manifest(repo, text):
    (repo / ".hermes").mkdir(exist_ok=True)
    (repo / ".hermes" / "pipeline.yaml").write_text(text, encoding="utf-8")


def test_main_write_inside_repo_refused(repo):
    msg = main_thread_fence(write(repo / "src" / "a.py"))
    assert msg and "main session orchestrates" in msg


def test_main_write_inside_worktree_refused(repo):
    assert main_thread_fence(write(repo / ".worktrees" / "x" / "a.py"))


def test_main_write_outside_repo_allowed(repo, tmp_path):
    assert main_thread_fence(write(tmp_path / "scratch" / "a.py")) is None


def test_relative_path_resolved_against_cwd(repo, tmp_path):
    inside = {"tool_name": "Edit", "tool_input": {"file_path": "a.py"}, "cwd": str(repo)}
    assert main_thread_fence(inside)
    outside = {"tool_name": "Edit", "tool_input": {"file_path": "a.py"},
               "cwd": str(tmp_path / "elsewhere")}
    assert main_thread_fence(outside) is None


def test_notebook_path_is_checked(repo):
    payload = {"tool_name": "NotebookEdit", "tool_input": {"notebook_path": str(repo / "n.ipynb")}}
    assert main_thread_fence(payload)


def test_missing_path_refused(repo):
    assert main_thread_fence({"tool_name": "Write", "tool_input": {}})
    assert main_thread_fence({"tool_name": "Write", "tool_input": {"file_path": 3}})


def test_subagent_write_allowed(repo):
    payload = write(repo / "a.py", agent_id="abc", agent_type="frontend-worker")
    assert main_thread_fence(payload) is None


def test_orchestrator_agent_type_without_agent_id_is_main(repo):
    assert main_thread_fence(write(repo / "a.py", agent_type="orchestrator"))


def test_opt_out_allows(repo):
    manifest(repo, "claude:\n  main_thread_writes: allow\n")
    assert main_thread_fence(write(repo / "a.py")) is None
    assert main_thread_fence(spawn("general-purpose")) is None


@pytest.mark.parametrize("text", ["claude: [unclosed\n  : :", "claude:\n  main_thread_writes: deny\n",
                                  "other: 1\n", "- a\n- b\n"])
def test_invalid_or_other_manifest_keeps_fence_on(repo, text):
    manifest(repo, text)
    assert main_thread_fence(write(repo / "a.py"))


def test_guard_disable_allows(repo, monkeypatch):
    monkeypatch.setenv("PIPELINE_GUARD_DISABLE", "1")  # g0:allow:secrets #311 env var name, not a credential
    assert main_thread_fence(write(repo / "a.py")) is None
    assert main_thread_fence(spawn("general-purpose")) is None


@pytest.mark.parametrize("name", ["frontend-worker", "backend-worker", "qa-judge", "designer",
                                  "Explore", "Plan", "claude-code-guide", "web-fetch",
                                  "impeccable-documenter"])
def test_allowed_spawns(repo, name):
    assert main_thread_fence(spawn(name)) is None


@pytest.mark.parametrize("name", ["general-purpose", None, "", "claude", "fork"])
def test_refused_spawns(repo, name):
    msg = main_thread_fence(spawn(name))
    assert msg and "frontend-worker" in msg and "backend-worker" in msg


def test_subagent_may_spawn_general_purpose(repo):
    assert main_thread_fence(spawn("general-purpose", agent_id="abc", agent_type="planner")) is None


def test_other_tools_and_garbage_payloads_pass(repo):
    assert main_thread_fence({"tool_name": "Bash", "tool_input": {"command": "ls"}}) is None
    assert main_thread_fence(None) is None
    assert main_thread_fence(["x"]) is None


def run_hook(stdin, repo, **env):
    full = {k: v for k, v in os.environ.items() if k != "PIPELINE_GUARD_DISABLE"}  # g0:allow:secrets #311 env var name, not a credential
    full.update({"CLAUDE_PROJECT_DIR": str(repo), **env})
    return subprocess.run([sys.executable, "-m", "hermes_pipeline.guard_hook"], input=stdin,
                          text=True, capture_output=True, env=full, cwd=ROOT, timeout=300)


def test_end_to_end_refuses_main_write(repo):
    stdin = json.dumps(write(repo / "a.py", cwd=str(repo)))
    result = run_hook(stdin, repo)
    assert result.returncode == 2
    assert "main session orchestrates" in result.stderr


def test_end_to_end_allows_bash_ls(repo):
    stdin = json.dumps({"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": str(ROOT)})
    result = run_hook(stdin, repo)
    assert result.returncode == 0, result.stderr


def test_main_reads_stdin_once_and_hands_it_to_the_adapter(repo, monkeypatch):
    seen = []

    class Hook:
        @staticmethod
        def main():
            seen.append(sys.stdin.read())
            return 0

    monkeypatch.setattr(guard_hook, "_load_hook", lambda root: Hook)
    monkeypatch.setattr(sys, "stdin", __import__("io").StringIO("not json"))
    assert guard_hook.main() == 0
    assert seen == ["not json"]


# --- #326 / #313: the fence fails closed when git or stdin cannot be read ---

def _fake_git(result=None, exc=None):
    def run(*args, **kwargs):
        if exc is not None:
            raise exc
        return result
    return run


@pytest.mark.parametrize("exc", [FileNotFoundError("git"), PermissionError("git"),
                                 subprocess.TimeoutExpired("git", 30)])
def test_git_unavailable_refuses_main_write(repo, monkeypatch, exc):
    monkeypatch.setattr(guard_hook.subprocess, "run", _fake_git(exc=exc))
    msg = main_thread_fence(write(repo / "a.py"))
    assert msg and "fail-closed" in msg


def test_git_unavailable_refuses_even_outside_the_repo(repo, monkeypatch, tmp_path):
    """Without git the fence cannot tell inside from outside, so it refuses."""
    monkeypatch.setattr(guard_hook.subprocess, "run", _fake_git(exc=FileNotFoundError("git")))
    assert main_thread_fence(write(tmp_path / "scratch" / "a.py"))


def test_git_unavailable_keeps_spawn_fence_on(repo, monkeypatch):
    monkeypatch.setattr(guard_hook.subprocess, "run", _fake_git(exc=FileNotFoundError("git")))
    assert main_thread_fence(spawn("general-purpose"))
    assert main_thread_fence(spawn("backend-worker")) is None


def test_git_error_other_than_not_a_repo_refuses(repo, monkeypatch):
    dubious = subprocess.CompletedProcess(
        ["git"], 128, stdout="",
        stderr="fatal: detected dubious ownership in repository at '/x'\n")
    monkeypatch.setattr(guard_hook.subprocess, "run", _fake_git(result=dubious))
    msg = main_thread_fence(write(repo / "a.py"))
    assert msg and "fail-closed" in msg


def test_not_a_git_repository_still_allows(repo, monkeypatch, tmp_path):
    not_repo = subprocess.CompletedProcess(
        ["git"], 128, stdout="",
        stderr="fatal: not a git repository (or any of the parent directories): .git\n")
    monkeypatch.setattr(guard_hook.subprocess, "run", _fake_git(result=not_repo))
    assert main_thread_fence(write(tmp_path / "scratch" / "a.py")) is None


def test_real_non_repo_directory_allows(monkeypatch, tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #311 env var name, not a credential
    assert main_thread_fence(write(plain / "a.py", cwd=str(plain))) is None


def test_end_to_end_missing_git_blocks_main_write(repo, tmp_path):
    empty = tmp_path / "empty-bin"
    empty.mkdir()
    stdin = json.dumps(write(repo / "a.py", cwd=str(repo)))
    result = run_hook(stdin, repo, PATH=str(empty))
    assert result.returncode == 2, result.stderr
    assert "fail-closed" in result.stderr


class _BrokenStdin:
    def __init__(self, exc):
        self.exc = exc

    def read(self, *args):
        raise self.exc


@pytest.mark.parametrize("exc", [OSError("stdin closed"),
                                 UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")])
def test_unreadable_stdin_blocks(monkeypatch, capsys, exc):
    monkeypatch.setattr(guard_hook, "_load_hook", lambda root: object())
    monkeypatch.setattr(sys, "stdin", _BrokenStdin(exc))
    assert guard_hook.main() == 2
    assert "fail-closed" in capsys.readouterr().err
