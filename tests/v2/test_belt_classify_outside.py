"""The real Belt, Controller and failure policy classify a failure outside the milestone and an unchanged retry (#677).

Only the model, QA, CI and merge ports are fakes. The verification-command boundary is injected: a scripted
ClaudeVerifier makes the supervised command exit non-zero and names the failing layer and ids, as a multi-layer
strategy's verify_sequence run does. Run 2's `DB_CASE` (a check in none of M1's cases or invariants) is such an id.
"""
from __future__ import annotations

import json
import sys

from agentic_pipeline import belt_claude
from test_belt_real_e2e import FID, _Implementer, _rig
from test_verify_slug_cases import REFUSED, SAVED, TESTS

OUTSIDE = "DB_CASE"
PASS = None


class _Verifier(belt_claude.ClaudeVerifier):
    """Scripted outcomes, one per verification: None runs the real checks, (layer, ids) fails that layer."""

    def __init__(self, project, script, bind=True) -> None:
        super().__init__(project)
        self.script, self.current, self.bind = list(script), None, bind

    def plan(self, feature, milestone, strategy):
        # bind=False: a milestone with no cases is refused by the real plan (#676 layer_without_cases), so the
        # scripted run starts from the plan shape the controller still wants (the contract's cases submitted)
        real = (super().plan(feature, milestone, strategy) if self.bind
                else {"command_argv": [], "case_ids": [SAVED, REFUSED], "layer": "", "environment": ""})
        self.current = self.script.pop(0) if self.script else None
        if self.current is None:
            return real
        failing = json.dumps([[sys.executable, "-c", "import sys; sys.exit(1)"]])
        return dict(real, command_argv=[sys.executable, "-m", "agentic_pipeline.verify_sequence", failing],
                    layer=self.current[0], environment="python-test")

    def diagnose(self, strategy, exit_code):
        return {"layer": self.current[0], "failing_ids": list(self.current[1])} if self.current else None


class _SameHead(_Implementer):
    """A worker that changes nothing after its first run: the head stays the same."""

    def start(self, task, role, context, ownership):
        if not self.runs:
            return super().start(task, role, context, ownership)
        self.starts.append(task["run_id"])
        self.runs[task["run_id"]] = next(iter(self.runs.values()))
        return {"run_id": task["run_id"], "milestone_id": task["milestone_id"]}


def _run(tmp_path, script, same_head=False):
    _, ctrl, run = _rig(tmp_path)
    run.verifier = _Verifier(run.verifier.project, script)
    if same_head:
        impl = run.implementer
        run.implementer = _SameHead(impl.worktree, impl.tests)
    return ctrl, run, run.run(FID)


def test_a_failure_outside_the_milestone_stops_after_one_worker_naming_the_check(tmp_path):
    ctrl, run, result = _run(tmp_path, [("security", [OUTSIDE])])
    assert result.outcome == "decision" and result.exit_code == 1, result.render()
    assert result.decision.reason == "oracle_correction"
    summary = result.decision.evidence["summary"]
    assert OUTSIDE in summary and "security" in summary and "python-test" in summary, summary
    assert "not part of milestone M1" in summary
    assert len(run.implementer.starts) == 1
    rows = ctrl.failure_attempts(FID, "M1")
    assert [(r["classification"], r["consumed_budget"]) for r in rows] == [("oracle", 0)]


def test_a_milestone_without_case_ids_never_classifies_a_failure_as_outside(tmp_path, monkeypatch):
    """F1: nothing to compare with (no milestone cases, no invariant cases), so a failure stays a product failure."""
    import copy
    _, ctrl, run = _rig(tmp_path)  # the controller refuses a contract without case ids, so strip them from the state
    real = ctrl.get_feature

    def stripped(fid):
        f = copy.deepcopy(real(fid))
        for m in f["milestones"].values() if isinstance(f["milestones"], dict) else f["milestones"]:
            m["case_ids"] = []
        if f.get("contract"):
            f["contract"]["invariants"] = []
        return f

    monkeypatch.setattr(ctrl, "get_feature", stripped)
    run.verifier = _Verifier(run.verifier.project, [("unit", [OUTSIDE])] * 3, bind=False)
    result = run.run(FID)
    assert result.decision.reason == "budget_exhausted", result.render()
    assert len(run.implementer.starts) == 3
    monkeypatch.undo()
    summary = result.decision.evidence["summary"]
    assert "unit" in summary and OUTSIDE in summary and "not part of" not in summary, summary
    assert all(r["classification"] == "product" for r in ctrl.failure_attempts(FID, "M1"))


def test_the_failing_ids_of_the_bound_plan_are_compared_with_the_milestone(tmp_path):
    """F2: no hand-fed ids: diagnose after the plan bound the milestone cases reports ids inside the milestone."""
    _, ctrl, run = _rig(tmp_path)
    verifier = run.verifier
    f = ctrl.get_feature(FID)
    m = f["milestones"]["M1"]
    strategy = run._strategy(f, m)
    verifier.plan(f, m, strategy)
    got = verifier.diagnose(strategy, belt_claude.verify_sequence.FAIL_BASE)
    assert got and set(got["failing_ids"]) <= {SAVED, REFUSED}, got
    assert run._outside_milestone(f, m, got) is None


def test_a_contract_case_failing_then_fixed_still_retries_and_succeeds(tmp_path):
    ctrl, run, result = _run(tmp_path, [("unit", [SAVED]), PASS])
    assert result.outcome == "merge_decision", result.render()
    assert len(run.implementer.starts) == 2
    assert [r["classification"] for r in ctrl.failure_attempts(FID, "M1")] == ["product"]


def test_the_same_contract_case_on_the_same_head_stops_with_no_change(tmp_path):
    ctrl, run, result = _run(tmp_path, [("unit", [SAVED])] * 3, same_head=True)
    assert result.outcome == "decision" and result.exit_code == 1, result.render()
    summary = result.decision.evidence["summary"]
    assert "no change since attempt 1: same head, same failing checks" in summary and SAVED in summary, summary
    assert len(run.implementer.starts) == 2  # not the full budget
    assert len(ctrl.failure_attempts(FID, "M1")) == 2


def test_a_real_run_with_the_real_bound_plan_stops_naming_the_layer_and_the_ids(tmp_path):
    """The real ClaudeVerifier.plan (cases bound, layer sets) and diagnose: nothing scripted, a real failing check."""
    _, ctrl, run = _rig(tmp_path, TESTS.replace(f"@pytest.mark.case({REFUSED!r})\n", ""))
    assert type(run.verifier) is belt_claude.ClaudeVerifier
    result = run.run(FID)
    assert result.decision.reason == "budget_exhausted", result.render()
    summary = result.decision.evidence["summary"]
    assert "integration" in summary and REFUSED in summary and "not part of" not in summary, summary


def test_budget_exhausted_names_the_layer_and_the_check_ids(tmp_path):
    ctrl, run, result = _run(tmp_path, [("integration", [REFUSED])] * 3)
    assert result.decision.reason == "budget_exhausted", result.render()
    summary = result.decision.evidence["summary"]
    assert "integration" in summary and REFUSED in summary, summary
    assert len(run.implementer.starts) == 3
