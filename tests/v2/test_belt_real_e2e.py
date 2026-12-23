"""The real Belt, Controller, ClaudeVerifier and resolve_strategy together verify slug contract cases (#663).

Only the model-backed and GitHub ports (implementer, QA, CI, merge) are fakes. The attesting
supervisor is injected into the Controller as tests/v2/test_verify_slug_cases.py does: production has no
trusted runtime (#168) and refuses independent verification without one.
"""
from __future__ import annotations

import shutil
import subprocess
import time
from pathlib import Path

import pytest

from agentic_pipeline import _controller_dispatch as _dispatch, belt, belt_claude, lease_clock
from test_controller import ATTESTING, TEST_REPO, _controller, _init_git_repo
from test_verify_slug_cases import REFUSED, SAVED, TESTS, _contract

pytestmark = pytest.mark.real_spec_verification  # the test records the spec verdict itself, as the belt's owner does
ROOT = Path(__file__).resolve().parents[2]
FID = "feat-a"


def _single_milestone_contract() -> dict:
    """M1 only, on the api surface, so the strategy has a unit and an integration check."""
    contract = _contract()
    contract["milestones"] = [dict(contract["milestones"][0], surfaces=["api"], visible_behavior=False)]
    contract["milestones"][0]["case_ids"] = [SAVED, REFUSED]
    contract["requirements"] = contract["requirements"][:1]
    contract["coverage"] = [c for c in contract["coverage"] if c["requirement_id"] == "REQ-PUB-1"]
    contract["invariants"] = [dict(contract["invariants"][0], milestone_ids=["M1"], case_ids=[SAVED])]
    contract.pop("asvs", None)
    return contract


class _Implementer:
    """Stands in for the model: commits the tagged tests to the feature worktree, then reports completion."""

    def __init__(self, worktree: Path, tests: str) -> None:
        self.worktree, self.tests, self.runs, self.starts = worktree, tests, {}, []

    def start(self, task, role, context, ownership):
        self.starts.append(task["run_id"])
        (self.worktree / "test_pages.py").write_text(self.tests)
        (self.worktree / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n.venv/\nuv.lock\n")
        (self.worktree / "pyproject.toml").write_text(
            '[project]\nname = "target"\nversion = "0"\ndependencies = ["pytest"]\n')
        subprocess.run(["git", "add", "."], cwd=self.worktree, check=True)
        subprocess.run(["git", "commit", "-q", "--allow-empty", "-m", "implement"], cwd=self.worktree, check=True)
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=self.worktree, text=True).strip()
        self.runs[task["run_id"]] = head
        return {"run_id": task["run_id"], "milestone_id": task["milestone_id"]}

    def observe(self, run):
        return {"state": "completed", "head_sha": self.runs[run["run_id"]], "pr_number": 7,
                "changed_paths": ["test_pages.py"], "tests_run": [], "failing_ids": [], "output": "done"}


class _CI:
    def observe(self, repo, pr_number):
        return {"state": "passed", "head": subprocess.check_output(
            ["git", "rev-parse", "HEAD"], cwd=self.worktree, text=True).strip()}


class _QA:
    def review(self, feature_id, *, head_sha, pr_number, prompt=None):
        return {"verdict": "APPROVED", "reviewer": "qa-judge", "defects": [], "review_content": "ok"}


class _Merge:
    def decide(self, pr_number, head_sha):
        return {"pr": pr_number, "repo": TEST_REPO, "head_sha": head_sha, "decision": "MERGEABLE", "conditions": []}


def _rig(tmp_path, tests=TESTS, **belt_kw):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    shutil.copytree(ROOT / "skills", repo / "skills")  # resolve_strategy reads the target's skills/
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "skills"], cwd=repo, check=True)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    ctrl = ctrl_mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    state = ctrl.create_feature(FID, repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=base, idempotency_key="create")
    ctrl.approve_contract(FID, contract=_single_milestone_contract(), approver="planner",
                          expected_revision=state["revision"], idempotency_key="approve")
    ctrl.record_spec_verification(FID, verifier="spec-verifier", planner="planner",
                                  contract_hash=ctrl.get_feature(FID)["contract_sha256"], verdict="ACCEPTED",
                                  findings=["ok"])
    ci = _CI()
    ci.worktree = repo
    ports = belt_claude.ClaudeVerifier(repo)
    run = belt.Belt(ctrl, _Implementer(repo, tests), ports, ci, _QA(), _Merge(), harness="claude", project=repo,
                    state_dir=tmp_path / "belt", preflight=lambda *_: {}, **belt_kw)
    return ctrl_mod, ctrl, run


def test_belt_verifies_slug_cases_from_the_stored_contract(tmp_path):
    _, ctrl, run = _rig(tmp_path)
    result = run.run(FID)
    assert ctrl.get_feature(FID)["milestones"]["M1"]["state"] == "VERIFIED", result.render()
    assert result.outcome == "merge_decision" and result.merge_verdict["decision"] == "MERGEABLE"


class _Clock:
    """The controller's lease clock, moved by hand: real time passing moves the wall and the boot clock."""

    def __init__(self) -> None:
        self.offset = 0.0

    def time(self) -> float:
        return time.time() + self.offset

    def clock_gettime(self, clock_id: int) -> float:
        return time.clock_gettime(clock_id) + self.offset

    def __getattr__(self, name):
        return getattr(time, name)


class _LongWorker(_Implementer):
    """A worker that takes ``hours`` (on the controller's clock) before it reports completion."""

    def __init__(self, *a, clock: _Clock, hours: float) -> None:
        super().__init__(*a)
        self.clock, self.hours = clock, hours

    def observe(self, run):
        self.clock.offset += self.hours * 3600
        return super().observe(run)


def _long_run(tmp_path, monkeypatch, *, worker_hours, wait_hours):
    clock = _Clock()
    monkeypatch.setattr(_dispatch, "time", clock)
    monkeypatch.setattr(lease_clock, "time", clock)
    _, ctrl, run = _rig(tmp_path, worker_wait_seconds=wait_hours * 3600)
    run.implementer = _LongWorker(run.implementer.worktree, TESTS, clock=clock, hours=worker_hours)
    return ctrl, run


def test_a_worker_that_outlasts_the_default_lease_ttl_still_completes_and_verifies(tmp_path, monkeypatch):
    # 3 hours is far past the controller's default 1800 s TTL, inside the 4 hour worker wait.
    ctrl, run = _long_run(tmp_path, monkeypatch, worker_hours=3, wait_hours=4)
    result = run.run(FID)
    assert ctrl.get_feature(FID)["milestones"]["M1"]["state"] == "VERIFIED", result.render()
    assert result.outcome == "merge_decision"


def test_the_lease_ttl_follows_the_worker_wait(tmp_path, monkeypatch):
    # A worker of 1.5 hours is within a 2 hour wait but a 1 hour wait times it out: the lease ends with the wait.
    ctrl, run = _long_run(tmp_path, monkeypatch, worker_hours=1.5, wait_hours=2)
    assert run.run(FID).outcome == "merge_decision"
    (tmp_path / "short").mkdir()
    ctrl, run = _long_run(tmp_path / "short", monkeypatch, worker_hours=1.5, wait_hours=0.5)
    result = run.run(FID)
    assert result.outcome == "decision" and result.decision.evidence["code"] == "stale_or_fenced_lease", result.render()


def test_an_expired_lease_at_verification_is_a_typed_stop_and_is_never_replaced_silently(tmp_path, monkeypatch):
    """#742: no traceback, nothing verified, the same lease on a re-run; a new one only after the owner expires it."""
    ctrl, run = _long_run(tmp_path, monkeypatch, worker_hours=1.5, wait_hours=0.5)
    result = run.run(FID)
    assert result.outcome == "decision" and result.exit_code == 1, result.render()
    assert result.decision.reason == "owner_decision" and result.decision.milestone_id == "M1"
    lines = result.render()
    assert any(x.startswith("needed: ") and "apipe controller expire-leases" in x for x in lines), lines
    assert f"resume: apipe run --feature {FID}" in lines
    lease = ctrl.get_feature(FID)["milestones"]["M1"]["active_lease_id"]
    assert lease == result.decision.evidence["lease_id"]

    again = run.run(FID)
    assert again.decision.evidence["code"] == "stale_or_fenced_lease", again.render()
    m = ctrl.get_feature(FID)["milestones"]["M1"]
    assert m["active_lease_id"] == lease and m["state"] != "VERIFIED"
    assert len(set(run.implementer.starts)) == 1  # the same run id, which an adapter never launches twice
    assert ctrl.failure_attempts(FID, "M1") == []

    assert ctrl.expire_leases() == [lease]  # the owner's explicit step
    run.implementer.hours = 0
    done = run.run(FID)
    assert done.outcome == "merge_decision", done.render()


def test_another_refusal_of_the_verification_request_is_not_turned_into_the_lease_stop(tmp_path):
    _, ctrl, run = _rig(tmp_path)

    def refuse(*a, **kw):
        raise belt.ControllerError("revision_conflict", "$.expected_revision", "current", 0)

    ctrl.request_milestone_verification = refuse
    with pytest.raises(belt.ControllerError) as other:
        run.run(FID)
    assert other.value.code == "revision_conflict"


def test_belt_does_not_verify_an_untagged_slug_case_and_names_it(tmp_path):
    _, ctrl, run = _rig(tmp_path, TESTS.replace(f"@pytest.mark.case({REFUSED!r})\n", ""))
    result = run.run(FID)
    assert ctrl.get_feature(FID)["milestones"]["M1"]["state"] != "VERIFIED"
    failure = run.st["dispatch"]["failure"]
    assert result.outcome == "decision" and failure["failing_ids"] == [REFUSED]
    assert "failing layer: integration" in failure["output"], failure["output"]
