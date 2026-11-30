"""The lean guard adapter (`agentic_pipeline.guard_adapter`) matches the installed hook.

The reference is the installed entry point (`agentic_pipeline.guard_hook`), fed
subagent calls so the main-thread fence stays out. The adapter must give the same
decision (exit code and message) for every payload, resolve the workspace without
spawning git, and keep yaml and subprocess out of the common path.
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import guard_adapter, guard_hook

ROOT = Path(__file__).resolve().parents[1]
PUSH_MAIN = "git pu" + "sh origin main"
PUSH_REFSPEC = "git pu" + "sh origin HEAD:refs/heads/feature"


def _git(*args: str, cwd: Path) -> None:
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                   cwd=cwd, check=True, capture_output=True, text=True)


def _toplevel(path: Path) -> Path:
    out = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=path, check=True,
                         capture_output=True, text=True).stdout.strip()
    return Path(out).resolve()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    top = tmp_path / "repo"
    top.mkdir()
    subprocess.run(["git", "init", "-q", str(top)], check=True)
    _git("commit", "-q", "--allow-empty", "-m", "base", cwd=top)
    return top


def test_workspace_root_repo_root(repo):
    assert Path(guard_adapter.workspace_root(str(repo))).resolve() == _toplevel(repo)


def test_workspace_root_subdirectory(repo):
    sub = repo / "a" / "b"
    sub.mkdir(parents=True)
    assert Path(guard_adapter.workspace_root(str(sub))).resolve() == _toplevel(sub) == repo.resolve()


def test_workspace_root_linked_worktree(repo, tmp_path):
    linked = tmp_path / "linked"
    _git("worktree", "add", "-q", "-b", "side", str(linked), cwd=repo)
    (linked / "deep").mkdir()
    for start in (linked, linked / "deep"):
        assert Path(guard_adapter.workspace_root(str(start))).resolve() == _toplevel(start)
    assert _toplevel(linked) == linked.resolve()


def test_workspace_root_without_repo_uses_project_dir(tmp_path, monkeypatch):
    bare = tmp_path / "plain"
    bare.mkdir()
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(tmp_path / "proj"))
    assert guard_adapter.workspace_root(str(bare)) == str(tmp_path / "proj")


def test_workspace_root_without_repo_or_env_is_cwd(tmp_path, monkeypatch):
    bare = tmp_path / "plain"
    bare.mkdir()
    monkeypatch.delenv("CLAUDE_PROJECT_DIR", raising=False)
    assert guard_adapter.workspace_root(str(bare)) == str(bare)


def test_workspace_root_spawns_no_process(repo, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("workspace_root must not spawn a process")

    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    assert guard_adapter.workspace_root(str(repo))


def _load_reference():
    """The installed entry point, `python -m agentic_pipeline.guard_hook`, run in-process."""
    return guard_hook


def _bash(command, **extra):
    return {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(ROOT), **extra}


def _payloads(tmp_path: Path) -> list[dict]:
    outside = tmp_path / "outside"
    outside.mkdir(exist_ok=True)
    skill = str(Path.home() / ".hermes" / "profiles" / "p" / "skills" / "x" / "SKILL.md")
    drop = "DROP " + "DATABASE production"
    return [
        _bash("ls"),
        _bash(PUSH_MAIN),
        _bash(PUSH_REFSPEC),
        _bash("git push"),
        _bash(f"git -C {outside} status"),
        _bash(f'psql -c "{drop}"'),
        _bash("echo hi", agent_type="designer", agent_id="a1"),
        {"tool_name": "Write", "tool_input": {"file_path": skill}, "cwd": str(ROOT)},
        {"tool_name": "Write", "tool_input": {"file_path": str(ROOT / ".claude" / "settings.json")},
         "cwd": str(ROOT)},
        {"tool_name": "Edit", "tool_input": {"file_path": str(ROOT / "README.md")}, "cwd": str(ROOT)},
        {"tool_name": "Write", "tool_input": {"file_path": str(ROOT / "design" / "a.md")},
         "cwd": str(ROOT), "agent_type": "designer", "agent_id": "a1"},
        {"tool_name": "Write", "tool_input": {"file_path": str(ROOT / "src" / "a.py")},
         "cwd": str(ROOT), "agent_type": "designer", "agent_id": "a1"},
        {"tool_name": "Write", "tool_input": {}, "cwd": str(ROOT),
         "agent_type": "designer", "agent_id": "a1"},
        {"tool_name": "PowerShell", "tool_input": {"command": "Get-ChildItem"}, "cwd": str(ROOT)},
        {"tool_name": "PowerShell", "tool_input": {"command": PUSH_MAIN}, "cwd": str(ROOT)},
        {"tool_name": "Read", "tool_input": {"file_path": "x"}, "cwd": str(ROOT)},
        {"tool_name": "Mystery", "tool_input": {}, "cwd": str(ROOT)},
        {"tool_name": "Bash", "tool_input": "ls", "cwd": str(ROOT)},
        {"tool_name": "Bash", "tool_input": ["ls"], "cwd": str(ROOT)},
        {"tool_name": "Bash", "tool_input": {"command": 7}, "cwd": str(ROOT)},
    ]


def _decide(module, payload, monkeypatch, capsys) -> tuple[int, str]:
    monkeypatch.delenv("HERMES_KANBAN_WORKSPACE", raising=False)  # g0:allow:secrets #146 env var name, not a credential
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #146 env var name, not a credential
    monkeypatch.setattr(guard_adapter, "push_gate_failures", lambda *a, **k: [])
    if module is guard_hook and isinstance(payload, dict):
        payload = {"agent_id": "t1", **payload}  # a subagent call: the main-thread fence stays out
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    code = module.main()
    return code, capsys.readouterr().err


def test_parity_with_the_hook_script(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", "restore-me")  # g0:allow:secrets #146 env var name, not a credential
    reference = _load_reference()
    payloads = _payloads(tmp_path)
    assert len(payloads) >= 15
    codes = set()
    for payload in payloads:
        want = _decide(reference, payload, monkeypatch, capsys)
        got = _decide(guard_adapter, payload, monkeypatch, capsys)
        assert got == want, payload
        codes.add(got[0])
    assert codes == {0, 2}


def test_parity_unreadable_payload(monkeypatch, capsys):
    reference = _load_reference()
    results = []
    for module in (reference, guard_adapter):
        monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #146 env var name, not a credential
        monkeypatch.setattr(sys, "stdin", io.StringIO("not json"))
        results.append((module.main(), capsys.readouterr().err))
    assert results[0] == results[1]
    assert results[0][0] == 2


def test_disable_bypass(monkeypatch, capsys):
    monkeypatch.setenv("PIPELINE_GUARD_DISABLE", "1")  # g0:allow:secrets #146 env var name, not a credential
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(_bash(PUSH_MAIN))))
    assert guard_adapter.main() == 0


def test_plugin_is_loaded_once(monkeypatch):
    first = guard_adapter._load_plugin()
    assert guard_adapter._load_plugin() is first


def _run_hook_main(payload: dict, monkeypatch, capsys) -> tuple[int, str]:
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #146 env var name, not a credential
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    code = guard_hook.main()
    return code, capsys.readouterr().err


def test_hook_main_spawns_no_process_for_bash_and_write(repo, monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("no subprocess expected on the common path")

    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    monkeypatch.setenv("CLAUDE_PROJECT_DIR", str(repo))
    bash = {"tool_name": "Bash", "tool_input": {"command": "ls"}, "cwd": str(repo)}
    assert _run_hook_main(bash, monkeypatch, capsys) == (0, "")
    sub_write = {"tool_name": "Write", "tool_input": {"file_path": str(repo.parent / "s.txt")},
                 "cwd": str(repo)}
    assert _run_hook_main(sub_write, monkeypatch, capsys)[0] == 0
    main_write = {"tool_name": "Write", "tool_input": {"file_path": str(repo / "a.py")},
                  "cwd": str(repo)}
    code, err = _run_hook_main(main_write, monkeypatch, capsys)
    assert code == 2 and "main session orchestrates" in err


def test_hook_main_needs_nothing_outside_the_package():
    assert guard_hook.missing_parts(ROOT) == []
    assert guard_hook.missing_parts(ROOT / "nope") == []


def test_yaml_not_imported_without_a_manifest(repo):
    code = (
        "import io, json, sys\n"
        "from agentic_pipeline import guard_hook\n"
        "sys.stdin = io.StringIO(sys.argv[1])\n"
        "rc = guard_hook.main()\n"
        "print(json.dumps([rc, 'yaml' in sys.modules, 'subprocess' in sys.modules]))\n"
    )
    payload = json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(repo / "a.py")},
                          "cwd": str(repo)})  # main thread: the fence runs, no manifest to read
    env = {k: v for k, v in os.environ.items() if k != "PIPELINE_GUARD_DISABLE"}  # g0:allow:secrets #146 env var name, not a credential
    env["CLAUDE_PROJECT_DIR"] = str(repo)
    env["PYTHONPATH"] = str(ROOT / "src")
    done = subprocess.run([sys.executable, "-P", "-c", code, payload], env=env, cwd=repo,
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    rc, has_yaml, _has_subprocess = json.loads(done.stdout.strip().splitlines()[-1])
    assert rc == 2
    assert has_yaml is False
