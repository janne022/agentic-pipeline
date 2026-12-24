"""`apipe run`: the belt that drives one feature from intake to a merge decision (issue #275).

All ports are fakes (see ``tests/belt_fakes.py``). The fake controller checks
every call against the real, frozen ``Controller`` API, so these tests also pin
the belt to the public surface while Group E reworks ``controller.py``.
"""
from __future__ import annotations

import collections
import inspect
import re
import time
from pathlib import Path

import pytest

from agentic_pipeline import belt
from belt_fakes import (
    EV_FAILED_ATTEMPT, EV_VERIFY_REQUESTED, HEAD_2, HEAD_3, Crash, FakeCI, FakeController, FakeMerge, FakeQA,
    FakeTime, FakeVerifier, FakeWorker,
)

EV_LEASE, EV_ROUTED, EV_VERIFIED = "LEASE_ACQUIRED", "DISPATCH_ROUTED", "MILESTONE_VERIFIED"
COUNTED = (EV_LEASE, EV_ROUTED, EV_VERIFY_REQUESTED, EV_VERIFIED,
           "CI_ADMITTED", "QA_REQUESTED", "REVIEW_APPROVED")


class Rig:
    def __init__(self, tmp_path: Path, **ctrl_kw):
        self.tmp_path = tmp_path
        self.ctrl = FakeController(**ctrl_kw)
        self.implementer = FakeWorker()
        self.verifier = FakeVerifier()
        self.ci = FakeCI()
        self.qa = FakeQA()
        self.merge = FakeMerge()
        self.preflight_calls: list[tuple[str, Path]] = []
        self.preflight_result = {"missing": [], "misconfigured": [], "unknown": []}
        self.strategy_calls: list[dict] = []
        self.time = FakeTime()
        self.sleeps = self.time.sleeps

    def preflight(self, harness, project):
        self.preflight_calls.append((harness, project))
        return self.preflight_result

    def strategy(self, root, milestone, surfaces, risk, architecture, visible_behavior, invariants=None):
        self.strategy_calls.append({"milestone": milestone, "invariants": list(invariants or [])})
        return {"milestone": milestone, "layers": ["unit"]}, {"why": "fake"}

    def belt(self, **kw) -> "belt.Belt":
        opts = dict(harness="claude", project=self.tmp_path, state_dir=self.tmp_path / "belt-state",
                    preflight=self.preflight, strategy=self.strategy, sleep=self.time.sleep,
                    clock=self.time.clock, worker_wait_seconds=120, ci_wait_seconds=60, changed_paths=lambda *_: ["src/x.py"],
                    descends=lambda *_: True, at_head=lambda *_: True)  # the fake heads are not git commits
        opts.update(kw)
        return belt.Belt(controller=self.ctrl, implementer=self.implementer, verifier=self.verifier, ci=self.ci,
                         qa=self.qa, merge=self.merge, **opts)

    def run(self, **kw) -> "belt.RunResult":
        return self.belt(**kw).run("feat")

    def event_counts(self) -> collections.Counter:
        return collections.Counter(e["event_type"] for e in self.ctrl.journal)

    def writes(self) -> list[str]:
        return [n for n, _ in self.ctrl.calls if n not in
                ("get_feature", "get_product_direction", "list_events", "check_quota_ceilings",
                 "failure_attempts", "plan_retry", "build_session_package")]


def _keys_unique(ctrl: FakeController) -> None:
    keys = [e["idempotency_key"] for e in ctrl.journal if e["idempotency_key"] is not None]
    dup = [k for k, n in collections.Counter(keys).items() if n > 1]
    assert not dup, f"duplicated journal events: {dup}"


# -- happy path ---------------------------------------------------------------

def test_end_to_end_intake_to_merge_decision(tmp_path):
    rig = Rig(tmp_path)
    res = rig.run()
    assert res.outcome == "merge_decision"
    assert res.exit_code == 0
    assert res.decision is None
    assert res.merge_verdict["decision"] == "MERGEABLE"
    assert rig.merge.calls == [(7, HEAD_2)]
    assert [m["state"] for m in rig.ctrl.feature["milestones"]] == ["VERIFIED", "VERIFIED"]
    assert rig.ctrl.feature["feature_state"] == "QA_APPROVED"
    seen = rig.event_counts()
    assert {k: seen[k] for k in COUNTED} == {
        EV_LEASE: 2, EV_ROUTED: 2, EV_VERIFY_REQUESTED: 2, EV_VERIFIED: 2,
        "CI_ADMITTED": 1, "QA_REQUESTED": 1, "REVIEW_APPROVED": 1}
    assert len(rig.implementer.starts) == 2
    _keys_unique(rig.ctrl)
    assert any("MERGEABLE" in line for line in res.render())


def test_step_order_follows_the_issue(tmp_path):
    rig = Rig(tmp_path)
    rig.run()
    order = [n for n in rig.writes()]
    first_m1 = order[: order.index("run_independent_milestone_verification") + 1]
    assert first_m1 == ["schedule_next_milestone", "resolve_milestone_routing", "acquire_lease",
                        "record_dispatch_routing", "request_milestone_verification",
                        "run_independent_milestone_verification"]
    tail = [n for n in order if n in ("observe_ci", "request_final_qa", "record_review_verdict")]
    assert tail == ["observe_ci", "request_final_qa", "record_review_verdict"]


def test_dispatch_routing_is_journaled_with_lease_and_run(tmp_path):
    rig = Rig(tmp_path)
    rig.run()
    routed = [kw for n, kw in rig.ctrl.calls if n == "record_dispatch_routing"]
    leases = [kw for n, kw in rig.ctrl.calls if n == "acquire_lease"]
    assert len(routed) == 2
    for r, lease in zip(routed, leases):
        assert r["lease_id"]
        assert r["run_id"] == lease["run_id"]
        assert r["idempotency_key"]
        assert r["_args"][2]["model"] == "fake-model"  # the routing returned by resolve_milestone_routing


def test_contract_invariants_reach_resolve_strategy_per_milestone(tmp_path):
    inv = [{"id": "INV-1", "statement": "s", "verification": "test", "milestone_ids": ["M2"], "case_ids": ["M2;case"]}]
    rig = Rig(tmp_path, invariants=inv)
    rig.run()
    by_m = {c["milestone"]: c["invariants"] for c in rig.strategy_calls}
    assert by_m["M1"] == []
    assert [i["id"] for i in by_m["M2"]] == ["INV-1"]
    assert [m for m, _ in rig.verifier.plans] == ["M1", "M2"]


def test_session_package_context_reaches_worker(tmp_path):
    rig = Rig(tmp_path)
    rig.run()
    assert all(r["record"]["role"] == "backend-worker" for r in rig.implementer.runs.values())


# -- preflight ----------------------------------------------------------------

def test_agent_role_preflight_runs_before_any_controller_write(tmp_path):
    rig = Rig(tmp_path)
    rig.run()
    assert rig.preflight_calls == [("claude", tmp_path)]


@pytest.mark.parametrize("field", ["missing", "misconfigured"])
def test_preflight_problem_refuses_without_writes(tmp_path, field):
    rig = Rig(tmp_path)
    rig.preflight_result = {"missing": [], "misconfigured": [], "unknown": [], field: ["qa-judge"]}
    with pytest.raises(belt.BeltConfigError) as exc:
        rig.run()
    assert exc.value.code == "agent_role_preflight_failed"
    assert "qa-judge" in str(exc.value)
    assert rig.writes() == []


def test_unknown_roles_are_reported_but_do_not_block(tmp_path):
    rig = Rig(tmp_path)
    rig.preflight_result = {"missing": [], "misconfigured": [], "unknown": ["extra-role"]}
    res = rig.run()
    assert res.outcome == "merge_decision"
    assert any("extra-role" in line for line in res.render())


# -- typed decision stops ----------------------------------------------------

def _assert_stop(res, reason, milestone=None):
    assert belt.STOP_REASONS == ("spec_ambiguity", "budget_exhausted", "oracle_correction",
                                 "product_direction", "owner_decision")
    assert res.outcome == "decision", res.render()
    assert res.exit_code == 1
    assert res.decision.reason == reason
    assert res.decision.reason in belt.STOP_REASONS
    if milestone is not None:
        assert res.decision.milestone_id == milestone
    text = "\n".join(res.render())
    assert f"STOP {reason}" in text
    assert re.search(r"^needed: \S", text, re.M), text
    assert "resume: apipe run --feature feat" in text


def test_stop_spec_ambiguity(tmp_path):
    rig = Rig(tmp_path)
    rig.implementer.outcomes = [{"state": "failed", "spec_ambiguous": True, "failing_ids": ["M1;case"],
                            "output": "which tenant?"}]
    res = rig.run()
    _assert_stop(res, "spec_ambiguity", "M1")
    assert rig.event_counts()[EV_FAILED_ATTEMPT] == 1


def test_stop_oracle_correction(tmp_path):
    rig = Rig(tmp_path)
    rig.ctrl.verification_fails["M1"] = [{"failing_ids": ["M1;case"], "oracle_invalid": True}]
    res = rig.run()
    _assert_stop(res, "oracle_correction", "M1")


def test_stop_budget_exhausted_by_repeated_product_failures(tmp_path):
    rig = Rig(tmp_path)
    rig.ctrl.verification_fails["M1"] = [{"failing_ids": ["M1;case"]}] * 3
    rig.implementer.outcomes = [{"head_sha": c * 40} for c in "abc"]  # each attempt changes the head (#677)
    res = rig.run()
    _assert_stop(res, "budget_exhausted", "M1")
    assert len(rig.implementer.starts) == 3  # retry, strong retry, then blocked
    assert rig.event_counts()[EV_FAILED_ATTEMPT] == 3


def test_stop_budget_exhausted_by_quota_ceiling(tmp_path):
    rig = Rig(tmp_path, quota_exceeded=True)
    res = rig.run()
    _assert_stop(res, "budget_exhausted", "M1")
    assert "LEASE_ACQUIRED" not in rig.event_counts()
    assert rig.implementer.starts == []


@pytest.mark.parametrize("state", ["pending", "stale"])
def test_stop_product_direction(tmp_path, state):
    rig = Rig(tmp_path, product_direction=state)
    res = rig.run()
    _assert_stop(res, "product_direction")
    assert rig.writes() == []


def test_approved_product_direction_does_not_stop(tmp_path):
    rig = Rig(tmp_path, product_direction="approved")
    assert rig.run().outcome == "merge_decision"


@pytest.mark.parametrize("state", ["PAUSED", "BLOCKED_EXTERNAL", "DRAFT", "CONTRACT_APPROVED"])
def test_stop_owner_decision_on_parked_feature(tmp_path, state):
    rig = Rig(tmp_path)
    rig.ctrl.feature["feature_state"] = state
    res = rig.run()
    _assert_stop(res, "owner_decision")
    assert state in "\n".join(res.render())
    assert rig.writes() == []


def test_draft_stop_names_approve_contract(tmp_path):
    rig = Rig(tmp_path)
    rig.ctrl.feature["feature_state"] = "DRAFT"
    res = rig.run()
    assert "apipe controller approve-contract" in res.decision.needed


def test_contract_approved_stop_names_spec_verification(tmp_path):
    rig = Rig(tmp_path)
    rig.ctrl.feature["feature_state"] = "CONTRACT_APPROVED"
    assert "record-spec-verification" in rig.run().decision.needed


class _StubSupervisor:
    """Stands in for ``ProcessSupervisor`` where a test only drives ``run_cli``'s own logic."""

    available = True
    closed = False

    def capabilities(self):
        return {"available": True, "reason": None}

    def close(self):
        self.closed = True


class _CliRig:
    def __init__(self, monkeypatch, tmp_path, recorded):
        self.rig = Rig(tmp_path)
        self.rig.ctrl.feature["canonical_worktree"] = str(recorded)
        self.projects: list[Path] = []
        monkeypatch.setattr(belt, "Controller", lambda db, **kw: self.rig.ctrl)
        monkeypatch.setattr(belt, "make_supervisor", _StubSupervisor)  # the real one makes pytest a subreaper
        monkeypatch.setattr(belt, "check_gh", lambda: None)  # no real gh
        monkeypatch.setattr(belt, "check_claude", lambda: None)  # no real claude
        monkeypatch.setattr(belt.agent_render, "validate", lambda *_: self.rig.preflight_result)

        def factory(project, state_dir=None, **_):
            self.projects.append(project)
            return belt.Ports(self.rig.implementer, self.rig.verifier, self.rig.ci, self.rig.qa, self.rig.merge)

        monkeypatch.setitem(belt.ADAPTERS, "claude", factory)

    def args(self, tmp_path, project=None):
        import argparse
        return argparse.Namespace(harness="claude", project=project, db=tmp_path / "c.db", feature="feat",
                                  as_json=True)


def test_run_without_project_uses_the_feature_worktree(tmp_path, monkeypatch, capsys):
    wt = tmp_path / "wt"
    wt.mkdir()
    cli = _CliRig(monkeypatch, tmp_path, wt)
    cli.rig.ctrl.feature["feature_state"] = "DRAFT"
    monkeypatch.chdir(tmp_path)
    belt.run_cli(cli.args(tmp_path))
    assert cli.projects == [wt.resolve()]


def test_run_with_other_project_exits_2_and_launches_nothing(tmp_path, monkeypatch, capsys):
    wt = tmp_path / "wt"
    other = tmp_path / "other"
    wt.mkdir()
    other.mkdir()
    cli = _CliRig(monkeypatch, tmp_path, wt)
    assert belt.run_cli(cli.args(tmp_path, other)) == 2
    assert "worktree_mismatch" in capsys.readouterr().err
    assert cli.projects == []
    assert cli.rig.writes() == []


def test_run_with_missing_recorded_worktree_exits_2(tmp_path, monkeypatch, capsys):
    cli = _CliRig(monkeypatch, tmp_path, tmp_path / "gone")
    assert belt.run_cli(cli.args(tmp_path)) == 2
    assert "worktree_missing" in capsys.readouterr().err
    assert cli.projects == []


def _repair_rig(tmp_path, *verdicts):
    rig = Rig(tmp_path)
    rig.qa.verdicts = list(verdicts)
    rig.implementer.outcomes = [{}, {}, {"head_sha": HEAD_3}]  # M1, M2, then the repair worker's new head
    rig.ci.head_of = lambda: rig.ctrl.feature["head_sha"]
    return rig


def test_defects_again_after_the_second_targeted_review_stop_with_the_defects(tmp_path):
    rig = _repair_rig(tmp_path, "DEFECTS_FOUND")
    rig.implementer.outcomes.append({"head_sha": "4" * 40})  # #823: the second repair; the old bound was one
    res = rig.run()
    _assert_stop(res, "owner_decision")
    assert "missing case" in res.decision.evidence["summary"]
    assert "the 2 bounded repair rounds are spent" in res.decision.evidence["summary"]
    assert rig.qa.reviews == 3
    assert len(rig.implementer.starts) == 4
    assert rig.merge.calls == []
    writes, starts = len(rig.ctrl.journal), len(rig.implementer.starts)
    _assert_stop(rig.run(), "owner_decision")
    assert (len(rig.ctrl.journal), len(rig.implementer.starts)) == (writes, starts)


# -- loops that are not stops --------------------------------------------------

def test_one_qa_defect_round_repairs_then_reaches_merge_decision(tmp_path):
    rig = _repair_rig(tmp_path, "DEFECTS_FOUND", "APPROVED")
    res = rig.run()
    assert res.outcome == "merge_decision", res.render()
    assert rig.qa.reviews == 2
    assert len(rig.implementer.starts) == 3
    assert "missing case" in rig.implementer.contexts[rig.implementer.starts[-1]]
    seen = rig.event_counts()
    assert (seen["REPAIR_RECORDED"], seen["QA_REQUESTED"], seen["TARGETED_VERIFICATION_RECORDED"]) == (1, 1, 1)  # g0:allow:secrets journal event names, not a credential
    assert rig.merge.calls == [(7, HEAD_3)]
    _keys_unique(rig.ctrl)


REPAIR_OPS = ["acquire_lease", "record_dispatch_routing", "record_checkpoint", "record_repair",
              "record_targeted_verification"]


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("op", REPAIR_OPS)
def test_crash_during_the_repair_resumes_with_one_repair_worker(tmp_path, op, when):
    rig = _repair_rig(tmp_path, "DEFECTS_FOUND", "APPROVED")
    nth = 3 if op in ("acquire_lease", "record_dispatch_routing") else 1
    getattr(rig.ctrl, f"crash_{when}")[op] = nth
    with pytest.raises(Crash):
        rig.run()
    res = rig.run()
    assert res.outcome == "merge_decision", res.render()
    assert len(rig.implementer.starts) == 3
    assert rig.event_counts()["REPAIR_RECORDED"] == 1
    _keys_unique(rig.ctrl)


def test_a_repair_worker_that_left_the_pr_stops_without_a_second_worker(tmp_path):
    rig = _repair_rig(tmp_path, "DEFECTS_FOUND")
    rig.implementer.outcomes[2] = {"head_sha": HEAD_3, "pr_number": 8}
    res = rig.run()
    _assert_stop(res, "owner_decision")
    assert "PR #8" in res.decision.evidence["summary"]
    assert len(rig.implementer.starts) == 3
    assert "REPAIR_RECORDED" not in rig.event_counts()


def test_a_usage_limit_releases_the_repair_lease_and_the_next_run_repairs(tmp_path):
    rig = _repair_rig(tmp_path, "DEFECTS_FOUND", "APPROVED")
    rig.implementer.outcomes[2:] = [{"state": "failed", "harness_limit": "resets 8pm"}, {"head_sha": HEAD_3}]
    res = rig.run()
    _assert_stop(res, "budget_exhausted")
    assert not any(m["active_lease_id"] for m in rig.ctrl.feature["milestones"])
    assert rig.run().outcome == "merge_decision"
    assert len(rig.implementer.starts) == 4


def test_a_lease_the_belt_did_not_start_gets_no_repair_worker(tmp_path):
    rig = _repair_rig(tmp_path, "DEFECTS_FOUND")
    rig.implementer.polls_until_done = 1
    rig.ctrl.crash_before["acquire_lease"] = 3
    with pytest.raises(Crash):
        rig.run()
    (tmp_path / "belt-state" / "feat.json").write_text('{"pr_number": 7}', encoding="utf-8")  # the record is lost
    rig.ctrl.acquire_lease("feat", "M2", worker_id="other", run_id="other", idempotency_key="other",
                           expected_revision=rig.ctrl.feature["revision"], repair=True)
    res = rig.run()
    _assert_stop(res, "owner_decision", "M2")
    assert "did not start its worker" in res.decision.evidence["summary"]
    assert len(rig.implementer.starts) == 2


def test_an_empty_schedule_on_an_unchanged_feature_stops_after_two_calls(tmp_path):
    rig = Rig(tmp_path)
    rig.ctrl.feature["feature_state"] = "ACTIVE"
    for m in rig.ctrl.feature["milestones"]:
        m["state"] = "BLOCKED_EXTERNAL"
    rig.ctrl.plan_retry = lambda *a, **k: {"action": "none", "retry": False}
    res = rig.run()
    _assert_stop(res, "owner_decision")
    assert "scheduled nothing twice" in res.decision.evidence["summary"]
    assert [n for n, _ in rig.ctrl.calls].count("schedule_next_milestone") == 2


def test_failed_ci_returns_work_to_the_implementer(tmp_path):
    rig = Rig(tmp_path)
    rig.implementer.outcomes = [{}, {}, {"head_sha": HEAD_3}]  # M1, M2, then the CI fix worker's new head
    rig.ci.states = ["failed", "passed"]
    rig.ci.head_of = lambda: rig.ctrl.feature["head_sha"]
    res = rig.run()
    assert res.outcome == "merge_decision"
    assert len(rig.implementer.starts) == 3 and rig.merge.calls == [(7, HEAD_3)]
    _keys_unique(rig.ctrl)


def test_infrastructure_failure_retries_without_a_stop(tmp_path):
    rig = Rig(tmp_path)
    rig.implementer.outcomes = [{"state": "failed", "infrastructure_error": True, "failing_ids": [], "output": "429"}]
    res = rig.run()
    assert res.outcome == "merge_decision"
    assert rig.event_counts()[EV_FAILED_ATTEMPT] == 1


def test_pending_ci_waits_then_resumes(tmp_path):
    rig = Rig(tmp_path)
    rig.ci.states = ["pending"]
    res = rig.run(ci_wait_seconds=30)
    assert res.outcome == "waiting"
    assert res.exit_code == 3
    assert res.decision is None
    assert rig.ci.observed == 2
    assert len(rig.sleeps) == 1
    assert "resume: apipe run --feature feat" in "\n".join(res.render())
    before = len(rig.implementer.starts)
    rig.ci.states = ["passed"]
    res2 = rig.run()
    assert res2.outcome == "merge_decision"
    assert len(rig.implementer.starts) == before
    _keys_unique(rig.ctrl)


@pytest.mark.parametrize("jump", [3600, -3600])
@pytest.mark.parametrize("waiting_for", ["ci", "worker"])
def test_a_wall_clock_jump_neither_ends_nor_extends_a_wait(tmp_path, monkeypatch, waiting_for, jump):
    """#854: ``apipe run`` passes no clock, so the belt's default measures both waits."""
    assert inspect.signature(belt.Belt).parameters["clock"].default is time.monotonic
    rig = Rig(tmp_path)
    if waiting_for == "ci":
        rig.ci.states = ["pending"]
    else:
        rig.implementer.polls_until_done = 10**9
    real, offset, sleeps = time.time, [0], []
    monkeypatch.setattr(time, "time", lambda: real() + offset[0])

    def sleep(seconds):
        offset[0] = jump
        sleeps.append(seconds)
        assert len(sleeps) <= 100, "the wait did not end"
        time.sleep(min(seconds, 0.05))

    started = time.monotonic()
    res = rig.run(clock=time.monotonic, sleep=sleep, ci_wait_seconds=0.5, worker_wait_seconds=0.5)
    assert res.outcome == "waiting"
    assert time.monotonic() - started >= 0.5
    assert time.time() - real() == pytest.approx(jump, abs=5)


def test_worker_still_running_waits_and_resume_does_not_relaunch(tmp_path):
    rig = Rig(tmp_path)
    rig.implementer.polls_until_done = 4
    res = rig.run(worker_wait_seconds=30)
    assert res.outcome == "waiting"
    assert res.exit_code == 3
    assert len(rig.implementer.starts) == 1
    res2 = rig.run(worker_wait_seconds=120)
    assert res2.outcome == "merge_decision"
    assert len(rig.implementer.starts) == 2  # M1 observed to completion, then M2: no second M1 launch
    assert len(set(rig.implementer.starts)) == 2


# -- crash and resume ----------------------------------------------------------

def _baseline(tmp_path) -> collections.Counter:
    rig = Rig(tmp_path / "baseline")
    (tmp_path / "baseline").mkdir()
    assert rig.run().outcome == "merge_decision"
    return rig.event_counts()


PER_MILESTONE_OPS = ["schedule_next_milestone", "resolve_milestone_routing", "acquire_lease",
                     "record_dispatch_routing", "request_milestone_verification",
                     "run_independent_milestone_verification"]
ONCE_OPS = ["observe_ci", "request_final_qa", "record_review_verdict"]
CRASH_POINTS = [(op, nth) for op in PER_MILESTONE_OPS for nth in (1, 2)] + [(op, 1) for op in ONCE_OPS]


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize(("op", "nth"), CRASH_POINTS)
def test_crash_then_rerun_resumes_without_duplicate_events(tmp_path, op, when, nth):
    base = _baseline(tmp_path)
    rig = Rig(tmp_path)
    getattr(rig.ctrl, f"crash_{when}")[op] = nth
    with pytest.raises(Crash):
        rig.run()
    res = rig.run()
    assert res.outcome == "merge_decision", res.render()
    seen = rig.event_counts()
    assert {k: seen[k] for k in COUNTED} == {k: base[k] for k in COUNTED}
    assert len(rig.implementer.starts) == len(set(rig.implementer.starts)) == 2
    _keys_unique(rig.ctrl)


def test_crash_after_worker_launch_does_not_launch_twice(tmp_path):
    rig = Rig(tmp_path)
    rig.implementer.crash_after_start = 1
    with pytest.raises(Crash):
        rig.run()
    res = rig.run()
    assert res.outcome == "merge_decision"
    assert len(rig.implementer.starts) == 2
    assert rig.event_counts()["LEASE_ACQUIRED"] == 2


def test_rerun_after_merge_decision_writes_nothing(tmp_path):
    rig = Rig(tmp_path)
    rig.run()
    journal = len(rig.ctrl.journal)
    starts = len(rig.implementer.starts)
    res = rig.run()
    assert res.outcome == "merge_decision"
    assert len(rig.ctrl.journal) == journal
    assert len(rig.implementer.starts) == starts
    assert len(rig.merge.calls) == 2  # merge-decision is read-only and re-evaluated


def test_rerun_of_a_stop_repeats_the_same_stop_without_writes(tmp_path):
    rig = Rig(tmp_path)
    rig.ctrl.verification_fails["M1"] = [{"failing_ids": ["M1;case"], "oracle_invalid": True}]
    rig.run()
    journal = len(rig.ctrl.journal)
    res = rig.run()
    _assert_stop(res, "oracle_correction", "M1")
    assert len(rig.ctrl.journal) == journal


def _assert_oracle_refusal_wait(res):
    assert res.outcome == "waiting", res.render()
    assert res.exit_code == 3
    assert "M1" in res.waiting_on
    assert "oracle failure with no failing case ids" in res.waiting_on


def test_verifier_oracle_failure_without_case_ids_waits_on_owner_and_is_not_refiled(tmp_path):
    rig = Rig(tmp_path)
    rig.ctrl.verification_fails["M1"] = [{"failing_ids": [], "oracle_invalid": True, "output": "bad oracle"}]
    res = rig.run()
    _assert_oracle_refusal_wait(res)
    assert "bad oracle" in res.waiting_on
    assert rig.event_counts()[EV_FAILED_ATTEMPT] == 0
    calls = [n for n, _ in rig.ctrl.calls].count("record_failed_attempt")
    assert calls == 1
    journal, starts = len(rig.ctrl.journal), len(rig.implementer.starts)
    for _ in range(2):
        _assert_oracle_refusal_wait(rig.run())
    assert [n for n, _ in rig.ctrl.calls].count("record_failed_attempt") == calls
    assert len(rig.ctrl.journal) == journal
    assert len(rig.implementer.starts) == starts


def test_worker_oracle_failure_without_case_ids_waits_on_owner(tmp_path):
    rig = Rig(tmp_path)
    rig.implementer.outcomes = [{"state": "failed", "oracle_invalid": True, "failing_ids": [" "], "output": "x"}]
    _assert_oracle_refusal_wait(rig.run())
    calls = [n for n, _ in rig.ctrl.calls].count("record_failed_attempt")
    _assert_oracle_refusal_wait(rig.run())
    assert [n for n, _ in rig.ctrl.calls].count("record_failed_attempt") == calls == 1


def test_owner_recording_the_failure_with_ids_releases_the_refused_wait(tmp_path):
    rig = Rig(tmp_path)
    rig.ctrl.verification_fails["M1"] = [{"failing_ids": [], "oracle_invalid": True}]
    _assert_oracle_refusal_wait(rig.run())
    rig.ctrl.record_failed_attempt("feat", "M1", recorder="owner", idempotency_key="owner-fail",
                                   failing_ids=["M1;case"], output="", oracle_invalid=True)
    calls = [n for n, _ in rig.ctrl.calls].count("record_failed_attempt")
    res = rig.run()
    assert not (res.outcome == "waiting" and "oracle failure with no failing case ids" in res.waiting_on), res.render()
    _assert_stop(res, "oracle_correction", "M1")
    assert [n for n, _ in rig.ctrl.calls].count("record_failed_attempt") == calls


def test_other_controller_errors_from_filing_still_propagate(tmp_path):
    rig = Rig(tmp_path)
    rig.ctrl.verification_fails["M1"] = [{"failing_ids": ["M1;case"]}]

    def boom(*a, **kw):
        raise belt.ControllerError("invalid_recorder", "$.recorder", "nonempty string", "")
    rig.ctrl.record_failed_attempt = boom
    with pytest.raises(belt.ControllerError):
        rig.run()


def test_belt_never_merges(tmp_path):
    rig = Rig(tmp_path)
    rig.run()
    names = {n for n, _ in rig.ctrl.calls}
    assert not names & {"submit_release", "verify_landing", "evaluate_release"}


# -- public API only, CLI ------------------------------------------------------

def test_belt_uses_only_the_public_controller_surface():
    src = Path(belt.__file__).read_text(encoding="utf-8")
    assert "_controller_" not in src
    assert not re.search(r"\b(controller|ctrl|self\.controller|self\._controller)\._[a-z]", src)
    assert not re.search(r"\bsqlite3\b", src)


def test_cli_run_help_lists_flags(capsys):
    from agentic_pipeline import cli
    with pytest.raises(SystemExit) as exc:
        cli.main(["run", "--help"])
    assert exc.value.code == 0
    out = capsys.readouterr().out
    for flag in ("--feature", "--harness", "--db", "--json"):
        assert flag in out


def test_cli_run_refuses_harness_without_adapter(tmp_path, capsys, monkeypatch):
    from agentic_pipeline import cli
    monkeypatch.setattr(belt, "ADAPTERS", {})
    code = cli.main(["run", "--feature", "feat", "--harness", "claude", "--db", str(tmp_path / "c.db")])
    assert code == 2
    assert "harness_adapter_unavailable" in capsys.readouterr().err
    assert not (tmp_path / "c.db").exists()
