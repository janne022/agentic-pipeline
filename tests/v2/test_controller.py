"""Comprehensive unit, SQLite persistence, concurrency, and crash-recovery tests for P2 controller."""
from __future__ import annotations

import copy
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import multiprocessing
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import pytest


class AttestingSupervisor:
    """Test stand-in for the trusted runtime #168 still lacks.

    Production constructs ``Controller`` without a supervisor and is refused
    verification, outbox dispatch and worktree reuse. These lifecycle tests
    exercise what runs once a supervisor attests isolation.
    """

    def attests_writers_terminated(self, worktree: str, lease_id: str) -> bool:
        return True

    def attests_verifier_isolation(self, feature_id: str, milestone_id: str) -> bool:
        return True

    def attests_supervised_dispatch(self, feature_id: str) -> bool:
        return True


ATTESTING = AttestingSupervisor()


def _same_state(full: dict, receipt: dict) -> bool:
    """get_feature carries the contract's coverage and invariants lists; receipts and snapshots only their counts (#667)."""
    def strip(s: dict) -> dict:
        drop = ("coverage", "invariants", "coverage_count", "invariants_count")
        return {**s, "contract": {k: v for k, v in s["contract"].items() if k not in drop}}
    return strip(full) == strip(receipt)


def _controller():
    import importlib.util
    assert importlib.util.find_spec("agentic_pipeline.controller"), "P2 controller module is missing"
    from agentic_pipeline import controller
    return controller


TEST_REPO = "janne022/agentic-pipeline"  # g0:allow:secrets docs/pipeline-v2/program.md public repository identifier


# All case ids (happy path plus failure path) a milestone of _sample_contract requires.
M1_CASE_IDS = ["public-page;renders", "public-page;renders;fails"]
M2_CASE_IDS = ["themes;tenant-isolated", "themes;tenant-isolated;fails"]


def _sample_contract(contract_sha: str | None = None) -> dict:
    return {
        "id": "participant-appearance",
        "version": 1,
        "schema_version": 2, "contract_sha256": contract_sha or ("0" * 64),
        "invariants": [{"id": "INV-THEME-1", "statement": "Saved themes stay tenant scoped", "verification": "test", "milestone_ids": ["M2"], "case_ids": ["themes;tenant-isolated"]}],
        "requirements": [
            {
                "id": "REQ-PUB-1",
                "description": "Public signup page renders and persists",
                "assurance": [{"kind": "scenario", "reference": "public-page;renders"}],
            },
            {
                "id": "REQ-THEME-1",
                "description": "Tenant-scoped saved themes",
                "assurance": [{"kind": "scenario", "reference": "themes;tenant-isolated"}],
            },
        ],
        "coverage": [
            {"requirement_id": "REQ-PUB-1", "case_ids": ["public-page;renders", "public-page;renders;fails"], "layer": "browser-e2e"},
            {"requirement_id": "REQ-THEME-1", "case_ids": ["themes;tenant-isolated", "themes;tenant-isolated;fails"], "layer": "security"},
            # every other layer the milestones' risk, surfaces and visible behaviour demand needs a case (#676)
            *({"requirement_id": "REQ-PUB-1", "case_ids": ["public-page;renders"], "layer": layer}
              for layer in ("unit", "integration", "accessibility", "visual-regression")),
            *({"requirement_id": "REQ-THEME-1", "case_ids": ["themes;tenant-isolated"], "layer": layer}
              for layer in ("unit", "integration", "browser-e2e", "accessibility", "visual-regression")),
        ],
        "milestones": [
            {
                "id": "M1",
                "depends_on": [],
                "requirements": ["REQ-PUB-1"],
                "case_ids": ["public-page;renders", "public-page;renders;fails"],
                "failure_case_ids": ["public-page;renders;fails"],
                "surfaces": ["ui", "api"],
                "risk": "low",
                "architecture": "served-web",
                "visible_behavior": True,
            },
            {
                "id": "M2",
                "depends_on": ["M1"],
                "requirements": ["REQ-THEME-1"],
                "case_ids": ["themes;tenant-isolated", "themes;tenant-isolated;fails"],
                "failure_case_ids": ["themes;tenant-isolated;fails"],
                "surfaces": ["db", "auth", "ui"],
                "risk": "high",
                "architecture": "served-postgresql",
                "visible_behavior": True,
            },
        ],
        # M2 has an auth surface, so the contract needs an ASVS mapping (#364).
        "asvs": {"version": "5.0.0", "in_scope": ["V8.2"],
                 "mappings": [{"category": "V8.2", "requirement_ids": ["REQ-THEME-1"], "invariant_ids": [],
                               "asvs_ids": ["V8.2.1"]}]},
    }


def _init_git_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "janne022"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "jannis020609@gmail.com"], cwd=path, check=True)
    (path / "app.txt").write_text("initial\n")
    (path / "features").mkdir(exist_ok=True)
    (path / "features" / "spec.feature").write_text("Feature: Spec\n  Scenario: S\n    Given x\n    Then y\n")
    subprocess.run(["git", "add", "."], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=path, text=True).strip()


def _attempt_acquire_in_worker(args: tuple[str, str, str, str, int]) -> dict:
    db_path, feature_id, milestone_id, worker_id, revision = args
    from agentic_pipeline import controller
    ctrl = controller.Controller(Path(db_path), supervisor=ATTESTING)
    try:
        res = ctrl.acquire_lease(
            feature_id,
            milestone_id,
            worker_id=worker_id,
            run_id=f"run-{worker_id}",
            expected_revision=revision,
            ttl_seconds=60,
            idempotency_key=f"acq-{worker_id}",
        )
        return {"ok": True, "lease_id": res["lease"]["lease_id"]}
    except controller.ControllerError as exc:
        return {"ok": False, "code": exc.code, "category": exc.category}


def test_separate_state_machines_and_exhaustive_transition_guards(tmp_path):
    ctrl_mod = _controller()
    db_path = tmp_path / "controller.db"
    repo_dir = tmp_path / "repo"
    head = _init_git_repo(repo_dir)
    ctrl = ctrl_mod.Controller(db_path, supervisor=ATTESTING)

    state = ctrl.create_feature(
        "participant-appearance",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="feat/participant",
        base_sha=head,
        idempotency_key="create-1",
    )
    assert state["feature_state"] == "DRAFT"
    assert state["qa_state"] == "NOT_REQUESTED"
    assert state["ci_state"] == "NOT_STARTED"
    assert state["revision"] == 1

    # Illegal transition before contract approval: cannot ready or activate feature
    with pytest.raises(ctrl_mod.ControllerError) as exc:
        ctrl.schedule_next_milestone("participant-appearance", expected_revision=state["revision"], idempotency_key="bad-sched")
    assert exc.value.code == "illegal_feature_transition"

    # Approve contract
    contract = _sample_contract()
    state = ctrl.approve_contract(
        "participant-appearance",
        contract=contract,
        expected_revision=state["revision"],
        approver="planner",
        idempotency_key="approve-1",
    )
    assert state["feature_state"] == "READY"
    assert state["milestones"]["M1"]["state"] == "QUEUED"
    assert state["milestones"]["M2"]["state"] == "QUEUED"

    # M2 depends on M1 -> cannot lease M2 while M1 is not VERIFIED
    with pytest.raises(ctrl_mod.ControllerError) as exc:
        ctrl.acquire_lease(
            "participant-appearance",
            "M2",
            worker_id="w1",
            run_id="run-1",
            expected_revision=state["revision"],
            idempotency_key="lease-m2-early",
        )
    assert exc.value.code == "milestone_dependency_unsatisfied"

    # Schedule picks earliest ready milestone M1
    sched = ctrl.schedule_next_milestone("participant-appearance", expected_revision=state["revision"], idempotency_key="sched-1")
    assert sched["scheduled_milestone_id"] == "M1"

    # Illegal transition table checks across all 4 state dimensions
    assert ctrl_mod.can_transition_feature("DRAFT", "CONTRACT_APPROVED") is True
    assert ctrl_mod.can_transition_feature("DRAFT", "MERGE_READY") is False
    assert ctrl_mod.can_transition_feature("ACTIVE", "QA_APPROVED") is False
    assert ctrl_mod.can_transition_milestone("QUEUED", "VERIFIED") is False
    assert ctrl_mod.can_transition_milestone("RUNNING", "VERIFIED") is False
    assert ctrl_mod.can_transition_milestone("VERIFYING", "VERIFIED") is True
    assert ctrl_mod.can_transition_qa("NOT_REQUESTED", "APPROVED") is False
    assert ctrl_mod.can_transition_ci("NOT_STARTED", "PENDING") is True
    assert ctrl_mod.can_transition_ci("NOT_STARTED", "UNKNOWN_STATE") is False


def test_milestone_dag_rejects_cycles_and_unknown_dependencies(tmp_path):
    ctrl_mod = _controller()
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    repo_dir = tmp_path / "repo"
    head = _init_git_repo(repo_dir)
    state = ctrl.create_feature(
        "feat-dag",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="feat/dag",
        base_sha=head,
        idempotency_key="create-dag",
    )
    cyclic = _sample_contract()
    cyclic["milestones"][0]["depends_on"] = ["M2"]
    with pytest.raises(ctrl_mod.ControllerError) as exc:
        ctrl.approve_contract(
            "feat-dag",
            contract=cyclic,
            expected_revision=state["revision"],
            approver="planner",
            idempotency_key="approve-cyclic",
        )
    assert exc.value.code == "milestone_dag_cycle"
    assert exc.value.field_path == "$.milestones"

    unknown_dep = _sample_contract()
    unknown_dep["milestones"][0]["depends_on"] = ["M99"]
    with pytest.raises(ctrl_mod.ControllerError) as exc:
        ctrl.approve_contract(
            "feat-dag",
            contract=unknown_dep,
            expected_revision=state["revision"],
            approver="planner",
            idempotency_key="approve-unknown",
        )
    assert exc.value.code == "unknown_milestone_dependency"


def test_optimistic_revisions_and_idempotency_payload_binding_across_restart(tmp_path):
    ctrl_mod = _controller()
    db_path = tmp_path / "controller.db"
    repo_dir = tmp_path / "repo"
    head = _init_git_repo(repo_dir)

    ctrl1 = ctrl_mod.Controller(db_path, supervisor=ATTESTING)
    s1 = ctrl1.create_feature(
        "feat-idem",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="feat/idem",
        base_sha=head,
        idempotency_key="idem-create",
    )
    # Duplicate idempotency key with identical payload returns stored receipt without advancing revision
    s1_dup = ctrl1.create_feature(
        "feat-idem",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="feat/idem",
        base_sha=head,
        idempotency_key="idem-create",
    )
    assert s1_dup["revision"] == s1["revision"] == 1
    assert len(ctrl1.list_events("feat-idem")) == 1

    # Conflicting payload on same idempotency key fails closed
    with pytest.raises(ctrl_mod.ControllerError) as exc:
        ctrl1.create_feature(
            "feat-idem",
            repository="janne022/other-repo",
            worktree_path=str(repo_dir),
            branch="feat/idem",
            base_sha=head,
            idempotency_key="idem-create",
        )
    assert exc.value.code == "idempotency_payload_conflict"

    # Stale expected_revision fails closed
    with pytest.raises(ctrl_mod.ControllerError) as exc:
        ctrl1.approve_contract(
            "feat-idem",
            contract=_sample_contract(),
            expected_revision=999,
            approver="planner",
            idempotency_key="approve-stale",
        )
    assert exc.value.code == "stale_revision"

    # Re-open controller from SQLite file (simulated restart) and verify state + replay parity
    ctrl2 = ctrl_mod.Controller(db_path, supervisor=ATTESTING)
    loaded = ctrl2.get_feature("feat-idem")
    assert loaded["revision"] == 1
    assert ctrl2.verify_journal_replay("feat-idem") is True


def test_verification_enforces_dependencies_and_current_receipts(tmp_path):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("feat-verify-deps", repository=TEST_REPO, worktree_path=str(repo),
                                branch="main", base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("feat-verify-deps", contract=_sample_contract(), approver="planner",
                                  expected_revision=state["revision"], idempotency_key="approve")
    artifact = [{"path": "app.txt", "sha256": hashlib.sha256((repo / "app.txt").read_bytes()).hexdigest()}]
    with pytest.raises(ctrl_mod.ControllerError) as blocked:
        ctrl.run_independent_milestone_verification(
            "feat-verify-deps", "M2", command_argv=[sys.executable, "-c", "from pathlib import Path; Path('executed').write_text('bad')"],
            case_ids=M2_CASE_IDS, layer="unit", environment="python-unit",
            artifacts=artifact, expected_revision=state["revision"], idempotency_key="blocked")
    assert blocked.value.code == "milestone_dependency_unsatisfied"
    assert not (repo / "executed").exists()
    assert _same_state(ctrl.get_feature("feat-verify-deps"), state)
    leased = ctrl.acquire_lease("feat-verify-deps", "M1", worker_id="worker", run_id="run",
                                expected_revision=state["revision"], idempotency_key="lease")
    with pytest.raises(ctrl_mod.ControllerError) as active:
        ctrl.run_independent_milestone_verification(
            "feat-verify-deps", "M1", command_argv=[sys.executable, "-c", "pass"],
            case_ids=M1_CASE_IDS, layer="unit", environment="python-unit",
            artifacts=artifact, expected_revision=leased["state"]["revision"], idempotency_key="active-verify")
    assert active.value.code == "verification_lease_active"
    released = ctrl.request_milestone_verification(
        "feat-verify-deps", "M1", lease_id=leased["lease"]["lease_id"], head_sha=head,
        summary="ready", expected_revision=leased["state"]["revision"], idempotency_key="request")
    with pytest.raises(ctrl_mod.ControllerError) as changed_source:
        ctrl.run_independent_milestone_verification(
            "feat-verify-deps", "M1", command_argv=[sys.executable, "-c", "from pathlib import Path; Path('app.txt').write_text('changed')"],
            case_ids=M1_CASE_IDS, layer="unit", environment="python-unit",
            artifacts=artifact, expected_revision=released["revision"], idempotency_key="mutating")
    assert changed_source.value.code == "verification_source_changed"
    assert _same_state(ctrl.get_feature("feat-verify-deps"), released)
    subprocess.run(["git", "restore", "app.txt"], cwd=repo, check=True)
    args = dict(command_argv=[sys.executable, "-c", "pass"], case_ids=M1_CASE_IDS,
                layer="unit", environment="python-unit", artifacts=artifact,
                expected_revision=released["revision"], idempotency_key="verify-m1")
    first = ctrl.run_independent_milestone_verification("feat-verify-deps", "M1", **args)
    assert ctrl.run_independent_milestone_verification("feat-verify-deps", "M1", **args) == first
    with pytest.raises(ctrl_mod.ControllerError) as changed_artifact:
        ctrl.run_independent_milestone_verification("feat-verify-deps", "M1", **(args | {"artifacts": None}))
    assert changed_artifact.value.code == "idempotency_payload_conflict"
    ctrl.update_feature_card("feat-verify-deps", title="Updated", description="",
                             expected_revision=first["revision"], idempotency_key="edit")
    with pytest.raises(ctrl_mod.ControllerError) as stale:
        ctrl.run_independent_milestone_verification("feat-verify-deps", "M1", **args)
    assert stale.value.code == "stale_verification_receipt"
    result = ctrl.run_independent_milestone_verification(
        "feat-verify-deps", "M2", command_argv=[sys.executable, "-c", "pass"],
        case_ids=M2_CASE_IDS, layer="unit", environment="python-unit", artifacts=artifact,
        expected_revision=ctrl.get_feature("feat-verify-deps")["revision"], idempotency_key="verify-m2")
    assert result["feature_state"] == "INTEGRATION_READY"


@pytest.mark.parametrize("transition", ["recovery", "checkpoint", "verification"])
def test_changed_head_invalidates_prior_milestone_evidence(tmp_path, transition):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("head-change", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("head-change", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    first = ctrl.acquire_lease("head-change", "M1", worker_id="w1", run_id="r1",
                               expected_revision=state["revision"], idempotency_key="lease1")
    requested = ctrl.request_milestone_verification("head-change", "M1", lease_id=first["lease"]["lease_id"],
                                                    head_sha=head, summary="ready", expected_revision=first["state"]["revision"],
                                                    idempotency_key="request1")
    artifact = [{"path": "app.txt", "sha256": hashlib.sha256((repo / "app.txt").read_bytes()).hexdigest()}]
    verified = ctrl.run_independent_milestone_verification("head-change", "M1", command_argv=[sys.executable, "-c", "pass"],
                 case_ids=M1_CASE_IDS, layer="unit", environment="python-unit", artifacts=artifact,
                 expected_revision=requested["revision"], idempotency_key="verify1")
    evidence_id = verified["milestones"]["M1"]["verified_evidence_id"]
    second = ctrl.acquire_lease("head-change", "M2", worker_id="w2", run_id="r2",
                                expected_revision=verified["revision"], idempotency_key="lease2")
    (repo / "app.txt").write_text("updated\n")
    subprocess.run(["git", "add", "app.txt"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "new source"], cwd=repo, check=True)
    new_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    common = dict(lease_id=second["lease"]["lease_id"], expected_revision=second["state"]["revision"], idempotency_key="finish2")
    if transition == "recovery":
        state = ctrl.recover_interrupted_worker("head-change", "M2", outcome="crash_after_commit", **common)["state"]
    elif transition == "checkpoint":
        state = ctrl.record_checkpoint("head-change", "M2", head_sha=new_head, changed_paths=["app.txt"], tests_run=[],
                                       open_criteria=[], owned_resources=[], next_command=[], **common)
    else:
        state = ctrl.request_milestone_verification("head-change", "M2", head_sha=new_head, summary="ready", **common)
    assert state["head_sha"] == new_head
    assert state["milestones"]["M1"]["state"] == "QUEUED"
    assert state["milestones"]["M1"]["verified_evidence_id"] is None
    with ctrl._connect() as conn:
        assert conn.execute("SELECT valid FROM evidence_records WHERE evidence_id = ?", (evidence_id,)).fetchone()[0] == 0
    scheduled = ctrl.schedule_next_milestone("head-change", expected_revision=state["revision"], idempotency_key="reschedule")
    assert scheduled["scheduled_milestone_id"] == "M1"
    with pytest.raises(ctrl_mod.ControllerError) as blocked:
        ctrl.run_independent_milestone_verification("head-change", "M2", command_argv=[sys.executable, "-c", "pass"],
               case_ids=M2_CASE_IDS, layer="unit", environment="python-unit", artifacts=artifact,
               expected_revision=scheduled["state"]["revision"], idempotency_key="verify2")
    assert blocked.value.code in {"milestone_dependency_unsatisfied", "illegal_milestone_transition"}
    if transition != "verification":
        with pytest.raises(ctrl_mod.ControllerError) as blocked_lease:
            ctrl.acquire_lease("head-change", "M2", worker_id="w3", run_id="r3",
                               expected_revision=scheduled["state"]["revision"], idempotency_key="lease3")
        assert blocked_lease.value.code == "milestone_dependency_unsatisfied"
    assert ctrl.verify_journal_replay("head-change")


@pytest.mark.parametrize("change", ["dirty", "new_head", "cancelling"])
def test_cached_verification_refuses_unrecorded_source_change(tmp_path, change):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("cached", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("cached", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    artifact = [{"path": "app.txt", "sha256": hashlib.sha256((repo / "app.txt").read_bytes()).hexdigest()}]
    args = dict(command_argv=[sys.executable, "-c", "pass"], case_ids=M1_CASE_IDS, layer="unit",
                environment="python-unit", artifacts=artifact, expected_revision=state["revision"], idempotency_key="verify")
    verified = ctrl.run_independent_milestone_verification("cached", "M1", **args)
    assert ctrl.run_independent_milestone_verification("cached", "M1", **args) == verified
    (repo / "app.txt").write_text("changed\n")
    if change == "new_head":
        subprocess.run(["git", "add", "app.txt"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "unrecorded change"], cwd=repo, check=True)
    elif change == "cancelling":
        subprocess.run(["git", "add", "app.txt"], cwd=repo, check=True)
        (repo / "app.txt").write_text("initial\n")
        assert subprocess.run(["git", "diff", "--quiet", "HEAD", "--"], cwd=repo).returncode == 0
    with pytest.raises(ctrl_mod.ControllerError) as stale:
        ctrl.run_independent_milestone_verification("cached", "M1", **args)
    assert stale.value.code == "stale_verification_receipt"
    assert _same_state(ctrl.get_feature("cached"), verified)


@pytest.mark.parametrize("change", ["tampered", "missing", "traversal", "symlink"])
def test_cached_verification_revalidates_ignored_artifacts(tmp_path, change):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / ".gitignore").write_text("receipt.txt\n")
    subprocess.run(["git", "add", ".gitignore"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "ignore receipt"], cwd=repo, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    artifact_path = repo / "receipt.txt"
    artifact_path.write_text("verified receipt\n")
    artifact_digest = hashlib.sha256(artifact_path.read_bytes()).hexdigest()
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("cached-artifact", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("cached-artifact", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    args = dict(command_argv=[sys.executable, "-c", "pass"], case_ids=M1_CASE_IDS, layer="unit",
                environment="python-unit", artifacts=[{"path": "receipt.txt", "sha256": artifact_digest}],
                expected_revision=state["revision"], idempotency_key="verify")
    verified = ctrl.run_independent_milestone_verification("cached-artifact", "M1", **args)
    assert ctrl.run_independent_milestone_verification("cached-artifact", "M1", **args) == verified
    if change == "tampered":
        artifact_path.write_text("tampered\n")
    elif change == "missing":
        artifact_path.unlink()
    elif change == "symlink":
        outside = tmp_path / "outside.txt"
        outside.write_text("verified receipt\n")
        artifact_path.unlink()
        try:
            artifact_path.symlink_to(outside)
        except OSError:
            pytest.skip("file symlinks are unavailable")
    else:
        outside = tmp_path / "outside.txt"
        outside.write_text("verified receipt\n")
        evidence_id = verified["milestones"]["M1"]["verified_evidence_id"]
        with ctrl._connect() as conn:
            conn.execute("UPDATE evidence_records SET artifacts_json = ? WHERE evidence_id = ?",
                         (json.dumps([{"path": "../outside.txt", "sha256": artifact_digest}]), evidence_id))
    with pytest.raises(ctrl_mod.ControllerError) as stale:
        ctrl.run_independent_milestone_verification("cached-artifact", "M1", **args)
    assert stale.value.code == "stale_verification_receipt"
    assert stale.value.field_path in {"$.artifacts", "$.idempotency_key"}
    assert _same_state(ctrl.get_feature("cached-artifact"), verified)


def test_generated_receipt_replay_allows_only_its_own_untracked_file(tmp_path):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("generated", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("generated", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    args = dict(command_argv=[sys.executable, "-c", "pass"], case_ids=M1_CASE_IDS, layer="unit",
                environment="python-unit", expected_revision=state["revision"], idempotency_key="verify")
    verified = ctrl.run_independent_milestone_verification("generated", "M1", **args)
    assert ctrl.run_independent_milestone_verification("generated", "M1", **args) == verified
    (repo / "untracked.py").write_text("source change\n")
    with pytest.raises(ctrl_mod.ControllerError) as stale:
        ctrl.run_independent_milestone_verification("generated", "M1", **args)
    assert stale.value.code == "stale_verification_receipt"


def test_default_receipts_support_dependent_milestones_without_allowing_arbitrary_files(tmp_path):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("default-deps", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("default-deps", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    m1 = ctrl.run_independent_milestone_verification("default-deps", "M1", command_argv=[sys.executable, "-c", "pass"],
         case_ids=M1_CASE_IDS, layer="unit", environment="python-unit", expected_revision=state["revision"], idempotency_key="m1")
    scheduled = ctrl.schedule_next_milestone("default-deps", expected_revision=m1["revision"], idempotency_key="schedule")
    assert scheduled["scheduled_milestone_id"] == "M2"
    lease = ctrl.acquire_lease("default-deps", "M2", worker_id="w", run_id="r",
                               expected_revision=scheduled["state"]["revision"], idempotency_key="lease")
    requested = ctrl.request_milestone_verification("default-deps", "M2", lease_id=lease["lease"]["lease_id"], head_sha=head,
                 summary="ready", expected_revision=lease["state"]["revision"], idempotency_key="request")
    args = dict(command_argv=[sys.executable, "-c", "pass"], case_ids=M2_CASE_IDS, layer="unit",
                environment="python-unit", expected_revision=requested["revision"], idempotency_key="m2")
    m2 = ctrl.run_independent_milestone_verification("default-deps", "M2", **args)
    assert m2["milestones"]["M2"]["state"] == "VERIFIED"
    assert ctrl.run_independent_milestone_verification("default-deps", "M2", **args) == m2
    assert ctrl.verify_journal_replay("default-deps")
    (repo / ".apipe" / "artifacts" / "controller" / "unowned.json").write_text("other")
    with pytest.raises(ctrl_mod.ControllerError) as stale:
        ctrl.run_independent_milestone_verification("default-deps", "M2", **args)
    assert stale.value.code == "stale_verification_receipt"


def test_failed_default_verification_does_not_leave_generated_receipt(tmp_path):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("failed-default", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("failed-default", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    args = dict(case_ids=M1_CASE_IDS, layer="unit", environment="python-unit",
                expected_revision=state["revision"], idempotency_key="verify")
    with pytest.raises(ctrl_mod.ControllerError) as failed:
        ctrl.run_independent_milestone_verification("failed-default", "M1", command_argv=[sys.executable, "-c", "raise SystemExit(1)"], **args)
    assert failed.value.code == "verification_command_failed"
    assert not (repo / ".apipe" / "artifacts" / "controller").exists()
    assert ctrl.run_independent_milestone_verification("failed-default", "M1", command_argv=[sys.executable, "-c", "pass"], **args)["milestones"]["M1"]["state"] == "VERIFIED"


def test_generated_receipt_never_follows_a_worktree_escape(tmp_path):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / ".gitignore").write_text(".apipe\n")
    subprocess.run(["git", "add", ".gitignore"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "ignore runtime path"], cwd=repo, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (repo / ".apipe").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("escape", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("escape", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    with pytest.raises(ctrl_mod.ControllerError) as denied:
        ctrl.run_independent_milestone_verification("escape", "M1", command_argv=[sys.executable, "-c", "pass"],
              case_ids=M1_CASE_IDS, layer="unit", environment="python-unit",
              expected_revision=state["revision"], idempotency_key="verify")
    assert denied.value.code == "artifact_verification_failed"
    assert list(outside.iterdir()) == []


def test_invalidated_controller_receipt_does_not_strand_reverification(tmp_path):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("reverify", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("reverify", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    state = ctrl.run_independent_milestone_verification("reverify", "M1", command_argv=[sys.executable, "-c", "pass"],
            case_ids=M1_CASE_IDS, layer="unit", environment="python-unit", expected_revision=state["revision"], idempotency_key="verify1")
    (repo / "app.txt").write_text("new head\n")
    subprocess.run(["git", "add", "app.txt"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "change source"], cwd=repo, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    state = ctrl.detect_source_or_contract_mutation("reverify", current_head_sha=head,
                                                    expected_revision=state["revision"], idempotency_key="source")
    assert state["milestones"]["M1"]["state"] == "QUEUED"
    state = ctrl.run_independent_milestone_verification("reverify", "M1", command_argv=[sys.executable, "-c", "pass"],
            case_ids=M1_CASE_IDS, layer="unit", environment="python-unit", expected_revision=state["revision"], idempotency_key="verify2")
    assert state["milestones"]["M1"]["state"] == "VERIFIED"


def test_tampered_prerequisite_artifact_cannot_unblock_dependent_work(tmp_path):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / ".gitignore").write_text("receipt.txt\n")
    subprocess.run(["git", "add", ".gitignore"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "ignore receipt"], cwd=repo, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    artifact = repo / "receipt.txt"
    artifact.write_text("receipt\n")
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("tampered-prereq", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("tampered-prereq", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    state = ctrl.run_independent_milestone_verification("tampered-prereq", "M1", command_argv=[sys.executable, "-c", "pass"],
            case_ids=M1_CASE_IDS, layer="unit", environment="python-unit",
            artifacts=[{"path": "receipt.txt", "sha256": hashlib.sha256(artifact.read_bytes()).hexdigest()}],
            expected_revision=state["revision"], idempotency_key="verify")
    artifact.write_text("tampered\n")
    scheduled = ctrl.schedule_next_milestone("tampered-prereq", expected_revision=state["revision"], idempotency_key="schedule")
    assert scheduled["scheduled_milestone_id"] is None
    with pytest.raises(ctrl_mod.ControllerError) as blocked:
        ctrl.acquire_lease("tampered-prereq", "M2", worker_id="w", run_id="r",
                           expected_revision=scheduled["state"]["revision"], idempotency_key="lease")
    assert blocked.value.code == "milestone_dependency_unsatisfied"


@pytest.mark.parametrize("change", ["ignored_artifact", "untracked_source"])
def test_verifier_refuses_artifact_or_source_changes_during_command(tmp_path, change):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / ".gitignore").write_text("receipt.txt\n")
    subprocess.run(["git", "add", ".gitignore"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "ignore receipt"], cwd=repo, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    artifact = repo / "receipt.txt"
    artifact.write_text("receipt\n")
    artifact_digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("mutating", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("mutating", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    target = "receipt.txt" if change == "ignored_artifact" else "untracked.py"
    with pytest.raises(ctrl_mod.ControllerError) as refused:
        ctrl.run_independent_milestone_verification("mutating", "M1",
              command_argv=[sys.executable, "-c", f"from pathlib import Path; Path({target!r}).write_text('changed')"],
              case_ids=M1_CASE_IDS, layer="unit", environment="python-unit",
              artifacts=[{"path": "receipt.txt", "sha256": artifact_digest}],
              expected_revision=state["revision"], idempotency_key="verify")
    assert refused.value.code == ("artifact_verification_failed" if change == "ignored_artifact" else "verification_source_changed")
    assert _same_state(ctrl.get_feature("mutating"), state)


def test_head_rechecked_immediately_before_recording_verification(tmp_path, monkeypatch):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("racing", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("racing", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    artifact = [{"path": "app.txt", "sha256": hashlib.sha256((repo / "app.txt").read_bytes()).hexdigest()}]
    original = ctrl_mod._git_source_is_current
    calls = []
    def change_before_record(*args):
        calls.append(1)
        if len(calls) == 4:
            (repo / "new.txt").write_text("changed\n")
            subprocess.run(["git", "add", "new.txt"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "racing head"], cwd=repo, check=True)
        return original(*args)
    monkeypatch.setattr(ctrl_mod, "_git_source_is_current", change_before_record)
    with pytest.raises(ctrl_mod.ControllerError) as stale:
        ctrl.run_independent_milestone_verification("racing", "M1", command_argv=[sys.executable, "-c", "pass"],
              case_ids=M1_CASE_IDS, layer="unit", environment="python-unit", artifacts=artifact,
              expected_revision=state["revision"], idempotency_key="verify")
    assert stale.value.code == "verification_source_changed" and len(calls) == 4
    assert _same_state(ctrl.get_feature("racing"), state)


@pytest.mark.parametrize("change", ["dirty", "new_head"])
@pytest.mark.parametrize("operation", ["schedule", "lease", "cached_schedule", "cached_lease"])
def test_dependent_operations_require_observed_clean_prerequisite_head(tmp_path, change, operation):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("dependent", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("dependent", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    artifact = [{"path": "features/spec.feature", "sha256": hashlib.sha256((repo / "features/spec.feature").read_bytes()).hexdigest()}]
    verified = ctrl.run_independent_milestone_verification("dependent", "M1", command_argv=[sys.executable, "-c", "pass"],
                 case_ids=M1_CASE_IDS, layer="unit", environment="python-unit", artifacts=artifact,
                 expected_revision=state["revision"], idempotency_key="verify")
    schedule_args = dict(expected_revision=verified["revision"], idempotency_key="schedule")
    lease_args = dict(worker_id="w", run_id="r", expected_revision=verified["revision"], idempotency_key="lease")
    if operation == "cached_schedule":
        assert ctrl.schedule_next_milestone("dependent", **schedule_args)["scheduled_milestone_id"] == "M2"
    elif operation == "cached_lease":
        ctrl.acquire_lease("dependent", "M2", **lease_args)
    (repo / "app.txt").write_text("changed\n")
    if change == "new_head":
        subprocess.run(["git", "add", "app.txt"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "unrecorded change"], cwd=repo, check=True)
    with pytest.raises(ctrl_mod.ControllerError) as stale:
        if operation in {"schedule", "cached_schedule"}:
            ctrl.schedule_next_milestone("dependent", **schedule_args)
        else:
            ctrl.acquire_lease("dependent", "M2", **lease_args)
    assert stale.value.code == "stale_dependency_worktree"


def test_unbacked_verified_state_cannot_unblock_milestone(tmp_path):
    ctrl_mod = _controller()
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("unbacked", repository=TEST_REPO, worktree_path=str(tmp_path), branch="main",
                                base_sha="a" * 40, idempotency_key="create")
    state = ctrl.approve_contract("unbacked", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    with ctrl._connect() as conn:
        conn.execute("UPDATE milestones SET state = 'VERIFIED' WHERE feature_id = 'unbacked' AND milestone_id = 'M1'")
    scheduled = ctrl.schedule_next_milestone("unbacked", expected_revision=state["revision"], idempotency_key="schedule")
    assert scheduled["scheduled_milestone_id"] is None
    with pytest.raises(ctrl_mod.ControllerError) as blocked:
        ctrl.acquire_lease("unbacked", "M2", worker_id="w", run_id="r",
                           expected_revision=scheduled["state"]["revision"], idempotency_key="lease")
    assert blocked.value.code == "milestone_dependency_unsatisfied"
    with pytest.raises(ctrl_mod.ControllerError) as blocked:
        ctrl.run_independent_milestone_verification("unbacked", "M2", command_argv=[sys.executable, "-c", "pass"],
              case_ids=M2_CASE_IDS, layer="unit", environment="python-unit",
              expected_revision=scheduled["state"]["revision"], idempotency_key="verify")
    assert blocked.value.code == "milestone_dependency_unsatisfied"


def test_verifier_rejects_unrecorded_head_change_before_execution(tmp_path):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("moved-head", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("moved-head", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    (repo / "app.txt").write_text("updated\n")
    subprocess.run(["git", "add", "app.txt"], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "new source"], cwd=repo, check=True)
    with pytest.raises(ctrl_mod.ControllerError) as stale:
        ctrl.run_independent_milestone_verification("moved-head", "M1",
              command_argv=[sys.executable, "-c", "from pathlib import Path; Path('ran').write_text('bad')"],
              case_ids=M1_CASE_IDS, layer="unit", environment="python-unit",
              expected_revision=state["revision"], idempotency_key="verify")
    assert stale.value.code == "stale_verification_head"
    assert not (repo / "ran").exists()
    assert _same_state(ctrl.get_feature("moved-head"), state)


def test_scheduler_does_not_claim_readiness_for_running_or_blocked_work(tmp_path, monkeypatch):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("feat-schedule", repository=TEST_REPO, worktree_path=str(repo),
                                branch="main", base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("feat-schedule", contract=_sample_contract(), approver="planner",
                                  expected_revision=state["revision"], idempotency_key="approve")
    scheduled = ctrl.schedule_next_milestone("feat-schedule", expected_revision=state["revision"], idempotency_key="schedule")
    assert scheduled["scheduled_milestone_id"] == "M1"
    assert ctrl.schedule_next_milestone("feat-schedule", expected_revision=state["revision"], idempotency_key="schedule") == scheduled
    leased = ctrl.acquire_lease("feat-schedule", "M1", worker_id="worker", run_id="run",
                                expected_revision=scheduled["state"]["revision"], idempotency_key="lease")
    with pytest.raises(ctrl_mod.ControllerError) as stale:
        ctrl.schedule_next_milestone("feat-schedule", expected_revision=state["revision"], idempotency_key="schedule")
    assert stale.value.code == "stale_schedule_receipt"
    waiting = ctrl.schedule_next_milestone("feat-schedule", expected_revision=leased["state"]["revision"], idempotency_key="running")
    assert waiting["scheduled_milestone_id"] is None
    assert waiting["state"]["feature_state"] == "ACTIVE"
    # Simulate a corrupt or incompatible stored dependency; a missing target must not be silently ignored.
    with ctrl._connect() as conn:
        conn.execute("UPDATE milestones SET state = 'VERIFIED', active_lease_id = NULL WHERE feature_id = ? AND milestone_id = 'M1'", ("feat-schedule",))
        conn.execute("UPDATE milestones SET depends_on_json = ? WHERE feature_id = ? AND milestone_id = 'M2'", ('["missing"]', "feat-schedule"))
    blocked = ctrl.schedule_next_milestone("feat-schedule", expected_revision=waiting["state"]["revision"], idempotency_key="blocked")
    assert blocked["scheduled_milestone_id"] is None
    assert blocked["state"]["feature_state"] == "ACTIVE"
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET feature_state = 'QA_DEFECTS' WHERE feature_id = ?", ("feat-schedule",))
    monkeypatch.setattr(ctrl_mod, "_milestone_evidence_current", lambda *args: True)  # g0:allow:secrets docs/portable-lifecycle-contract.md public helper name
    defects = ctrl.schedule_next_milestone("feat-schedule", expected_revision=blocked["state"]["revision"], idempotency_key="defects")
    assert defects["scheduled_milestone_id"] is None
    assert defects["state"]["feature_state"] == "QA_DEFECTS"


def test_lease_receipt_replay_requires_current_active_lease(tmp_path, monkeypatch):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("feat-replay", repository=TEST_REPO, worktree_path=str(repo),
                                branch="main", base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("feat-replay", contract=_sample_contract(), approver="planner",
                                  expected_revision=state["revision"], idempotency_key="approve")
    args = dict(worker_id="worker", run_id="run", expected_revision=state["revision"],
                ttl_seconds=60, idempotency_key="acquire")
    first = ctrl.acquire_lease("feat-replay", "M1", **args)
    assert ctrl.acquire_lease("feat-replay", "M1", **args) == first
    ctrl.update_feature_card("feat-replay", title="Updated", description="",
                             expected_revision=first["state"]["revision"], idempotency_key="edit")
    with pytest.raises(ctrl_mod.ControllerError) as changed:
        ctrl.acquire_lease("feat-replay", "M1", **args)
    assert changed.value.code == "stale_lease_receipt"
    prior_revision = ctrl.get_feature("feat-replay")["revision"]
    lease_id = first["lease"]["lease_id"]
    before_failed_expiry = ctrl.get_feature("feat-replay")
    with monkeypatch.context() as patcher:
        def fail_journal(*args, **kwargs):
            raise RuntimeError("simulated journal failure")
        patcher.setattr(ctrl, "_append_journal", fail_journal)
        with pytest.raises(RuntimeError, match="simulated journal failure"):
            ctrl.expire_leases(now_epoch=time.time() + 3600)
    assert _same_state(ctrl.get_feature("feat-replay"), before_failed_expiry)
    assert ctrl.expire_leases(now_epoch=time.time() + 3600) == [lease_id]
    before = ctrl.get_feature("feat-replay")
    assert before["revision"] == prior_revision + 1
    events = ctrl.list_events("feat-replay")
    assert events[-1]["event_type"] == "MILESTONE_LEASE_EXPIRED"  # g0:allow:secrets docs/portable-lifecycle-contract.md public event enum
    assert events[-1]["lease_id"] == lease_id
    assert ctrl.verify_journal_replay("feat-replay")
    assert ctrl.expire_leases(now_epoch=time.time() + 7200) == []
    assert _same_state(ctrl.get_feature("feat-replay"), before)
    assert ctrl.list_events("feat-replay") == events
    with pytest.raises(ctrl_mod.ControllerError) as stale_revision:
        ctrl.acquire_lease("feat-replay", "M1", worker_id="stale", run_id="stale-run",
                           expected_revision=prior_revision, idempotency_key="stale-acquire")
    assert stale_revision.value.code == "stale_revision"
    assert _same_state(ctrl.get_feature("feat-replay"), before)
    with pytest.raises(ctrl_mod.ControllerError) as expired:
        ctrl.acquire_lease("feat-replay", "M1", **args)
    assert expired.value.code == "stale_or_fenced_lease"
    assert _same_state(ctrl.get_feature("feat-replay"), before)
    replacement = ctrl.acquire_lease("feat-replay", "M1", worker_id="replacement", run_id="new-run",
                                     expected_revision=before["revision"], idempotency_key="new-acquire")
    with pytest.raises(ctrl_mod.ControllerError) as replaced:
        ctrl.acquire_lease("feat-replay", "M1", **args)
    assert replaced.value.code == "stale_or_fenced_lease"
    assert _same_state(ctrl.get_feature("feat-replay"), replacement["state"])


def test_exclusive_canonical_worktree_leases_path_aliases_and_multiprocess_contention(tmp_path):
    ctrl_mod = _controller()
    db_path = tmp_path / "controller.db"
    repo_dir = tmp_path / "real_repo"
    head = _init_git_repo(repo_dir)
    alias_link = tmp_path / "alias_repo"
    alias_link.symlink_to(repo_dir)

    ctrl = ctrl_mod.Controller(db_path, supervisor=ATTESTING)
    state = ctrl.create_feature(
        "feat-lease",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="feat/lease",
        base_sha=head,
        idempotency_key="create-lease",
    )
    state = ctrl.approve_contract(
        "feat-lease",
        contract=_sample_contract(),
        expected_revision=state["revision"],
        approver="planner",
        idempotency_key="approve-lease",
    )

    # Concurrent multi-process lease acquisition on the same canonical worktree: exactly one wins
    # Forking a multithreaded pytest process can break inherited SQLite WAL state.
    with ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context("spawn")) as pool:
        outcomes = list(
            pool.map(
                _attempt_acquire_in_worker,
                [
                    (str(db_path), "feat-lease", "M1", "worker-A", state["revision"]),
                    (str(db_path), "feat-lease", "M1", "worker-B", state["revision"]),
                ],
            )
        )
    winners = [o for o in outcomes if o["ok"]]
    losers = [o for o in outcomes if not o["ok"]]
    assert len(winners) == 1
    assert len(losers) == 1
    assert losers[0]["code"] in {"worktree_lease_busy", "stale_revision"}

    current = ctrl.get_feature("feat-lease")
    first_lease_id = winners[0]["lease_id"]

    # Another feature pointing at a symlink/relative alias of the same worktree cannot acquire a concurrent writer lease
    s2 = ctrl.create_feature(
        "feat-alias",
        repository=TEST_REPO,
        worktree_path=str(alias_link / "."),
        branch="feat/lease",
        base_sha=head,
        idempotency_key="create-alias",
    )
    # Since #168's quarantine the alias feature is held before it can even
    # approve a contract: another feature's active lease covers the worktree.
    with pytest.raises(ctrl_mod.ControllerError) as exc:
        ctrl.approve_contract(
            "feat-alias",
            contract=_sample_contract(),
            expected_revision=s2["revision"],
            approver="planner",
            idempotency_key="approve-alias",
        )
    assert exc.value.code == "worktree_lease_busy"

    # Expire first lease and acquire with a new worker; stale lease is fenced from checkpointing or completing
    ctrl.expire_leases(now_epoch=time.time() + 3600)
    current = ctrl.get_feature("feat-lease")
    reacquired = ctrl.acquire_lease(
        "feat-lease",
        "M1",
        worker_id="worker-D",
        run_id="run-D",
        expected_revision=current["revision"],
        idempotency_key="acq-d",
    )
    new_lease_id = reacquired["lease"]["lease_id"]
    assert new_lease_id != first_lease_id

    with pytest.raises(ctrl_mod.ControllerError) as exc:
        ctrl.record_checkpoint(
            "feat-lease",
            "M1",
            lease_id=first_lease_id,
            head_sha=head,
            changed_paths=["app.txt"],
            tests_run=[],
            open_criteria=["REQ-PUB-1"],
            owned_resources=[],
            next_command=["pytest"],
            expected_revision=reacquired["state"]["revision"],
            idempotency_key="stale-ckpt",
        )
    assert exc.value.code == "stale_or_fenced_lease"


def _approved_feature(tmp_path, contract):
    ctrl_mod = _controller()
    repo_dir = tmp_path / "repo"
    head = _init_git_repo(repo_dir)
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", root=Path(__file__).resolve().parents[2], supervisor=ATTESTING)
    state = ctrl.create_feature("participant-appearance", repository=TEST_REPO, worktree_path=str(repo_dir),
                                branch="main", base_sha=head, idempotency_key="c1")
    ctrl.approve_contract("participant-appearance", contract=contract, expected_revision=state["revision"],
                          approver="planner", idempotency_key="a1")
    return ctrl


def test_session_package_carries_only_the_milestones_part_of_the_approved_contract(tmp_path):
    ctrl = _approved_feature(tmp_path, _sample_contract())
    part = ctrl.build_session_package("participant-appearance", "M1")["contract"]
    assert part["problem"] is None
    assert [r["id"] for r in part["requirements"]] == ["REQ-PUB-1"]
    assert part["requirements"][0]["description"] == "Public signup page renders and persists"
    assert {row["requirement_id"] for row in part["coverage"]} == {"REQ-PUB-1"}  # plus its per-layer rows (#676)
    assert part["case_layers"] == {"public-page;renders": "browser-e2e", "public-page;renders;fails": "browser-e2e"}
    assert part["failure_case_ids"] == ["public-page;renders;fails"]
    assert [i["id"] for i in part["invariants"]] == ["INV-THEME-1"]
    m2 = ctrl.build_session_package("participant-appearance", "M2")["contract"]
    assert [r["id"] for r in m2["requirements"]] == ["REQ-THEME-1"]
    assert set(m2["case_layers"].values()) == {"security"}


def test_session_package_names_a_requirement_missing_from_the_contract(tmp_path):
    import json
    import sqlite3

    ctrl = _approved_feature(tmp_path, _sample_contract())
    with sqlite3.connect(tmp_path / "controller.db") as conn:  # approval refuses a gap, so damage the stored row
        stored = json.loads(conn.execute("SELECT contract_json FROM features").fetchone()[0])
        stored["requirements"] = [r for r in stored["requirements"] if r["id"] != "REQ-PUB-1"]
        conn.execute("UPDATE features SET contract_json = ?", (json.dumps(stored),))
    part = ctrl.build_session_package("participant-appearance", "M1")["contract"]
    assert "REQ-PUB-1" in part["problem"] and "M1" in part["problem"]


def test_worker_completion_requests_independent_verification_and_rejects_forged_evidence(tmp_path):
    ctrl_mod = _controller()
    db_path = tmp_path / "controller.db"
    repo_dir = tmp_path / "repo"
    head = _init_git_repo(repo_dir)
    ctrl = ctrl_mod.Controller(db_path, root=Path(__file__).resolve().parents[2], supervisor=ATTESTING)

    state = ctrl.create_feature(
        "participant-appearance",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha=head,
        idempotency_key="c1",
    )
    contract = _sample_contract()
    # Simplify M1 to unit layer in disposable repo so independent executor can run pytest
    contract["coverage"][0]["layer"] = "unit"
    contract["milestones"][0]["surfaces"] = ["domain"]
    contract["milestones"][0]["visible_behavior"] = False
    (repo_dir / "test_m1.py").write_text("def test_m1():\n    assert 1 + 1 == 2\n")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add m1 test"], cwd=repo_dir, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()

    state = ctrl.approve_contract(
        "participant-appearance",
        contract=contract,
        expected_revision=state["revision"],
        approver="planner",
        idempotency_key="a1",
    )
    acq = ctrl.acquire_lease(
        "participant-appearance",
        "M1",
        worker_id="w1",
        run_id="run-1",
        expected_revision=state["revision"],
        idempotency_key="l1",
    )
    lease_id = acq["lease"]["lease_id"]

    # Pinned session package contains only current milestone context and no unbounded history
    pkg = ctrl.build_session_package("participant-appearance", "M1")
    assert pkg["feature_id"] == "participant-appearance"
    assert pkg["milestone_id"] == "M1"
    assert pkg["completion_rule"] == "checkpoint, milestone_done, genuinely_blocked; NEVER feature_done from worker text"
    assert "chat_transcript" not in pkg
    assert "unit" in pkg["loaded_skills"]

    # Worker calls native-compatible complete -> transitions milestone to VERIFYING, NOT VERIFIED or feature done
    req = ctrl.request_milestone_verification(
        "participant-appearance",
        "M1",
        lease_id=lease_id,
        head_sha=head,
        summary="Implemented M1",
        worker_claim={"verified": True, "forged_receipt": "fake-123"},
        expected_revision=acq["state"]["revision"],
        idempotency_key="req-ver-1",
    )
    assert req["milestones"]["M1"]["state"] == "VERIFYING"
    assert req["feature_state"] == "ACTIVE"

    # Worker-supplied evidence cannot verify milestone without independent executor run
    with pytest.raises(ctrl_mod.ControllerError) as exc:
        ctrl.verify_milestone_from_worker_claim("participant-appearance", "M1", worker_evidence={"verified": True})
    assert exc.value.code == "untrusted_worker_evidence"

    # Independent executor runs actual command in repo_dir, verifies clean tree, and records MILESTONE_VERIFIED
    verified = ctrl.run_independent_milestone_verification(
        "participant-appearance",
        "M1",
        command_argv=[sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "test_m1.py", "-q"],
        case_ids=M1_CASE_IDS,
        layer="unit",
        environment="python-unit",
        expected_revision=req["revision"],
        idempotency_key="ind-ver-1",
    )
    assert verified["milestones"]["M1"]["state"] == "VERIFIED"
    # Feature is still ACTIVE because M2 is not verified
    assert verified["feature_state"] == "ACTIVE"

    # Partial public-page implementation cannot request final QA
    qa_refusal = ctrl.request_final_qa(
        "participant-appearance",
        head_sha=head,
        pr_number=None,
        expected_revision=verified["revision"],
        idempotency_key="qa-early",
    )
    assert qa_refusal["admitted"] is False
    assert "M2" in qa_refusal["missing_milestones"]
    assert qa_refusal["missing_pr"] is True
    assert qa_refusal["state"]["counters"]["substantive_qa_reviews"] == 0
    assert qa_refusal["scheduled_milestone_id"] == "M2"

    # Source mutation after verification invalidates M1 evidence
    (repo_dir / "app.txt").write_text("mutated after verify\n")
    subprocess.run(["git", "add", "app.txt"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "mutate source"], cwd=repo_dir, check=True)
    new_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()

    invalidated = ctrl.detect_source_or_contract_mutation(
        "participant-appearance",
        current_head_sha=new_head,
        expected_revision=qa_refusal["state"]["revision"],
        idempotency_key="mut-1",
    )
    assert invalidated["milestones"]["M1"]["state"] == "QUEUED"
    assert invalidated["evidence_invalidated"] is True


def test_recovery_is_atomic_and_stale_replays_do_not_touch_a_new_lease(tmp_path, monkeypatch):
    ctrl_mod = _controller()
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("recovery", repository=TEST_REPO, worktree_path=str(tmp_path),
                                branch="main", base_sha="a" * 40, idempotency_key="create")
    state = ctrl.approve_contract("recovery", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    first = ctrl.acquire_lease("recovery", "M1", worker_id="w1", run_id="r1",
                               expected_revision=state["revision"], idempotency_key="lease1")
    lease_id = first["lease"]["lease_id"]
    args = dict(lease_id=lease_id, outcome="runtime_deadline", expected_revision=first["state"]["revision"], idempotency_key="recover")
    before = ctrl.get_feature("recovery")
    events = ctrl.list_events("recovery")
    with monkeypatch.context() as patch:
        patch.setattr(ctrl, "_append_journal", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("journal failure")))
        with pytest.raises(RuntimeError, match="journal failure"):
            ctrl.recover_interrupted_worker("recovery", "M1", **args)
    assert _same_state(ctrl.get_feature("recovery"), before)
    assert ctrl.list_events("recovery") == events
    recovered = ctrl.recover_interrupted_worker("recovery", "M1", **args)
    assert recovered["resumed_session_package"]["milestone_status"] == "CHECKPOINTED"
    assert recovered["resumed_session_package"]["checkpoint"] == recovered["state"]["milestones"]["M1"]["checkpoint"]
    assert recovered["resumed_session_package"]["observation"] == "historical_unverified"
    assert recovered["resumed_session_package"]["dirty"] is None
    assert recovered["dirty_paths"] is None
    assert ctrl.recover_interrupted_worker("recovery", "M1", **args) == recovered
    assert ctrl.verify_journal_replay("recovery")
    second = ctrl.acquire_lease("recovery", "M1", worker_id="w2", run_id="r2",
                                expected_revision=recovered["state"]["revision"], idempotency_key="lease2")
    with pytest.raises(ctrl_mod.ControllerError) as replay:
        ctrl.recover_interrupted_worker("recovery", "M1", **args)
    assert replay.value.code == "stale_recovery_receipt"
    args.update(expected_revision=second["state"]["revision"], idempotency_key="old-lease-again")
    with pytest.raises(ctrl_mod.ControllerError) as stale:
        ctrl.recover_interrupted_worker("recovery", "M1", **args)
    assert stale.value.code == "stale_or_fenced_lease"
    assert _same_state(ctrl.get_feature("recovery"), second["state"])
    assert ctrl.verify_journal_replay("recovery")


@pytest.mark.parametrize("worktree_variant", ["same", "nested", pytest.param("case", marks=pytest.mark.skipif(os.name != "nt", reason="Windows case alias"))])
def test_expired_lease_recovery_refuses_any_newer_worktree_lease(tmp_path, worktree_variant):
    ctrl_mod = _controller()
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    def ready(fid, path):
        state = ctrl.create_feature(fid, repository=TEST_REPO, worktree_path=str(path), branch="main",
                                    base_sha="a" * 40, idempotency_key="create-" + fid)
        return ctrl.approve_contract(fid, contract=_sample_contract(), expected_revision=state["revision"],
                                     approver="planner", idempotency_key="approve-" + fid)
    nested = tmp_path / "nested"
    nested.mkdir()
    other_path = {"same": str(tmp_path), "nested": str(nested), "case": str(tmp_path).swapcase()}[worktree_variant]
    first_state = ready("first", tmp_path)
    second_state = ready("second", other_path)
    first = ctrl.acquire_lease("first", "M1", worker_id="w1", run_id="r1",
                               expected_revision=first_state["revision"], idempotency_key="lease1")
    assert ctrl.expire_leases(now_epoch=time.time() + 7200) == [first["lease"]["lease_id"]]
    first_after_expiry = ctrl.get_feature("first")
    second = ctrl.acquire_lease("second", "M1", worker_id="w2", run_id="r2",
                                expected_revision=second_state["revision"], idempotency_key="lease2")
    ctrl.expire_leases(now_epoch=time.time() + 7200)
    second_after_expiry = ctrl.get_feature("second")
    with pytest.raises(ctrl_mod.ControllerError) as stale:
        ctrl.recover_interrupted_worker("first", "M1", lease_id=first["lease"]["lease_id"], outcome="no_receipt",
                                        expected_revision=first_after_expiry["revision"], idempotency_key="recover-old")
    assert stale.value.code == "stale_or_fenced_lease"
    assert _same_state(ctrl.get_feature("first"), first_after_expiry)
    assert _same_state(ctrl.get_feature("second"), second_after_expiry)


def test_expired_lease_can_be_recorded_when_no_newer_lease_exists(tmp_path):
    ctrl = _controller().Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("expired", repository=TEST_REPO, worktree_path=str(tmp_path), branch="main",
                                base_sha="a" * 40, idempotency_key="create")
    state = ctrl.approve_contract("expired", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    lease = ctrl.acquire_lease("expired", "M1", worker_id="w", run_id="r",
                               expected_revision=state["revision"], idempotency_key="lease")
    ctrl.expire_leases(now_epoch=time.time() + 7200)
    expired = ctrl.get_feature("expired")
    result = ctrl.recover_interrupted_worker("expired", "M1", lease_id=lease["lease"]["lease_id"], outcome="no_receipt",
                                             expected_revision=expired["revision"], idempotency_key="recover")
    assert result["state"]["milestones"]["M1"]["state"] == "CHECKPOINTED"
    assert ctrl.verify_journal_replay("expired")


def test_recovery_rejects_legacy_cached_cleanup_claims(tmp_path):
    ctrl_mod = _controller()
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("legacy", repository=TEST_REPO, worktree_path=str(tmp_path), branch="main",
                                base_sha="a" * 40, idempotency_key="create")
    state = ctrl.approve_contract("legacy", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    lease = ctrl.acquire_lease("legacy", "M1", worker_id="w", run_id="r",
                               expected_revision=state["revision"], idempotency_key="lease")
    args = dict(lease_id=lease["lease"]["lease_id"], outcome="no_receipt",
                expected_revision=lease["state"]["revision"], idempotency_key="recover")
    result = ctrl.recover_interrupted_worker("legacy", "M1", **args)
    result.pop("worker_termination_verified")
    result.pop("candidate_quiescence_verified")
    result["candidate_preserved"] = True
    result["cleaned_resources"] = [{"resource_type": "process", "outcome": "terminated"}]
    with ctrl._connect() as conn:
        conn.execute("UPDATE journal_events SET result_snapshot_json = ? WHERE idempotency_key = 'recover'",
                     (json.dumps(result),))
    with pytest.raises(ctrl_mod.ControllerError) as stale:
        ctrl.recover_interrupted_worker("legacy", "M1", **args)
    assert stale.value.code == "stale_recovery_receipt"


@pytest.mark.parametrize("variant", ["same", "nested", pytest.param("case", marks=pytest.mark.skipif(os.name != "nt", reason="Windows case alias"))])
def test_recovery_receipt_refuses_newer_overlapping_lease_even_on_another_feature(tmp_path, variant):
    ctrl_mod = _controller()
    ctrl = ctrl_mod.Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    nested = tmp_path / "nested"
    nested.mkdir()
    other_path = {"same": str(tmp_path), "nested": str(nested), "case": str(tmp_path).swapcase()}[variant]
    def ready(fid, path):
        state = ctrl.create_feature(fid, repository=TEST_REPO, worktree_path=path, branch="main", base_sha="a" * 40,
                                    idempotency_key="create-" + fid)
        return ctrl.approve_contract(fid, contract=_sample_contract(), expected_revision=state["revision"],
                                     approver="planner", idempotency_key="approve-" + fid)
    first_state = ready("first", str(tmp_path))
    other_state = ready("other", other_path)
    first = ctrl.acquire_lease("first", "M1", worker_id="w1", run_id="r1",
                               expected_revision=first_state["revision"], idempotency_key="lease1")
    args = dict(lease_id=first["lease"]["lease_id"], outcome="runtime_deadline",
                expected_revision=first["state"]["revision"], idempotency_key="recover")
    recovered = ctrl.recover_interrupted_worker("first", "M1", **args)
    assert ctrl.recover_interrupted_worker("first", "M1", **args) == recovered
    ctrl.acquire_lease("other", "M1", worker_id="w2", run_id="r2", expected_revision=other_state["revision"], idempotency_key="lease2")
    for expire in (False, True):
        if expire:
            ctrl.expire_leases(now_epoch=time.time() + 7200)
        with pytest.raises(ctrl_mod.ControllerError) as stale:
            ctrl.recover_interrupted_worker("first", "M1", **args)
        assert stale.value.code == "stale_recovery_receipt"


def test_recovery_does_not_signal_caller_supplied_resources_or_claim_cleanup(tmp_path, monkeypatch):
    ctrl = _controller().Controller(tmp_path / "controller.db", supervisor=ATTESTING)
    state = ctrl.create_feature("unresolved", repository=TEST_REPO, worktree_path=str(tmp_path),
                                branch="main", base_sha="a" * 40, idempotency_key="create")
    state = ctrl.approve_contract("unresolved", contract=_sample_contract(), expected_revision=state["revision"],
                                  approver="planner", idempotency_key="approve")
    lease = ctrl.acquire_lease("unresolved", "M1", worker_id="worker", run_id="run",
                               expected_revision=state["revision"], idempotency_key="lease")
    lease_id = lease["lease"]["lease_id"]
    for resource_type, resource_id in (("process", "123456"), ("container", "container-1"), ("database_namespace", "scratch_test")):
        ctrl.register_owned_resource("unresolved", "M1", lease_id=lease_id, resource_type=resource_type, resource_id=resource_id)
    with ctrl._connect() as conn:
        conn.execute("UPDATE owned_resources SET status = 'CLEANED', cleaned_at = 1 WHERE resource_type = 'container'")
    monkeypatch.setattr(os, "kill", lambda *args: pytest.fail("caller-supplied PID must not be signaled"))
    result = ctrl.recover_interrupted_worker("unresolved", "M1", lease_id=lease_id, outcome="runtime_deadline",
                                             expected_revision=lease["state"]["revision"], idempotency_key="recover")
    assert result["cleaned_resources"] == []
    assert result["worker_termination_verified"] is False and result["candidate_quiescence_verified"] is False
    assert {(r["resource_type"], r["resource_id"], r["outcome"]) for r in result["unresolved_resources"]} == {
        ("process", "123456", "unverified_no_supervisor"), ("container", "container-1", "unverified_no_supervisor"),
        ("database_namespace", "scratch_test", "unverified_no_supervisor")}
    with ctrl._connect() as conn:
        rows = conn.execute("SELECT resource_type, status, cleaned_at FROM owned_resources WHERE lease_id = ?", (lease_id,)).fetchall()
    assert {tuple(row) for row in rows} == {("process", "ACTIVE", None), ("container", "CLEANED", 1), ("database_namespace", "ACTIVE", None)}
    assert next(r for r in result["unresolved_resources"] if r["resource_type"] == "container")["recorded_status"] == "CLEANED"


def test_worker_interruption_recovery_preserves_dirty_work_and_reports_unresolved_resources(tmp_path):
    ctrl_mod = _controller()
    db_path = tmp_path / "controller.db"
    repo_dir = tmp_path / "repo"
    head = _init_git_repo(repo_dir)
    ctrl = ctrl_mod.Controller(db_path, supervisor=ATTESTING)

    state = ctrl.create_feature(
        "feat-recover",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha=head,
        idempotency_key="cr-1",
    )
    state = ctrl.approve_contract(
        "feat-recover",
        contract=_sample_contract(),
        expected_revision=state["revision"],
        approver="planner",
        idempotency_key="ap-1",
    )

    for idx, outcome in enumerate(["zero_exit_without_protocol", "crash_after_commit", "runtime_deadline"], start=1):
        curr = ctrl.get_feature("feat-recover")
        acq = ctrl.acquire_lease(
            "feat-recover",
            "M1",
            worker_id=f"w-{idx}",
            run_id=f"run-{idx}",
            expected_revision=curr["revision"],
            idempotency_key=f"acq-{idx}",
        )
        lease_id = acq["lease"]["lease_id"]
        # Dirty candidate file in worktree
        dirty_file = repo_dir / f"candidate_{idx}.txt"
        dirty_file.write_text(f"candidate work {idx}\n")

        # Spawn an owned child process and an unrelated listener process
        owned_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        unrelated_proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            ctrl.register_owned_resource(
                "feat-recover",
                "M1",
                lease_id=lease_id,
                resource_type="process",
                resource_id=str(owned_proc.pid),
                metadata={"pid": owned_proc.pid, "role": "owned-test-server"},
            )
            recovered = ctrl.recover_interrupted_worker(
                "feat-recover",
                "M1",
                lease_id=lease_id,
                outcome=outcome,
                expected_revision=ctrl.get_feature("feat-recover")["revision"],
                idempotency_key=f"rec-{idx}",
            )
            assert recovered["fenced_lease_id"] == lease_id
            assert dirty_file.read_text() == f"candidate work {idx}\n"
            assert recovered["state"]["milestones"]["M1"]["state"] in {"CHECKPOINTED", "QUEUED"}
            assert recovered["state"]["milestones"]["M1"]["state"] != "VERIFIED"
            assert recovered["state"]["feature_state"] != "LANDED_VERIFIED"
            assert recovered["state"]["counters"]["substantive_qa_reviews"] == 0
            assert recovered["resumed_session_package"]["milestone_id"] == "M1"

            # A registered PID is not proof of ownership or process-tree exit.
            assert recovered["cleaned_resources"] == []
            assert recovered["unresolved_resources"] == [{"resource_type": "process", "resource_id": str(owned_proc.pid), "recorded_status": "ACTIVE", "outcome": "unverified_no_supervisor"}]
            assert owned_proc.poll() is None
            assert unrelated_proc.poll() is None
            with ctrl._connect() as conn:
                status = conn.execute("SELECT status, cleaned_at FROM owned_resources WHERE lease_id = ?", (lease_id,)).fetchone()
            assert tuple(status) == ("ACTIVE", None)
        finally:
            for p in (owned_proc, unrelated_proc):
                if p.poll() is None:
                    p.terminate()
                    p.wait(timeout=5)


def test_durable_outbox_crash_reconciliation_and_native_shadow_bridge(tmp_path):
    ctrl_mod = _controller()
    db_path = tmp_path / "controller.db"
    repo_dir = tmp_path / "repo"
    head = _init_git_repo(repo_dir)
    ctrl = ctrl_mod.Controller(db_path, supervisor=ATTESTING)

    state = ctrl.create_feature(
        "feat-outbox",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha=head,
        idempotency_key="ob-create",
    )
    outbox_entry = ctrl.enqueue_outbox(
        "feat-outbox",
        action_type="native_review_handoff",
        target_id="t_disposable_1",
        payload={"reviewer": "qa-judge", "head_sha": head},
        idempotency_key="ob-1",
    )
    assert outbox_entry["status"] == "PENDING"
    # Duplicate enqueue with same idempotency key is a no-op
    dup = ctrl.enqueue_outbox(
        "feat-outbox",
        action_type="native_review_handoff",
        target_id="t_disposable_1",
        payload={"reviewer": "qa-judge", "head_sha": head},
        idempotency_key="ob-1",
    )
    assert dup["outbox_id"] == outbox_entry["outbox_id"]

    # Simulate crash after remote side effect succeeded before local ack: reconciliation reads remote state and marks APPLIED without re-executing
    calls = []

    def executor_fn(entry):
        calls.append(entry["outbox_id"])
        return {"applied": True, "remote_id": "evt-100"}

    def readback_fn(entry):
        return {"already_applied": True, "remote_id": "evt-99"}

    reconciled = ctrl.reconcile_outbox("feat-outbox", executor_fn=executor_fn, readback_fn=readback_fn)
    assert len(reconciled) == 1
    assert reconciled[0]["status"] == "APPLIED"
    assert reconciled[0]["receipt"]["remote_id"] == "evt-99"
    assert calls == []  # executor_fn was NOT called because readback_fn saw remote state already applied


def test_native_compatibility_bridge_and_safe_db_guard(tmp_path):
    ctrl_mod = _controller()
    db_path = tmp_path / "controller.db"
    repo_dir = tmp_path / "repo"
    head = _init_git_repo(repo_dir)
    ctrl = ctrl_mod.Controller(db_path, supervisor=ATTESTING)

    state = ctrl.create_feature(
        "feat-native",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha=head,
        idempotency_key="nat-create",
    )
    state = ctrl.approve_contract(
        "feat-native",
        contract=_sample_contract(),
        expected_revision=state["revision"],
        approver="planner",
        idempotency_key="nat-approve",
    )
    acq = ctrl.acquire_lease(
        "feat-native",
        "M1",
        worker_id="w1",
        run_id="run-1",
        expected_revision=state["revision"],
        idempotency_key="nat-lease-1",
    )

    # kanban_block without external prerequisite becomes a checkpoint, not BLOCKED_EXTERNAL
    res_ckpt = ctrl.handle_native_compatibility_request(
        "feat-native",
        "M1",
        native_action="kanban_block",
        lease_id=acq["lease"]["lease_id"],
        head_sha=head,
        reason="Still working on tests",
        external_prerequisite=None,
        expected_revision=acq["state"]["revision"],
        idempotency_key="nat-block-ckpt",
    )
    assert res_ckpt["translated_action"] == "MILESTONE_CHECKPOINTED"  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    assert res_ckpt["state"]["milestones"]["M1"]["state"] == "CHECKPOINTED"
    assert res_ckpt["state"]["feature_state"] == "ACTIVE"

    # Re-acquire and block with a genuine external prerequisite -> BLOCKED_EXTERNAL
    acq2 = ctrl.acquire_lease(
        "feat-native",
        "M1",
        worker_id="w2",
        run_id="run-2",
        expected_revision=res_ckpt["state"]["revision"],
        idempotency_key="nat-lease-2",
    )
    # Refuse production-like database target on resource registration
    with pytest.raises(ctrl_mod.ControllerError) as exc:
        ctrl.register_owned_resource(
            "feat-native",
            "M1",
            lease_id=acq2["lease"]["lease_id"],
            resource_type="database_namespace",
            resource_id="postgresql://postgres@127.0.0.1:5432/chashack_prod",
        )
    assert exc.value.code == "unsafe_database_target"
    assert exc.value.category == "SECURITY_INCIDENT"

    res_ext = ctrl.handle_native_compatibility_request(
        "feat-native",
        "M1",
        native_action="kanban_block",
        lease_id=acq2["lease"]["lease_id"],
        head_sha=head,
        reason="Waiting on owner OAuth credentials",
        external_prerequisite="github_app_installation_secret",
        expected_revision=acq2["state"]["revision"],
        idempotency_key="nat-block-ext",
    )
    assert res_ext["translated_action"] == "BLOCKED_EXTERNAL"
    assert res_ext["state"]["milestones"]["M1"]["state"] == "BLOCKED_EXTERNAL"
    assert res_ext["state"]["feature_state"] == "BLOCKED_EXTERNAL"

    # Field-level metadata validation for targeted_verification
    with pytest.raises(ctrl_mod.ControllerError) as exc_meta:
        ctrl_mod.validate_native_review_metadata(
            {"pr": 40, "head_sha": head, "contract": TEST_REPO, "verification": {"cited_defects": []}},
            phase="targeted_verification",
        )
    assert exc_meta.value.field_path == "$.metadata.verification.cited_defects"


def test_apipe_controller_cli_end_to_end(tmp_path, capsys, monkeypatch):
    from agentic_pipeline.cli import main as apipe_main
    import yaml

    db_path = tmp_path / "cli_controller.db"
    repo_dir = tmp_path / "cli_repo"
    head = _init_git_repo(repo_dir)
    (repo_dir / "test_cli.py").write_text("def test_cli_ok():\n    assert True\n")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add cli test"], cwd=repo_dir, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()

    contract = _sample_contract()
    contract["coverage"][0]["layer"] = "unit"
    contract["milestones"][0]["surfaces"] = ["domain"]
    contract["milestones"][0]["visible_behavior"] = False
    contract_file = tmp_path / "contract.yaml"
    contract_file.write_text(yaml.safe_dump(contract))

    root_dir = str(Path(__file__).resolve().parents[2])
    assert (
        apipe_main(
            [
                "controller",
                "--db",
                str(db_path),
                "--repo",
                root_dir,
                "create-feature",
                "--feature",
                "cli-feat",
                "--repository",
                TEST_REPO,
                "--worktree",
                str(repo_dir),
                "--branch",
                "main",
                "--base-sha",
                head,
                "--idempotency-key",
                "cli-1",
            ]
        )
        == 0
    )
    assert (
        apipe_main(
            [
                "controller",
                "--db",
                str(db_path),
                "--repo",
                root_dir,
                "approve-contract",
                "--feature",
                "cli-feat",
                "--contract-file",
                str(contract_file),
                "--expected-revision",
                "1",
                "--idempotency-key",
                "cli-2",
            ]
        )
        == 0
    )
    assert (
        apipe_main(
            [
                "controller",
                "--db",
                str(db_path),
                "--repo",
                root_dir,
                "acquire-lease",
                "--feature",
                "cli-feat",
                "--milestone",
                "M1",
                "--worker",
                "w-cli",
                "--run-id",
                "r-cli",
                "--expected-revision",
                "2",
                "--idempotency-key",
                "cli-3",
            ]
        )
        == 0
    )
    ctrl = _controller().Controller(db_path, root=Path(root_dir), supervisor=ATTESTING)
    lease_id = ctrl.get_feature("cli-feat")["milestones"]["M1"]["active_lease_id"]
    assert apipe_main([
        "controller", "--db", str(db_path), "--repo", root_dir, "request-verification",
        "--feature", "cli-feat", "--milestone", "M1", "--lease-id", lease_id,
        "--head-sha", head, "--summary", "worker completed", "--expected-revision", "3",
        "--idempotency-key", "cli-request",
    ]) == 0
    # Only Linux gets a ProcessSupervisor (#276); pin a platform without one.
    monkeypatch.setattr(sys, "platform", "win32")
    assert (
        apipe_main(
            [
                "controller",
                "--db",
                str(db_path),
                "--repo",
                root_dir,
                "verify-milestone",
                "--feature",
                "cli-feat",
                "--milestone",
                "M1",
                "--layer",
                "unit",
                "--environment",
                "python-unit",
                "--case-id",
                "public-page;renders",
                "--expected-revision",
                "4",
                "--idempotency-key",
                "cli-4",
                "--",
                sys.executable,
                "-B",
                "-m",
                "pytest",
                "-p",
                "no:cacheprovider",
                "test_cli.py",
                "-q",
            ]
        )
        == 1
    )
    # Off Linux the CLI constructs its controller without a supervisor, so verification
    # is refused before the command runs (#168) and the milestone stays open.
    assert "verification_supervision_unsupported" in capsys.readouterr().err
    ctrl = _controller().Controller(db_path, root=Path(root_dir), supervisor=ATTESTING)
    st = ctrl.get_feature("cli-feat")
    assert st["milestones"]["M1"]["state"] != "VERIFIED"
    assert ctrl.verify_journal_replay("cli-feat") is True

