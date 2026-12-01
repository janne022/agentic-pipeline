"""Poll block (G-P) and search nudge of the pipeline guard (#424)."""

from __future__ import annotations

import io
import json
import sys

import pytest

from agentic_pipeline import activity_ledger, guard_adapter, guard_plugin


@pytest.fixture(autouse=True)
def _enabled(monkeypatch, tmp_path):
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #146 env var name, not a credential
    monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", str(tmp_path))  # g0:allow:secrets #424 env var name, not a credential


def _decide(command: str):
    return guard_plugin._on_pre_tool_call("terminal", {"command": command})


@pytest.mark.parametrize("command", [
    "sleep 30; cat out",
    "while true; do sleep 5; done",
    "until test -f x; do sleep 1; done",
    "for i in 1 2 3; do sleep 2; done",
    "echo hi && sleep 3",
    "Start-Sleep 5",
    "Start-Sleep -Seconds 5",
])
def test_poll_refused(command):
    directive = _decide(command)
    assert directive is not None
    assert directive["action"] == "block"
    assert "[G-P] don't poll; you are notified when a background command finishes." in directive["message"]
    assert activity_ledger.refusal_rule_id(directive["message"]) == "G-P"


@pytest.mark.parametrize("command", [
    'git commit -m "sleep later"',
    'gh pr create --title t --body "do not sleep 10 here"',
    "echo 'sleep 5'",
    "echo hi # sleep 5",
    "cat <<'EOF'\nsleep 10\nEOF",
    "git commit -F - <<'EOF'\nwait; sleep 10\nEOF",
    "ls sleep.txt",
])
def test_sleep_as_data_allowed(command):
    assert _decide(command) is None


def test_poll_block_shows_in_adapter_message(monkeypatch, tmp_path):
    message = guard_adapter.guard_directive("PowerShell", {"command": "Start-Sleep 5"}, str(tmp_path))
    assert message and "don't poll" in message


def test_poll_rule_off_when_disabled(monkeypatch):
    monkeypatch.setenv("PIPELINE_GUARD_DISABLE", "1")  # g0:allow:secrets #424 env var name, not a credential
    assert _decide("sleep 5") is None


def _hook_stdout(command: str, capsys, monkeypatch, tool="Bash") -> tuple[int, str]:
    payload = {"tool_name": tool, "tool_input": {"command": command}, "cwd": str(guard_adapter.Path.cwd())}
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    code = guard_adapter.main()
    return code, capsys.readouterr().out


def test_grep_allowed_with_additional_context(capsys, monkeypatch):
    code, out = _hook_stdout("grep -rn foo src", capsys, monkeypatch)
    assert code == 0
    data = json.loads(out)
    assert list(data) == ["hookSpecificOutput"]
    body = data["hookSpecificOutput"]
    assert body["hookEventName"] == "PreToolUse"
    assert "use the Grep/Read tools" in body["additionalContext"]
    assert "permissionDecision" not in body and "permissionDecision" not in data


@pytest.mark.parametrize("command", ["rg foo", "find . -name x", "cat a.txt", "head -5 a", "sed -n 1,5p f"])
def test_search_commands_nudged(command, capsys, monkeypatch):
    assert "use the Grep/Read tools" in _hook_stdout(command, capsys, monkeypatch)[1]


def test_powershell_search_nudged(capsys, monkeypatch):
    out = _hook_stdout("Select-String foo a.txt", capsys, monkeypatch, tool="PowerShell")[1]
    assert "use the Grep/Read tools" in out


@pytest.mark.parametrize("command", [
    "git status", "ls", "sed -i s/a/b/ f", "echo grep", "cat <<EOF > f\nx\nEOF", 'git commit -m "grep find"',
])
def test_no_nudge(command, capsys, monkeypatch):
    code, out = _hook_stdout(command, capsys, monkeypatch)
    assert code == 0
    assert out == ""


def test_nudge_disabled(capsys, monkeypatch):
    monkeypatch.setenv("PIPELINE_GUARD_DISABLE", "1")  # g0:allow:secrets #424 env var name, not a credential
    assert _hook_stdout("grep foo", capsys, monkeypatch) == (0, "")


def test_nudge_failure_allows_silently(capsys, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("x")

    monkeypatch.setattr(guard_plugin, "nudge", boom)
    assert _hook_stdout("grep foo", capsys, monkeypatch) == (0, "")


def test_blocked_call_has_no_nudge(capsys, monkeypatch):
    code, out = _hook_stdout("grep foo; sleep 5", capsys, monkeypatch)
    assert code == 2
    assert out == ""


def test_nudge_never_blocks_in_plugin():
    assert guard_plugin.nudge("terminal", {"command": "grep x"}) is not None
    assert _decide("grep x") is None
    assert guard_plugin.nudge("kanban_complete", {"command": "grep x"}) is None
