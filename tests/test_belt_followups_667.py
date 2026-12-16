"""Belt follow-ups of #667: a refused final QA request stops the belt, an empty invariant layer is named, and
journal snapshots no longer carry the coverage and invariants lists.

The belt, the failure policy and the controller are real where the behaviour lives; only the ports are fakes."""
from __future__ import annotations

import sys

import pytest

from agentic_pipeline import verify_sequence
from agentic_pipeline.controller import ControllerError
from test_belt_run import Rig

INV = {"id": "INV-1", "statement": "never lost", "verification": "property", "milestone_ids": ["M1"],
       "case_ids": ["M1;case"]}


def _qa_rig(tmp_path, monkeypatch, behaviour):
    rig = Rig(tmp_path)
    calls = []

    def refuse(feature_id, **kw):
        calls.append(kw["idempotency_key"])
        return behaviour()

    monkeypatch.setattr(rig.ctrl, "request_final_qa", refuse)
    return rig, calls


def _raise(category):
    def go():
        raise ControllerError("qa_not_admissible", "$.ci_state", "admissible", "x", category=category,
                              retryable=False, required_action="fix the thing")
    return go


def test_a_refused_final_qa_request_stops_after_one_attempt_with_the_controllers_code(tmp_path, monkeypatch):
    rig, calls = _qa_rig(tmp_path, monkeypatch, _raise("ACCEPTANCE_GAP"))
    result = rig.run()
    assert result.outcome == "decision" and result.exit_code == 1, result.render()
    assert result.decision.evidence["code"] == "qa_not_admissible"
    assert "qa_not_admissible" in result.decision.evidence["summary"]
    assert len(calls) == 1


def test_the_same_not_admitted_result_twice_stops_naming_its_reasons(tmp_path, monkeypatch):
    rig, calls = _qa_rig(tmp_path, monkeypatch, lambda: {"admitted": False, "reasons": ["NO_PR"]})
    result = rig.run()
    assert result.outcome == "decision" and result.exit_code == 1, result.render()
    assert "NO_PR" in result.decision.evidence["summary"] and result.decision.evidence["code"] == "NO_PR"
    assert len(calls) == 2  # the first refusal may have moved the head; the identical second one cannot


@pytest.mark.parametrize("category", ["INFRA_WAIT", "CI_WAIT"])
def test_a_wait_category_is_not_a_refusal(tmp_path, monkeypatch, category):
    rig, _ = _qa_rig(tmp_path, monkeypatch, _raise(category))
    with pytest.raises(ControllerError):
        rig.run()


# -- an invariant layer that selects no test -----------------------------------------------------

def _empty_layer_rig(tmp_path, monkeypatch, code, layer="property-based"):
    rig = Rig(tmp_path, invariants=[INV])
    verifies = []

    def verify(feature_id, milestone_id, **kw):
        verifies.append(milestone_id)
        err = ControllerError("verification_command_failed", "$.exit_code", "exit_code == 0", code,
                              category="ACCEPTANCE_GAP")
        err.exit_code = code
        raise err

    monkeypatch.setattr(rig.ctrl, "run_independent_milestone_verification", verify)
    checks = [{"layer": "unit", "command_argv": ["x"], "case_ids": ["M1;case"], "environment": "e"},
              {"layer": layer, "command_argv": ["y"], "case_ids": ["M1;case"], "environment": "e"}]
    return rig, verifies, (lambda *a, **k: ({"checks": checks[1:] if code == 5 else checks}, {}))


def test_an_invariant_layer_without_a_marked_test_fails_naming_the_layer_and_invariant(tmp_path, monkeypatch):
    rig, verifies, strategy = _empty_layer_rig(tmp_path, monkeypatch, 5)
    result = rig.run(strategy=strategy)
    assert result.outcome == "decision" and result.exit_code == 1, result.render()
    assert result.decision.reason == "oracle_correction"
    summary = result.decision.evidence["summary"]
    assert "invariant INV-1 demands layer property-based but no test is marked property-based" in summary, summary
    assert len(rig.implementer.starts) == 1  # no second worker for a missing test
    assert verifies == ["M1"]


def test_the_empty_layer_of_a_verify_sequence_is_named_too(tmp_path, monkeypatch):
    rig, _, strategy = _empty_layer_rig(tmp_path, monkeypatch, verify_sequence.EMPTY_BASE + 1)
    result = rig.run(strategy=strategy)
    assert result.decision.reason == "oracle_correction", result.render()
    assert "INV-1 demands layer property-based" in result.decision.evidence["summary"]
    assert len(rig.implementer.starts) == 1


def test_exit_5_of_a_check_that_is_not_an_invariant_layer_stays_a_product_failure(tmp_path, monkeypatch):
    rig, _, _ = _empty_layer_rig(tmp_path, monkeypatch, 5)
    strategy = lambda *a, **k: ({"checks": [{"layer": "unit", "command_argv": ["x"], "case_ids": ["M1;case"],
                                             "environment": "e"}]}, {})  # noqa: E731
    result = rig.run(strategy=strategy)
    assert "demands layer" not in str(result.render())
    assert len(rig.implementer.starts) > 1  # retried as a product failure


# -- journal snapshots ------------------------------------------------------------------------------

def test_journal_snapshots_leave_out_coverage_and_invariants_but_get_feature_has_them(tmp_path):
    sys.path.insert(0, str(__import__("pathlib").Path(__file__).parent / "v2"))
    from test_belt_real_e2e import FID, _rig
    _, ctrl, _run = _rig(tmp_path)
    full = ctrl.get_feature(FID)
    assert full["contract"]["coverage"] and full["contract"]["invariants"]
    with ctrl._connect() as conn:
        snaps = [r[0] for r in conn.execute(
            "SELECT result_snapshot_json FROM journal_events WHERE feature_id = ?", (FID,))]
    assert snaps and any('"contract"' in s for s in snaps)
    for s in snaps:
        assert '"coverage"' not in s and '"invariants"' not in s
    assert ctrl.verify_journal_replay(FID)
