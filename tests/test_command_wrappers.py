"""Wrappers (timeout, env, xargs, nohup, time, command) in the guard and the ledger (#518)."""

from __future__ import annotations

import pytest

from agentic_pipeline import activity_ledger, guard_plugin
from agentic_pipeline.command_wrappers import command_from


def _guard_poll(command: str) -> bool:
    result = guard_plugin._on_pre_tool_call("terminal", {"command": command})
    return bool(result) and "G-P" in str(result)


def _guard_search(command: str) -> bool:
    return guard_plugin.nudge("terminal", {"command": command}) is not None


def _ledger_poll(command: str) -> bool:
    return "poll" in activity_ledger.misuse_categories(command)


def _ledger_search(command: str) -> bool:
    return "shell-search" in activity_ledger.misuse_categories(command)


# command, is a poll, is a search
CASES = [
    ("timeout 5 sleep 1", True, False),
    ("timeout -k 5 10 sleep 1", True, False),
    ("timeout --signal=KILL 5 sleep 1", True, False),
    ("timeout --kill-after 5 10 sleep 1", True, False),
    ("env -u X A=1 sleep 1", True, False),
    ("env --unset X sleep 1", True, False),
    ("nohup timeout 5 sleep 1", True, False),
    ("time timeout 5 sleep 1", True, False),
    ("xargs -n 1 sleep", True, False),
    ("timeout 5 pytest -k sleep", False, False),
    ("command -v sleep", False, False),
    ("xargs -I sleep echo sleep", False, False),
    ("env A=sleep make", False, False),
    ("timeout 5", False, False),
    ("env", False, False),
    ("env -S 'sleep 1'", False, False),
    ("timeout 5 env", False, False),
    ("xargs -n 1 grep foo", False, True),
    ("env A=1 grep foo", False, True),
    ("timeout 5 grep foo", False, True),
    ("nohup rg foo", False, True),
    ("sleep 1", True, False),
    ("grep foo", False, True),
]
# Intended differences, kept out of CASES: only the ledger counts `tail` as a
# search (see test_intended_differences).


@pytest.mark.parametrize(("command", "poll", "search"), CASES)
def test_shared_case_table(command, poll, search):
    assert _guard_poll(command) is poll
    assert _ledger_poll(command) is poll
    assert _guard_search(command) is search
    assert _ledger_search(command) is search


def test_intended_differences():
    # only the ledger counts `tail` as a search
    assert _guard_search("tail -n 5 x") is False
    assert _ledger_search("tail -n 5 x") is True
    assert _ledger_search("timeout 5 tail x") is True
    assert _guard_search("timeout 5 tail x") is False


@pytest.mark.parametrize("command", [
    "while sleep 5; do date; done",
    "until sleep 5; do date; done",
])
def test_ledger_records_poll_in_loop_condition(command):
    assert "poll" in activity_ledger.misuse_categories(command)


@pytest.mark.parametrize(("tokens", "expected"), [
    (["timeout", "5", "sleep", "1"], ["sleep", "1"]),
    (["timeout", "-k5", "10", "x"], ["x"]),
    (["timeout", "--", "5", "x"], ["x"]),
    (["env", "-C", "d", "A=1", "x"], ["x"]),
    (["env", "--chdir=d", "x"], ["x"]),
    (["xargs", "-n1", "x"], ["x"]),
    (["xargs", "--max-args", "2", "x"], ["x"]),
    (["nohup", "-p", "x"], ["x"]),
    (["command", "-p", "x"], ["x"]),
    (["command", "-v", "x"], []),
    (["env", "-S", "x y"], []),
    (["timeout", "5"], []),
    ([], []),
    (["A=1"], []),
])
def test_command_from(tokens, expected):
    assert command_from(tokens) == expected


def test_guard_copy_is_pinned_to_the_shared_module():
    """guard_plugin may import only the stdlib, so it carries a copy of the reader."""
    import ast
    import inspect

    from agentic_pipeline import command_wrappers

    def definitions(module):
        tree = ast.parse(inspect.getsource(module))
        out = {}
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.Assign)):
                name = node.name if isinstance(node, ast.FunctionDef) else ast.unparse(node.targets[0])
                out[name] = ast.dump(node)
        return out

    shared = definitions(command_wrappers)
    guard = definitions(guard_plugin)
    assert "command_from" in shared and len(shared) >= 12
    for name, dumped in shared.items():
        assert guard.get(name) == dumped, f"guard_plugin copy of {name} differs"


def test_nesting_is_bounded():
    tokens = ["nohup"] * 50 + ["sleep", "1"]
    assert command_from(tokens) == []
