"""git accepts any unambiguous prefix of a long option: the push rules must too (#437)."""

from __future__ import annotations

import pytest

from agentic_pipeline import guard_plugin

PUSH = "git pu" + "sh"


@pytest.fixture
def guard(monkeypatch, tmp_path):
    monkeypatch.delenv("PIPELINE_GUARD_DISABLE", raising=False)  # g0:allow:secrets #146 env var name, not a credential
    workspace = str(tmp_path)
    monkeypatch.setenv("HERMES_KANBAN_WORKSPACE", workspace)  # g0:allow:secrets #437 env var name, not a credential
    return guard_plugin


def _run(guard, command):
    return guard._on_pre_tool_call(tool_name="terminal", args={"command": command})


@pytest.mark.parametrize("tail", [
    "--mir origin",
    "--mirr origin",
    "--al origin",
    "origin --al",
    "origin --mir",
    "--mir origin feat/x",
    "--mirr origin feat/x",
    "--al origin feat/x",
    "origin --al feat/x",
    "--bran origin feat/x",
    "--f origin feat/x",  # ambiguous prefix: conservative
    "--zzz origin feat/x",  # unknown option: conservative
    "--a origin feat/x",  # --all or --atomic
])
def test_abbreviated_or_unknown_push_all_flags_are_blocked(guard, tail):
    result = _run(guard, f"{PUSH} {tail}")
    assert result is not None and result["action"] == "block", tail
    assert "G-A" in result["message"]


@pytest.mark.parametrize("tail", [
    "--mir origin feat/x",
    "--al origin feat/x",
    "origin --al feat/x",
    "--f origin feat/x",
])
def test_abbreviated_push_all_keeps_every_branch_message(guard, tail):
    result = _run(guard, f"{PUSH} {tail}")
    assert "refused a git push of every branch to origin" in result["message"]


@pytest.mark.parametrize("command", [
    f"{PUSH} origin HEAD:refs/heads/feature",
    f"{PUSH} --force-with-lease origin feat/x",
    f"{PUSH} --force-with-lea origin feat/x",
    f"{PUSH} --force-with-lease=feat/x origin feat/x",
    f"{PUSH} --force-if-includes origin feat/x",
    f"{PUSH} --force-if origin feat/x",
    f"{PUSH} --set-up origin feat/x",
    f"{PUSH} --repo=somewhere origin feat/x",
])
def test_resolvable_options_stay_allowed(guard, command):
    assert _run(guard, command) is None, command


def test_canonical_push_option_resolution(guard):
    canon = guard._canonical_push_option
    assert canon("--mir") == "--mirror"
    assert canon("--al") == "--all"
    assert canon("--all") == "--all"
    assert canon("--force-with-lease") == "--force-with-lease"
    assert canon("--force-with-lea") == "--force-with-lease"
    with_value = canon("--force-with-lease=x")  # g0:allow:secrets #437 git option name, not a credential
    assert with_value == "--force-with-lease"
    assert canon("--force-if-includes") == "--force-if-includes"
    assert canon("--force-if") == "--force-if-includes"
    assert canon("--force") == "--force"  # exact match beats longer options
    assert canon("--f") is None  # ambiguous
    assert canon("--zzz") is None  # unknown
    assert canon("--re") is None  # repo, receive-pack, recurse-submodules
