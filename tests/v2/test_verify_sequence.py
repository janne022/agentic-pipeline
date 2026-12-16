"""A multi-layer milestone is VERIFIED only when every strategy check passes (#646)."""
from __future__ import annotations

import sys

import pytest

from agentic_pipeline import belt_claude, verify_sequence
from test_controller import M1_CASE_IDS
from test_verification_reservation import _ready_to_verify, _setup, _verify_kwargs


def _plan(second_code: int) -> dict:
    ok = [sys.executable, "-c", "pass"]
    bad = [sys.executable, "-c", f"raise SystemExit({second_code})"]
    strategy = {"checks": [
        {"layer": "unit", "command_argv": ok, "environment": "python-unit", "case_ids": list(M1_CASE_IDS)},
        {"layer": "integration", "command_argv": bad, "environment": "postgresql-rls", "case_ids": ["M1;integration"]}]}
    return belt_claude.ClaudeVerifier().plan({}, {"id": "M1"}, strategy)


def _state(ctrl) -> str:
    return ctrl.get_feature("feat-a")["milestones"]["M1"]["state"]


def test_run_all_stops_at_first_failure_and_names_it():
    ok, bad = [sys.executable, "-c", "pass"], [sys.executable, "-c", "raise SystemExit(3)"]
    empty = [sys.executable, "-c", "raise SystemExit(5)"]
    assert verify_sequence.run_all([ok, ok]) == 0
    assert verify_sequence.run_all([ok, bad, ok]) == verify_sequence.FAIL_BASE + 1
    assert verify_sequence.run_all([ok, empty, bad]) == verify_sequence.EMPTY_BASE + 1  # no test collected (#667)
    assert verify_sequence.run_all([["definitely-not-a-command-646"]]) == verify_sequence.FAIL_BASE
    assert verify_sequence.run_all([]) == 2 and verify_sequence.run_all([[]]) == 2
    assert verify_sequence.main(["not json"]) == 2 and verify_sequence.main([]) == 2


def test_second_layer_fails_milestone_is_not_verified(tmp_path):
    ctrl_mod, ctrl, repo, head = _setup(tmp_path)
    released = _ready_to_verify(ctrl_mod, ctrl, repo, head)
    kw = _plan(second_code=3)
    with pytest.raises(ctrl_mod.ControllerError) as failed:
        ctrl.run_independent_milestone_verification(
            "feat-a", "M1", **{**_verify_kwargs(repo, kw["command_argv"], released["revision"]),
                               "case_ids": kw["case_ids"], "layer": kw["layer"], "environment": kw["environment"]})
    assert failed.value.code == "verification_command_failed"
    assert failed.value.exit_code == verify_sequence.FAIL_BASE + 1
    assert _state(ctrl) != "VERIFIED"


def test_all_layers_pass_milestone_is_verified(tmp_path):
    ctrl_mod, ctrl, repo, head = _setup(tmp_path)
    released = _ready_to_verify(ctrl_mod, ctrl, repo, head)
    kw = _plan(second_code=0)
    ctrl.run_independent_milestone_verification(
        "feat-a", "M1", **{**_verify_kwargs(repo, kw["command_argv"], released["revision"]),
                           "case_ids": kw["case_ids"], "layer": kw["layer"], "environment": kw["environment"]})
    assert _state(ctrl) == "VERIFIED"


def test_layer_two_failing_ids_reach_the_real_controller_failure_record(tmp_path):
    ctrl_mod, ctrl, repo, head = _setup(tmp_path)
    released = _ready_to_verify(ctrl_mod, ctrl, repo, head)
    ok = [sys.executable, "-c", "pass"]
    bad = [sys.executable, "-c", "raise SystemExit(3)"]
    strategy = {"checks": [
        {"layer": "unit", "command_argv": ok, "environment": "python-unit", "case_ids": list(M1_CASE_IDS)},
        {"layer": "integration", "command_argv": bad, "environment": "postgresql-rls", "case_ids": ["M1;integration"]}]}
    kw = belt_claude.ClaudeVerifier().plan({}, {"id": "M1"}, strategy)
    with pytest.raises(ctrl_mod.ControllerError) as failed:
        ctrl.run_independent_milestone_verification(
            "feat-a", "M1", **{**_verify_kwargs(repo, kw["command_argv"], released["revision"]),
                               "case_ids": kw["case_ids"], "layer": kw["layer"], "environment": kw["environment"]})
    diag = belt_claude.ClaudeVerifier().diagnose(strategy, failed.value.exit_code)
    assert diag == {"layer": "integration", "failing_ids": ["M1;integration"]}
    row = ctrl.record_failed_attempt(
        "feat-a", "M1", recorder="belt", idempotency_key="fail-646", failing_ids=diag["failing_ids"],
        output="layer integration failed", infrastructure_error=False, oracle_invalid=False, spec_ambiguous=False)
    assert "M1;integration" in str(row)
