"""The belt re-verifies earlier milestones on a new head before it verifies the milestone that moved it (#669).

Real Belt, Controller, ClaudeVerifier and strategy. Fakes: the model (each worker commits its milestone's files, so
every milestone has its own head), QA, CI and merge. Evidence counts only for the exact head, so M2's commit makes
M1's evidence stale; the belt runs M1's independent verification again on the new head, in dependency order.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import belt, belt_claude
from test_belt_real_e2e import _CI, _Merge, _QA
from test_belt_supervised_run import FIRST, SECOND, _two_milestones
from test_controller import ATTESTING, TEST_REPO, _controller, _init_git_repo
from test_verify_slug_cases import SAVED

pytestmark = pytest.mark.real_spec_verification
ROOT = Path(__file__).resolve().parents[2]
FID = "feat-a"


class _Stop(Exception):
    """Ends a run at a chosen point so the test can read the controller's state."""


class _PerMilestoneWorker:
    """Commits the files of the milestone it is given: M1 and M2 end on different heads."""

    def __init__(self, worktree: Path, stop_at: int | None = None) -> None:
        self.worktree, self.runs, self.starts, self.stop_at = worktree, {}, [], stop_at

    def start(self, task, role, context, ownership):
        self.starts.append(task["milestone_id"])
        if self.stop_at is not None and len(self.starts) >= self.stop_at:
            raise _Stop(task["milestone_id"])
        spec = FIRST if task["milestone_id"] == "M1" else SECOND
        for name, text in spec["files"].items():
            (self.worktree / name).write_text(text)
        subprocess.run(["git", "add", "."], cwd=self.worktree, check=True)
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", f"implement {task['milestone_id']}"],
                       cwd=self.worktree, check=True)
        self.runs[task["run_id"]] = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.worktree,
                                                            text=True).strip()
        return {"run_id": task["run_id"], "milestone_id": task["milestone_id"]}

    def observe(self, run):
        return {"state": "completed", "head_sha": self.runs[run["run_id"]], "pr_number": 7, "changed_paths": [],
                "tests_run": [], "failing_ids": [], "output": "done"}


class _Scripted(belt_claude.ClaudeVerifier):
    """Real plans; the verification numbered in ``fail`` exits non-zero naming its layer and case ids; the one
    numbered in ``stop_at`` ends the run before it executes anything."""

    def __init__(self, project, fail=None, stop_at=None) -> None:
        super().__init__(project)
        self.fail, self.stop_at, self.n, self.milestones, self.cur = fail or {}, stop_at, 0, [], None

    def plan(self, feature, milestone, strategy):
        self.n += 1
        self.milestones.append(milestone["id"])
        if self.n == self.stop_at:
            raise _Stop(milestone["id"])
        real = super().plan(feature, milestone, strategy)
        self.cur = self.fail.get(self.n)
        if self.cur is None:
            return real
        failing = json.dumps([[sys.executable, "-c", "import sys; sys.exit(1)"]])
        return dict(real, command_argv=[sys.executable, "-m", "agentic_pipeline.verify_sequence", failing],
                    layer=self.cur[0], environment="python-test")

    def diagnose(self, strategy, exit_code):
        return {"layer": self.cur[0], "failing_ids": list(self.cur[1])} if self.cur else None


def _rig(tmp_path, *, fail=None, stop_verify_at=None, stop_worker_at=None, prepare=None):
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    shutil.copytree(ROOT / "skills", repo / "skills")
    if prepare is not None:
        prepare(repo)  # more files of the base commit
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "skills"], cwd=repo, check=True)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    ctrl = _controller().Controller(tmp_path / "c.db", supervisor=ATTESTING)
    state = ctrl.create_feature(FID, repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=base, idempotency_key="create")
    ctrl.approve_contract(FID, contract=_two_milestones(), approver="planner",
                          expected_revision=state["revision"], idempotency_key="approve")
    ctrl.record_spec_verification(FID, verifier="spec-verifier", planner="planner",
                                  contract_hash=ctrl.get_feature(FID)["contract_sha256"], verdict="ACCEPTED",
                                  findings=["ok"])
    ci = _CI()
    ci.worktree = repo
    verifier = _Scripted(repo, fail, stop_verify_at)
    run = belt.Belt(ctrl, _PerMilestoneWorker(repo, stop_worker_at), verifier, ci, _QA(), _Merge(),
                    harness="claude", project=repo, state_dir=tmp_path / "belt", preflight=lambda *_: {})
    return ctrl, run, repo


def _head(repo: Path) -> str:
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()


def test_a_later_milestones_commit_leads_to_a_merge_decision_with_the_earlier_one_reverified(tmp_path):
    ctrl, run, repo = _rig(tmp_path)
    result = run.run(FID)
    assert result.outcome == "merge_decision" and result.merge_verdict["decision"] == "MERGEABLE", result.render()
    f = ctrl.get_feature(FID)
    assert [f["milestones"][m]["state"] for m in ("M1", "M2")] == ["VERIFIED", "VERIFIED"]
    head = _head(repo)
    assert f["head_sha"] == head and f["milestones"]["M1"]["verified_head_sha"] == head
    with ctrl._connect() as conn:
        rows = conn.execute("SELECT milestone_id, head_sha, valid FROM evidence_records WHERE feature_id = ? "
                            "ORDER BY created_at", (FID,)).fetchall()
    assert [(r["milestone_id"], r["valid"]) for r in rows if r["head_sha"] == head] == [("M1", 1), ("M2", 1)]
    assert len([r for r in rows if r["milestone_id"] == "M1"]) == 2  # a run on each head, never carried over
    assert run.verifier.milestones == ["M1", "M1", "M2"]  # dependency order, earlier first
    assert len(run.implementer.starts) == 2


def test_the_new_head_invalidation_is_journaled(tmp_path):
    ctrl, run, _ = _rig(tmp_path)
    run.run(FID)
    with ctrl._connect() as conn:
        rows = conn.execute("SELECT milestone_id, details_json FROM journal_events WHERE feature_id = ? "
                            "AND event_type = 'REQUEST_MILESTONE_VERIFICATION' ORDER BY seq",  # g0:allow:secrets public event enum name, not a credential
                            (FID,)).fetchall()
    details = [json.loads(r["details_json"]) for r in rows]
    assert [r["milestone_id"] for r in rows] == ["M1", "M2"]
    assert "invalidated_milestones" not in details[0] and details[1]["invalidated_milestones"] == ["M1"]


def test_an_earlier_milestone_broken_by_the_new_commit_fails_the_attempt_of_the_current_one(tmp_path):
    # verification 1 is M1 on its own head, 2 is M1 re-run on M2's head: it fails
    ctrl, run, repo = _rig(tmp_path, fail={2: ("unit", [SAVED])}, stop_worker_at=3)
    with pytest.raises(_Stop):  # the retry schedules the stale M1 for a worker: the test reads the state before it
        run.run(FID)
    f = ctrl.get_feature(FID)
    assert f["milestones"]["M2"]["state"] in ("FAILED_RETRYABLE", "CHECKPOINTED", "QUEUED"), f["milestones"]["M2"]
    attempts = ctrl.failure_attempts(FID, "M2")
    assert len(attempts) == 1 and attempts[0]["classification"] == "product"
    text = json.dumps(attempts[0], default=str)
    assert "M1" in text and SAVED in text and _head(repo)[:12] in text, text
    assert ctrl.failure_attempts(FID, "M1") == []
    assert run.verifier.milestones == ["M1", "M1"]  # M2 was not verified


def test_evidence_for_the_old_head_is_not_accepted_for_the_new_one(tmp_path):
    ctrl, run, repo = _rig(tmp_path, stop_verify_at=2)
    with pytest.raises(_Stop):  # ends where the belt is about to re-verify M1 on M2's head
        run.run(FID)
    f = ctrl.get_feature(FID)
    assert f["head_sha"] == _head(repo) and f["milestones"]["M1"]["verified_head_sha"] is None
    assert f["milestones"]["M1"]["state"] != "VERIFIED"
    refused = ctrl.request_final_qa(FID, head_sha=f["head_sha"], pr_number=7, expected_revision=f["revision"],
                                    idempotency_key="qa-early")
    assert not refused.get("admitted") and "MILESTONES_INCOMPLETE" in json.dumps(refused, default=str), refused
    with ctrl._connect() as conn:
        valid = conn.execute("SELECT valid FROM evidence_records WHERE feature_id = ? AND milestone_id = 'M1'",
                             (FID,)).fetchall()
    assert [r["valid"] for r in valid] == [0]


def test_a_single_milestone_feature_runs_no_reverification(tmp_path):
    from test_belt_real_e2e import _rig as single_rig
    _, ctrl, run = single_rig(tmp_path)
    result = run.run(FID)
    assert result.outcome == "merge_decision", result.render()
    assert run._stale_earlier(ctrl.get_feature(FID), ctrl.get_feature(FID)["milestones"]["M1"]) == []


def test_an_oracle_failure_of_an_earlier_milestone_stops_without_burning_the_current_budget(tmp_path):
    """#699: M1's verifier reports an invalid oracle on M2's head: no worker can fix it, so the run stops."""
    ctrl, run, repo = _rig(tmp_path, stop_worker_at=3)
    real, calls = ctrl.run_independent_milestone_verification, []

    def verify(fid, mid, **kw):
        calls.append(mid)
        if len(calls) == 2:  # M1 re-run on M2's head
            return {"verification": {"passed": False, "failing_ids": [SAVED], "oracle_invalid": True,
                                     "output": "the oracle test asserts the wrong thing"}}
        return real(fid, mid, **kw)

    ctrl.run_independent_milestone_verification = verify
    result = run.run(FID)
    assert result.outcome == "decision" and result.decision.reason == "oracle_correction", result.render()
    summary = result.decision.evidence["summary"]
    assert "M1" in summary and SAVED in summary and _head(repo)[:12] in summary, summary
    attempts = ctrl.failure_attempts(FID, "M2")
    assert [(a["classification"], a["consumed_budget"]) for a in attempts] == [("oracle", 0)]
    assert len(run.implementer.starts) == 2  # no worker was scheduled for it


def test_an_empty_invariant_layer_of_an_earlier_milestone_stops_without_burning_the_current_budget(tmp_path):
    """#699: M1's invariant layer selects no test on M2's head (exit 5, run for real by the controller)."""
    ctrl, run, repo = _rig(tmp_path, stop_worker_at=3)
    real_plan = run.verifier.plan

    def plan(feature, milestone, strategy):
        planned = real_plan(feature, milestone, strategy)
        if run.verifier.n != 2:  # only M1's re-run on M2's head
            return planned
        strategy["checks"] = [{"layer": "property-based", "case_ids": [SAVED]}]
        return dict(planned, command_argv=[sys.executable, "-c", "import sys; sys.exit(5)"])

    run.verifier.plan = plan
    result = run.run(FID)
    assert result.outcome == "decision" and result.decision.reason == "oracle_correction", result.render()
    summary = result.decision.evidence["summary"]
    assert "earlier milestone M1" in summary and SAVED in summary and _head(repo)[:12] in summary, summary
    assert "no test is marked property-based" in summary, summary
    attempts = ctrl.failure_attempts(FID, "M2")
    assert [(a["classification"], a["consumed_budget"]) for a in attempts] == [("oracle", 0)], attempts
    assert len(run.implementer.starts) == 2  # M1's and M2's own runs; none for the failure


@pytest.mark.parametrize("ids", [[], [" "]])
def test_an_invalid_oracle_of_an_earlier_milestone_without_case_ids_stops_and_charges_nothing(tmp_path, ids):
    """#742: the controller refuses an oracle failure without case ids, so the belt stops and files nothing."""
    ctrl, run, repo = _rig(tmp_path)
    real, calls = ctrl.run_independent_milestone_verification, []

    def verify(fid, mid, **kw):
        calls.append(mid)
        if len(calls) == 2:  # M1 re-run on M2's head
            return {"verification": {"passed": False, "failing_ids": ids, "oracle_invalid": True, "output": "bad oracle"}}
        return real(fid, mid, **kw)

    ctrl.run_independent_milestone_verification = verify
    result = run.run(FID)
    assert result.outcome == "decision" and result.decision.reason == "oracle_correction", result.render()
    assert result.decision.milestone_id == "M1"
    summary = result.decision.evidence["summary"]
    assert "earlier milestone M1" in summary and _head(repo)[:12] in summary and "bad oracle" in summary, summary
    assert ctrl.failure_attempts(FID, "M1") == [] and ctrl.failure_attempts(FID, "M2") == []
    assert len(run.implementer.starts) == 2  # M1's and M2's own runs; none for the failure
    # resume: M1 is verified again (the oracle is fine now), no worker is needed
    again = run.run(FID)
    assert again.outcome == "merge_decision", again.render()
    assert len(run.implementer.starts) == 2 and calls == ["M1", "M1", "M1", "M2"]


def _flag_second_verification(ctrl, **flags):
    """M1's re-run on M2's head (the second verification) returns a failure carrying ``flags``."""
    real, calls = ctrl.run_independent_milestone_verification, []

    def verify(fid, mid, **kw):
        calls.append(mid)
        if len(calls) == 2:
            return {"verification": {"passed": False, "failing_ids": [SAVED], "output": "flagged", **flags}}
        return real(fid, mid, **kw)

    ctrl.run_independent_milestone_verification = verify


def test_an_infrastructure_error_of_an_earlier_milestone_burns_no_product_budget(tmp_path):
    ctrl, run, _ = _rig(tmp_path, stop_worker_at=3)
    _flag_second_verification(ctrl, infrastructure_error=True)
    try:
        run.run(FID)
    except _Stop:  # the retry may schedule a worker: the attempt is already filed
        pass
    attempts = ctrl.failure_attempts(FID, "M2")
    assert [(a["classification"], a["consumed_budget"]) for a in attempts] == [("infrastructure", 0)], attempts


def test_a_spec_ambiguity_of_an_earlier_milestone_stops_with_the_spec_decision(tmp_path):
    ctrl, run, _ = _rig(tmp_path, stop_worker_at=3)
    _flag_second_verification(ctrl, spec_ambiguous=True)
    result = run.run(FID)
    assert result.outcome == "decision" and result.decision.reason == "spec_ambiguity", result.render()
    assert "M1" in result.decision.evidence["summary"], result.decision.evidence
    attempts = ctrl.failure_attempts(FID, "M2")
    assert [a["consumed_budget"] for a in attempts] == [0], attempts
    assert len(run.implementer.starts) == 2


def test_a_product_failure_of_an_earlier_milestone_still_consumes_the_current_budget(tmp_path):
    ctrl, run, _ = _rig(tmp_path, fail={2: ("unit", [SAVED])}, stop_worker_at=3)
    with pytest.raises(_Stop):
        run.run(FID)
    attempts = ctrl.failure_attempts(FID, "M2")
    assert [(a["classification"], a["consumed_budget"]) for a in attempts] == [("product", 1)]


def test_stale_earlier_terminates_on_a_dependency_cycle_and_picks_one_milestone_first():
    f = {"milestones": [{"id": i, "state": "QUEUED", "depends_on": [d]} for i, d in (("A", "B"), ("B", "A"))]
         + [{"id": "C", "state": "QUEUED", "depends_on": []}]}
    fake = type("B", (), {"st": {"verified_ids": ["A", "B", "C"]}})()
    got = belt.Belt._stale_earlier(fake, f, {"id": "C"})
    # the cycle is broken by taking one milestone first (listed order); the other then has its dependency met
    assert [x["id"] for x in got] == ["A", "B"]
