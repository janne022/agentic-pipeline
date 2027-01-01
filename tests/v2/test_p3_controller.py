"""Tests for P3 substantive QA accounting, CI waiting, and release governor."""
from __future__ import annotations

import json
import hashlib
from pathlib import Path
import subprocess
import sys
import pytest

from agentic_pipeline.ci_admission import CIAdmissionAuthority
from agentic_pipeline.controller import Controller, ControllerError
from test_controller import M1_CASE_IDS  # happy path plus failure path of _sample_contract M1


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

TEST_REPO = "janne022/agentic-pipeline"  # g0:allow:secrets docs/pipeline-v2/program.md public repository identifier


def _seed_traceability_evidence(ctrl: Controller, feature_id: str) -> None:
    """Receipts linking every contract case to the feature's current head and contract.

    Final QA and release now require a verified requirement-to-evidence chain (#150), and
    these tests set milestone state by hand, so they must also supply the receipts."""
    with ctrl._connect() as conn:
        f = conn.execute("SELECT * FROM features WHERE feature_id = ?", (feature_id,)).fetchone()
        contract = json.loads(f["contract_json"])
        work = Path(f["canonical_worktree"])
        for m in contract["milestones"]:
            rel = f"receipt-{m['id']}.json"
            body = f"receipt {m['id']}".encode()
            (work / rel).write_bytes(body)
            conn.execute(
                "INSERT INTO evidence_records VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, 'run', 'unit', 'env', '[]', ?, 0, ?, 1, 't')",
                (f"trace-{m['id']}", feature_id, m["id"], f["repository"], f["head_sha"], f["contract_sha256"],
                 "h" * 64, "f" * 64, "r" * 64, "s" * 64, json.dumps(m["case_ids"]),
                 json.dumps([{"path": rel, "sha256": hashlib.sha256(body).hexdigest()}])))


def _sample_contract(contract_sha: str | None = None) -> dict:
    return {
        "id": "participant-appearance",
        "version": 1,
        "schema_version": 2, "contract_sha256": contract_sha or ("0" * 64),
        "requirements": [
            {
                "id": "REQ-PUB-1",
                "description": "Public signup page renders and persists",
                "assurance": [{"kind": "scenario", "reference": "public-page;renders"}],
            },
        ],
        "coverage": [
            {"requirement_id": "REQ-PUB-1", "case_ids": ["public-page;renders", "public-page;renders;fails"], "layer": "unit"},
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
        ],
    }


def _init_git_repo(path: Path) -> str:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "janne022"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "jannis020609@gmail.com"], cwd=path, check=True)
    (path / "app.txt").write_text("initial\n")
    subprocess.run(["git", "add", "."], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=path, text=True).strip()


PROJECT_ROOT = Path(__file__).resolve().parents[2]
AUTH = CIAdmissionAuthority()


def _seed_eligible_qa(ctrl: Controller, feature_id: str, head_sha: str) -> dict:
    """Set up verified milestones for accounting tests, then admit through CI."""
    with ctrl._connect() as conn:
        conn.execute("UPDATE milestones SET state = 'VERIFIED', verified_head_sha = ? WHERE feature_id = ?",
                     (head_sha, feature_id))
        conn.execute("UPDATE features SET pr_number = 40, feature_state = 'INTEGRATION_READY' WHERE feature_id = ?",
                     (feature_id,))
    ctrl.process_ci_notification(feature_id, head_sha=head_sha, ci_state="SUCCESS", idempotency_key="seed-ci",
                                 **AUTH.simulated_admission(head_sha))
    state = ctrl.get_feature(feature_id)
    assert state["feature_state"] == "QA_READY" and state["qa_state"] == "ELIGIBLE"
    return state


def test_ci_notification_is_nonconsuming_and_succeeding_ci_schedules_qa(tmp_path: Path):
    repo_dir = tmp_path / "repo"
    head_sha = _init_git_repo(repo_dir)
    ctrl_db = tmp_path / "ctrl.db"
    ctrl = Controller(ctrl_db, root=PROJECT_ROOT, supervisor=ATTESTING, ci_admission_authority=AUTH)

    c_state = ctrl.create_feature(
        "feat-ci-wait",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha=head_sha,
        idempotency_key="create-feat",
    )
    contract = _sample_contract()
    c_state = ctrl.approve_contract(
        "feat-ci-wait",
        contract=contract,
        expected_revision=c_state["revision"],
        approver="planner",
        idempotency_key="app-contract",
    )

    # Verify milestone M1 so only CI is pending
    leased = ctrl.acquire_lease(
        "feat-ci-wait",
        "M1",
        worker_id="w1",
        run_id="r1",
        expected_revision=c_state["revision"],
        idempotency_key="lease-m1",
    )
    (repo_dir / "test_m1.py").write_text("def test_ok(): pass\n")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add test"], cwd=repo_dir, check=True)
    head_sha2 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()
    ctrl.request_milestone_verification(
        "feat-ci-wait",
        "M1",
        lease_id=leased["lease"]["lease_id"],
        head_sha=head_sha2,
        summary="m1 verified",
        expected_revision=leased["state"]["revision"],
        idempotency_key="req-m1",
    )
    ctrl.run_independent_milestone_verification(
        "feat-ci-wait",
        "M1",
        command_argv=[sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "test_m1.py", "-q"],
        case_ids=M1_CASE_IDS,
        layer="unit",
        environment="python-unit",
        expected_revision=ctrl.get_feature("feat-ci-wait")["revision"],
        idempotency_key="ind-m1",
    )

    # Pre-QA admission check with PR present, but CI is pending
    feat = ctrl.get_feature("feat-ci-wait")
    qa_res = ctrl.request_final_qa(
        "feat-ci-wait",
        head_sha=head_sha2,
        pr_number=40,
        ci_state="PENDING",
        expected_revision=feat["revision"],
        idempotency_key="req-final-qa-1",
    )
    assert qa_res["admitted"] is False
    assert "CI_NOT_SUCCESS" in qa_res["reasons"]
    assert qa_res["substantive_qa_spent"] == 0

    # Repeated CI notification processing
    ci_res = ctrl.process_ci_notification(
        "feat-ci-wait",
        head_sha=head_sha2,
        ci_state="PENDING",
        idempotency_key="ci-pending-1",
    )
    feat_after_ci = ctrl.get_feature("feat-ci-wait")
    assert feat_after_ci["feature_state"] == "CI_WAIT"
    assert feat_after_ci["ci_state"] == "PENDING"
    assert feat_after_ci["counters"]["substantive_qa_reviews"] == 0
    assert feat_after_ci["counters"]["source_repair_rounds"] == 0

    # Repeated tick / notification with same pending status
    ctrl.process_ci_notification(
        "feat-ci-wait",
        head_sha=head_sha2,
        ci_state="PENDING",
        idempotency_key="ci-pending-2",
    )
    assert ctrl.get_feature("feat-ci-wait")["counters"]["substantive_qa_reviews"] == 0

    # CI succeeds on the same head
    succ_res = ctrl.process_ci_notification(
        "feat-ci-wait",
        head_sha=head_sha2,
        ci_state="SUCCESS",
        idempotency_key="ci-success-1",
        **AUTH.simulated_admission(head_sha2),
    )
    feat_ready = ctrl.get_feature("feat-ci-wait")
    assert feat_ready["ci_state"] == "SUCCESS"
    assert feat_ready["feature_state"] in ("QA_READY", "INTEGRATION_READY")
    assert feat_ready["counters"]["substantive_qa_reviews"] == 0


def test_substantive_defect_accounting_bounded_repair_and_targeted_approval(tmp_path: Path):
    repo_dir = tmp_path / "repo"
    head_sha = _init_git_repo(repo_dir)
    ctrl_db = tmp_path / "ctrl.db"
    ctrl = Controller(ctrl_db, root=PROJECT_ROOT, supervisor=ATTESTING, ci_admission_authority=AUTH)

    c_state = ctrl.create_feature(
        "feat-defect-repair",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha=head_sha,
        idempotency_key="create-feat",
    )
    contract = _sample_contract()
    c_state = ctrl.approve_contract(
        "feat-defect-repair",
        contract=contract,
        expected_revision=c_state["revision"],
        approver="planner",
        idempotency_key="app-contract",
    )

    leased = ctrl.acquire_lease(
        "feat-defect-repair",
        "M1",
        worker_id="w1",
        run_id="r1",
        expected_revision=c_state["revision"],
        idempotency_key="lease-m1",
    )
    (repo_dir / "test_m1.py").write_text("def test_ok(): pass\n")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "add test"], cwd=repo_dir, check=True)
    head_sha1 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()
    ctrl.request_milestone_verification(
        "feat-defect-repair",
        "M1",
        lease_id=leased["lease"]["lease_id"],
        head_sha=head_sha1,
        summary="m1 verified",
        expected_revision=leased["state"]["revision"],
        idempotency_key="req-m1",
    )
    ctrl.run_independent_milestone_verification(
        "feat-defect-repair",
        "M1",
        command_argv=[sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "test_m1.py", "-q"],
        case_ids=M1_CASE_IDS,
        layer="unit",
        environment="python-unit",
        expected_revision=ctrl.get_feature("feat-defect-repair")["revision"],
        idempotency_key="ind-m1",
    )

    # Encountered CI wait and rejected metadata earlier
    f = ctrl.get_feature("feat-defect-repair")
    # Rejected metadata attempt via native compatibility request
    with pytest.raises(ControllerError) as exc_meta:
        ctrl.handle_native_compatibility_request(
            "feat-defect-repair",
            "M1",
            native_action="kanban_request_review",
            lease_id="",
            head_sha=head_sha1,
            metadata={"pr": -1, "head_sha": "bad", "contract": ""},
            expected_revision=f["revision"],
            idempotency_key="bad-meta",
        )
    assert exc_meta.value.code in ("invalid_field", "missing_field")

    # Register the PR while CI is pending, then admit the exact head.
    pending = ctrl.request_final_qa(
        "feat-defect-repair", head_sha=head_sha1, pr_number=40, ci_state="PENDING",
        expected_revision=ctrl.get_feature("feat-defect-repair")["revision"], idempotency_key="qa-pending")
    assert not pending["admitted"]
    ctrl.process_ci_notification(
        "feat-defect-repair",
        head_sha=head_sha1,
        ci_state="SUCCESS",
        idempotency_key="ci-success-1",
        **AUTH.simulated_admission(head_sha1),
    )
    f_before_qa = ctrl.get_feature("feat-defect-repair")
    assert f_before_qa["counters"]["substantive_qa_reviews"] == 0
    assert f_before_qa["counters"]["source_repair_rounds"] == 0

    # Authenticated independent reviewer finds stale unauthorized DM controls
    rev_res = ctrl.record_review_verdict(
        "feat-defect-repair",
        head_sha=head_sha1,
        verdict="DEFECTS_FOUND",
        reviewer="qa-judge",
        reviewer_role="independent_reviewer",
        author="janne022",
        defects=[{"defect_id": "DEF-DM-1", "description": "stale unauthorized DM controls", "category": "SOURCE_DEFECT"}],
        review_url="https://github.com/janne022/agentic-pipeline/pull/40#issuecomment-1",
        expected_revision=f_before_qa["revision"],
        idempotency_key="rev-1",
    )
    f_after_rev = ctrl.get_feature("feat-defect-repair")
    assert f_after_rev["feature_state"] == "QA_DEFECTS"
    assert f_after_rev["qa_state"] == "DEFECTS_FOUND"
    assert f_after_rev["counters"]["substantive_qa_reviews"] == 1
    assert f_after_rev["counters"]["source_repair_rounds"] == 1

    # A second comprehensive verdict cannot bypass the cited-repair path.
    with pytest.raises(ControllerError) as duplicate:
        ctrl.record_review_verdict(
            "feat-defect-repair", head_sha=head_sha1, verdict="APPROVED",
            reviewer="qa-judge", reviewer_role="independent_reviewer",
            expected_revision=f_after_rev["revision"], idempotency_key="bypass-repair",
        )
    assert duplicate.value.code == "qa_budget_exhausted"
    assert ctrl.get_feature("feat-defect-repair")["counters"]["substantive_qa_reviews"] == 1

    # Worker fixes cited defect on new head
    (repo_dir / "app.txt").write_text("fixed dm controls\n")
    # Commit only the repair: verification receipts under .apipe/ are untracked and are not part of it.
    subprocess.run(["git", "add", "app.txt"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "fix dm controls"], cwd=repo_dir, check=True)
    head_sha2 = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True).strip()

    repair_res = ctrl.record_repair(
        "feat-defect-repair",
        old_head_sha=head_sha1,
        new_head_sha=head_sha2,
        repair_diff="--- a/app.txt\n+++ b/app.txt\n@@ -1 +1 @@\n-initial\n+fixed dm controls\n",
        affected_paths=["app.txt"],
        cited_defects=["stale unauthorized DM controls"],
        expected_revision=f_after_rev["revision"],
        idempotency_key="repair-1",
    )
    f_after_repair = ctrl.get_feature("feat-defect-repair")
    assert f_after_repair["head_sha"] == head_sha2
    assert f_after_repair["qa_state"] == "TARGETED_REVIEW"
    assert f_after_repair["ci_state"] == "STALE"
    assert f_after_repair["milestones"]["M1"]["state"] == "QUEUED"
    assert f_after_repair["milestones"]["M1"]["verified_head_sha"] is None

    # A repaired head needs its own CI result before targeted review.
    with pytest.raises(ControllerError) as pending_review:
        ctrl.record_targeted_verification(
            "feat-defect-repair", head_sha=head_sha2, reviewer="qa-judge",
            original_reviewer="qa-judge", passed=True, idempotency_key="targeted-before-ci")
    assert pending_review.value.code == "review_ci_not_ready"
    ctrl.process_ci_notification("feat-defect-repair", head_sha=head_sha2,
                                 ci_state="SUCCESS", idempotency_key="ci-before-reverification",
                                 **AUTH.simulated_admission(head_sha2))
    with pytest.raises(ControllerError) as unverified:
        ctrl.record_targeted_verification(
            "feat-defect-repair", head_sha=head_sha2, reviewer="qa-judge",
            original_reviewer="qa-judge", passed=True, idempotency_key="targeted-before-reverification")
    assert unverified.value.code == "review_not_eligible"
    with pytest.raises(ControllerError) as mutated:
        ctrl.run_independent_milestone_verification(
            "feat-defect-repair", "M1", command_argv=[sys.executable, "-c", "from pathlib import Path; Path('app.txt').write_text('changed')"],
            case_ids=M1_CASE_IDS, layer="unit", environment="python-unit",
            artifacts=[{"path": "test_m1.py", "sha256": hashlib.sha256((repo_dir / "test_m1.py").read_bytes()).hexdigest()}],
            expected_revision=ctrl.get_feature("feat-defect-repair")["revision"], idempotency_key="mutating-verifier")
    assert mutated.value.code == "verification_source_changed"
    subprocess.run(["git", "restore", "app.txt"], cwd=repo_dir, check=True)
    ctrl.run_independent_milestone_verification(
        "feat-defect-repair", "M1", command_argv=[sys.executable, "-B", "-m", "pytest", "-p", "no:cacheprovider", "test_m1.py", "-q"],
        case_ids=M1_CASE_IDS, layer="unit", environment="python-unit",
        artifacts=[{"path": "test_m1.py", "sha256": hashlib.sha256((repo_dir / "test_m1.py").read_bytes()).hexdigest()}],
        expected_revision=ctrl.get_feature("feat-defect-repair")["revision"], idempotency_key="verify-repaired-m1")
    ctrl.process_ci_notification("feat-defect-repair", head_sha=head_sha2,
                                 ci_state="SUCCESS", idempotency_key="ci-success-repair",
                                 **AUTH.simulated_admission(head_sha2))
    f_after_repair = ctrl.get_feature("feat-defect-repair")
    assert f_after_repair["qa_state"] == "TARGETED_REVIEW"

    # A forged milestone head cannot make old evidence valid for the repaired commit.
    with ctrl._connect() as conn:
        current_evidence = conn.execute("SELECT verified_evidence_id FROM milestones WHERE feature_id = ? AND milestone_id = 'M1'",
                                        ("feat-defect-repair",)).fetchone()[0]
        old_evidence = conn.execute("SELECT evidence_id FROM evidence_records WHERE feature_id = ? AND head_sha = ?",
                                    ("feat-defect-repair", head_sha1)).fetchone()[0]
        conn.execute("UPDATE milestones SET verified_evidence_id = ? WHERE feature_id = ? AND milestone_id = 'M1'",
                     (old_evidence, "feat-defect-repair"))
    with pytest.raises(ControllerError) as stale_evidence:
        ctrl.record_targeted_verification("feat-defect-repair", head_sha=head_sha2, reviewer="qa-judge",
                                          original_reviewer="qa-judge", passed=True, idempotency_key="old-evidence")
    assert stale_evidence.value.code == "repair_evidence_not_current"
    with ctrl._connect() as conn:
        conn.execute("UPDATE milestones SET verified_evidence_id = ? WHERE feature_id = ? AND milestone_id = 'M1'",
                     (current_evidence, "feat-defect-repair"))

    # Supplying the same fabricated name twice must not replace the recorded reviewer.
    with pytest.raises(ControllerError) as forged:
        ctrl.record_targeted_verification(
            "feat-defect-repair", head_sha=head_sha2, reviewer="impostor",
            original_reviewer="impostor", passed=True, idempotency_key="forged-reviewer")
    assert forged.value.code == "original_reviewer_mismatch"
    assert ctrl.get_feature("feat-defect-repair") == f_after_repair

    # Original independent reviewer verifies repair on that head
    tar_res = ctrl.record_targeted_verification(
        "feat-defect-repair",
        head_sha=head_sha2,
        reviewer="qa-judge",
        original_reviewer="qa-judge",
        passed=True,
        metadata={
            "pr": 40,
            "head_sha": head_sha2,
            "contract": TEST_REPO,
            "verification": {
                "cited_defects": ["stale unauthorized DM controls"],
                "repair_diff": "fixed",
                "affected_paths": ["app.txt"],
                "ci": ["SUCCESS"],
            },
        },
        expected_revision=f_after_repair["revision"],
        idempotency_key="targeted-ver-1",
    )
    f_approved = ctrl.get_feature("feat-defect-repair")
    assert f_approved["qa_state"] == "APPROVED"
    assert f_approved["feature_state"] == "QA_APPROVED"
    assert f_approved["counters"]["targeted_qa_verifications"] == 1
    # Review history was NOT erased
    assert f_approved["counters"]["substantive_qa_reviews"] == 1
    assert f_approved["counters"]["source_repair_rounds"] == 1
    events = [e["event_type"] for e in ctrl.list_events("feat-defect-repair")]
    assert "SUBSTANTIVE_DEFECT_RECORDED" in events  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    assert "TARGETED_VERIFICATION_RECORDED" in events  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    replay = dict(head_sha=head_sha2, reviewer="qa-judge", original_reviewer="qa-judge", passed=True,
                  idempotency_key="targeted-ver-1")
    assert ctrl.record_targeted_verification("feat-defect-repair", **replay) == tar_res
    ctrl.process_ci_notification("feat-defect-repair", head_sha=head_sha2, ci_state="FAILED",
                                 idempotency_key="ci-regression-after-review")
    before_replay = ctrl.get_feature("feat-defect-repair")
    with pytest.raises(ControllerError) as stale:
        ctrl.record_targeted_verification("feat-defect-repair", **replay)
    assert stale.value.code == "stale_review_receipt"
    assert ctrl.get_feature("feat-defect-repair") == before_replay


def test_inconclusive_review_reenters_only_through_request_final_qa(tmp_path: Path):
    """Pins current behaviour: INCONCLUSIVE keeps QA_READY, spends no budget, and needs re-admission."""
    repo_dir = tmp_path / "repo"
    head_sha = _init_git_repo(repo_dir)
    ctrl = Controller(tmp_path / "ctrl.db", root=PROJECT_ROOT, supervisor=ATTESTING, ci_admission_authority=AUTH)
    fid = "feat-inconclusive"
    state = ctrl.create_feature(fid, repository=TEST_REPO, worktree_path=str(repo_dir),
                                branch="main", base_sha=head_sha, idempotency_key="create")
    ctrl.approve_contract(fid, contract=_sample_contract(), approver="planner",
                          expected_revision=state["revision"], idempotency_key="approve")
    _seed_eligible_qa(ctrl, fid, head_sha)
    _seed_traceability_evidence(ctrl, fid)

    first = ctrl.record_review_verdict(fid, head_sha=head_sha, verdict="INCONCLUSIVE", reviewer="qa-judge",
                                       idempotency_key="review-1")
    assert first["substantive_qa_spent"] == 0
    after = ctrl.get_feature(fid)
    assert after["feature_state"] == "QA_READY" and after["qa_state"] == "INCONCLUSIVE"

    with pytest.raises(ControllerError) as refused:
        ctrl.record_review_verdict(fid, head_sha=head_sha, verdict="INCONCLUSIVE", reviewer="qa-judge",
                                   idempotency_key="review-2")
    assert refused.value.code == "review_not_eligible"

    admitted = ctrl.request_final_qa(fid, head_sha=head_sha, pr_number=40, expected_revision=after["revision"],
                                     idempotency_key="readmit")
    assert admitted["admitted"] is True
    readmitted = ctrl.get_feature(fid)
    assert readmitted["feature_state"] == "QA_READY" and readmitted["qa_state"] == "ELIGIBLE"

    second = ctrl.record_review_verdict(fid, head_sha=head_sha, verdict="APPROVED", reviewer="qa-judge",
                                        idempotency_key="review-3")
    assert second["verdict"] == "APPROVED"
    assert ctrl.get_feature(fid)["qa_state"] == "APPROVED"


def test_review_approval_cannot_spend_substantive_budget_twice(tmp_path: Path):
    repo_dir = tmp_path / "repo"
    head_sha = _init_git_repo(repo_dir)
    ctrl = Controller(tmp_path / "ctrl.db", root=PROJECT_ROOT, supervisor=ATTESTING, ci_admission_authority=AUTH)
    state = ctrl.create_feature("feat-review-budget", repository=TEST_REPO, worktree_path=str(repo_dir),
                                branch="main", base_sha=head_sha, idempotency_key="create")
    ctrl.approve_contract("feat-review-budget", contract=_sample_contract(), approver="planner",
                          expected_revision=state["revision"], idempotency_key="approve")
    _seed_eligible_qa(ctrl, "feat-review-budget", head_sha)
    args = dict(head_sha=head_sha, verdict="APPROVED", reviewer="qa-judge")
    first = ctrl.record_review_verdict("feat-review-budget", **args, idempotency_key="review")
    assert ctrl.record_review_verdict("feat-review-budget", **args, idempotency_key="review") == first
    with pytest.raises(ControllerError) as duplicate:
        ctrl.record_review_verdict("feat-review-budget", **args, idempotency_key="different-review")
    assert duplicate.value.code == "qa_budget_exhausted"
    assert ctrl.get_feature("feat-review-budget")["counters"]["substantive_qa_reviews"] == 1


def test_duplicate_and_unauthorized_review_receipts_rejected(tmp_path: Path):
    repo_dir = tmp_path / "repo"
    head_sha = _init_git_repo(repo_dir)
    ctrl_db = tmp_path / "ctrl.db"
    ctrl = Controller(ctrl_db, root=PROJECT_ROOT, supervisor=ATTESTING, ci_admission_authority=AUTH)

    c_state = ctrl.create_feature(
        "feat-receipts",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha=head_sha,
        idempotency_key="create-feat",
    )
    c_state = ctrl.approve_contract(
        "feat-receipts",
        contract=_sample_contract(),
        expected_revision=c_state["revision"],
        approver="planner",
        idempotency_key="app-contract",
    )
    leased = ctrl.acquire_lease(
        "feat-receipts",
        "M1",
        worker_id="worker-bob",
        run_id="r1",
        expected_revision=c_state["revision"],
        idempotency_key="lease-m1",
    )

    # 1. Self-review rejected: author review
    with pytest.raises(ControllerError) as exc_auth:
        ctrl.record_review_verdict(
            "feat-receipts",
            head_sha=head_sha,
            verdict="APPROVED",
            reviewer="janne022",
            reviewer_role="independent_reviewer",
            author="janne022",
            expected_revision=leased["state"]["revision"],
            idempotency_key="rev-self-1",
        )
    assert exc_auth.value.code == "self_review_rejected"

    # 2. Self-review rejected: worker review
    with pytest.raises(ControllerError) as exc_worker:
        ctrl.record_review_verdict(
            "feat-receipts",
            head_sha=head_sha,
            verdict="APPROVED",
            reviewer="worker-bob",
            reviewer_role="independent_reviewer",
            author="someone-else",
            expected_revision=leased["state"]["revision"],
            idempotency_key="rev-self-2",
        )
    assert exc_worker.value.code == "self_review_rejected"

    # 3. Stale review rejected: reviewed head does not match feature head
    with pytest.raises(ControllerError) as exc_stale:
        ctrl.record_review_verdict(
            "feat-receipts",
            head_sha="0" * 40,
            verdict="APPROVED",
            reviewer="qa-judge",
            reviewer_role="independent_reviewer",
            author="someone-else",
            expected_revision=leased["state"]["revision"],
            idempotency_key="rev-stale-1",
        )
    assert exc_stale.value.code == "stale_review_head"

    # 4. Genuine review: debits exactly once even with duplicate calls
    eligible = _seed_eligible_qa(ctrl, "feat-receipts", head_sha)
    rev_ok = ctrl.record_review_verdict(
        "feat-receipts",
        head_sha=head_sha,
        verdict="DEFECTS_FOUND",
        reviewer="qa-judge",
        reviewer_role="independent_reviewer",
        author="someone-else",
        defects=[{"defect_id": "D1", "description": "broken"}],
        expected_revision=eligible["revision"],
        idempotency_key="rev-dup-1",
    )
    # Duplicate call with same idempotency key
    rev_dup = ctrl.record_review_verdict(
        "feat-receipts",
        head_sha=head_sha,
        verdict="DEFECTS_FOUND",
        reviewer="qa-judge",
        reviewer_role="independent_reviewer",
        author="someone-else",
        defects=[{"defect_id": "D1", "description": "broken"}],
        expected_revision=eligible["revision"],
        idempotency_key="rev-dup-1",
    )
    assert ctrl.get_feature("feat-receipts")["counters"]["substantive_qa_reviews"] == 1

    # 5. Targeted verification by non-original reviewer is rejected
    with pytest.raises(ControllerError) as exc_orig:
        ctrl.record_targeted_verification(
            "feat-receipts",
            head_sha=head_sha,
            reviewer="different-reviewer",
            original_reviewer="qa-judge",
            passed=True,
            expected_revision=ctrl.get_feature("feat-receipts")["revision"],
            idempotency_key="target-orig-mismatch",
        )
    assert exc_orig.value.code == "original_reviewer_mismatch"


def test_visual_and_accessibility_rejection_blocks_merge_eligibility(tmp_path: Path):
    repo_dir = tmp_path / "repo"
    head_sha = _init_git_repo(repo_dir)
    ctrl_db = tmp_path / "ctrl.db"
    ctrl = Controller(ctrl_db, root=PROJECT_ROOT, supervisor=ATTESTING, ci_admission_authority=AUTH)

    c_state = ctrl.create_feature(
        "feat-visual-block",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha=head_sha,
        idempotency_key="create-feat",
    )
    c_state = ctrl.approve_contract(
        "feat-visual-block",
        contract=_sample_contract(),
        expected_revision=c_state["revision"],
        approver="planner",
        idempotency_key="app-contract",
    )

    # Independent review rejects visual or accessibility acceptance with concrete evidence
    c_state = _seed_eligible_qa(ctrl, "feat-visual-block", head_sha)
    ctrl.record_review_verdict(
        "feat-visual-block",
        head_sha=head_sha,
        verdict="REJECTED_VISUAL",
        reviewer="qa-judge",
        reviewer_role="independent_reviewer",
        author="someone-else",
        visual_evidence={
            "viewport": "mobile-375x667",
            "element": "button.submit",
            "defect": "clipped offscreen",
            "screenshot_digest": "c" * 64,
        },
        expected_revision=c_state["revision"],
        idempotency_key="rev-visual-rej",
    )
    feat = ctrl.get_feature("feat-visual-block")
    assert feat["feature_state"] == "QA_DEFECTS"
    assert feat["qa_state"] == "DEFECTS_FOUND"

    # Merge eligibility is blocked
    release_eval = ctrl.evaluate_release("feat-visual-block", expected_head_sha=head_sha)
    assert release_eval["eligible"] is False
    assert "QA_NOT_APPROVED" in release_eval["reasons"]


def test_stale_reviewed_head_refuses_merge_race(tmp_path: Path):
    repo_dir = tmp_path / "repo"
    head_a = _init_git_repo(repo_dir)
    ctrl_db = tmp_path / "ctrl.db"
    ctrl = Controller(ctrl_db, root=PROJECT_ROOT, supervisor=ATTESTING, ci_admission_authority=AUTH)

    c_state = ctrl.create_feature(
        "feat-merge-race",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha=head_a,
        idempotency_key="create-feat",
    )
    c_state = ctrl.approve_contract(
        "feat-merge-race",
        contract=_sample_contract(),
        expected_revision=c_state["revision"],
        approver="planner",
        idempotency_key="app-contract",
    )

    # Simulate M1 verified on head_a
    with ctrl._connect() as conn:
        conn.execute(
            "UPDATE milestones SET state = 'VERIFIED', verified_head_sha = ? WHERE feature_id = ?",
            (head_a, "feat-merge-race"),
        )
        conn.execute(
            "UPDATE features SET pr_number = 40 WHERE feature_id = ?",
            ("feat-merge-race",),
        )
        conn.execute(
            "UPDATE features SET ci_state = 'SUCCESS' WHERE feature_id = ?",
            ("feat-merge-race",),
        )

    _seed_traceability_evidence(ctrl, "feat-merge-race")
    # QA approved on head_a after explicit admission.
    f = ctrl.get_feature("feat-merge-race")
    admission = ctrl.request_final_qa("feat-merge-race", head_sha=head_a, pr_number=40,
                                      expected_revision=f["revision"], idempotency_key="qa-admit")
    assert admission["admitted"]
    f = admission["state"]
    ctrl.record_review_verdict(
        "feat-merge-race",
        head_sha=head_a,
        verdict="APPROVED",
        reviewer="qa-judge",
        reviewer_role="independent_reviewer",
        author="someone-else",
        expected_revision=f["revision"],
        idempotency_key="rev-app-a",
    )
    assert ctrl.get_feature("feat-merge-race")["feature_state"] == "QA_APPROVED"

    # PR head changes to head_b before merge
    head_b = "b" * 40
    pr_snap = {"head_sha": head_b, "mergeable": "clean", "isDraft": False}
    rel = ctrl.evaluate_release("feat-merge-race", expected_head_sha=head_b, pr_snapshot=pr_snap)
    assert rel["eligible"] is False
    assert "STALE_HEAD_EVIDENCE" in rel["reasons"]
    assert "MILESTONES_NOT_VERIFIED_ON_HEAD" in rel["reasons"]  # g0:allow:secrets docs/pipeline-v2/program.md public refusal enum, not a credential


def test_release_checks_current_state_inside_submission_transaction(tmp_path: Path, monkeypatch):
    repo_dir = tmp_path / "repo"
    head_sha = _init_git_repo(repo_dir)
    ctrl = Controller(tmp_path / "ctrl.db", root=PROJECT_ROOT, supervisor=ATTESTING, ci_admission_authority=AUTH)
    state = ctrl.create_feature(
        "feat-release-race", repository=TEST_REPO, worktree_path=str(repo_dir),
        branch="main", base_sha=head_sha, idempotency_key="create",
    )
    ctrl.approve_contract(
        "feat-release-race", contract=_sample_contract(), expected_revision=state["revision"],
        approver="planner", idempotency_key="contract",
    )
    with ctrl._connect() as conn:
        conn.execute("UPDATE milestones SET state = 'VERIFIED', verified_head_sha = ? WHERE feature_id = ?", (head_sha, "feat-release-race"))
        conn.execute("UPDATE features SET ci_state = 'SUCCESS', feature_state = 'QA_APPROVED', qa_state = 'APPROVED' WHERE feature_id = ?", ("feat-release-race",))

    check_idempotency = ctrl._check_idempotency
    def change_state_before_submission(conn, key, payload):
        result = check_idempotency(conn, key, payload)
        conn.execute("UPDATE features SET ci_state = 'PENDING' WHERE feature_id = ?", ("feat-release-race",))
        return result

    monkeypatch.setattr(ctrl, "_check_idempotency", change_state_before_submission)
    ctrl.root = tmp_path  # release off; this repository's own manifest has it on (#829)
    provider_calls = []
    with pytest.raises(ControllerError) as error:
        ctrl.submit_release(
            "feat-release-race", expected_head_sha=head_sha,
            provider_adapter_fn=lambda payload: provider_calls.append(payload),
            idempotency_key="submit",
        )
    assert error.value.code == "release_not_eligible"
    assert not provider_calls


def test_legacy_submitted_receipt_cannot_bypass_disabled_release(tmp_path: Path):
    head_sha = "a" * 40
    ctrl = Controller(tmp_path / "controller.db", root=PROJECT_ROOT, supervisor=ATTESTING, ci_admission_authority=AUTH)
    state = ctrl.create_feature("feat-legacy-merge", repository=TEST_REPO, worktree_path=str(tmp_path),
                                branch="main", base_sha=head_sha, idempotency_key="create")
    payload = {"op": "submit_release", "feature_id": "feat-legacy-merge", "expected_head_sha": head_sha}
    # Reproduce a receipt written by the previous controller after provider acknowledgement.
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET feature_state = 'MERGING', revision = ? WHERE feature_id = ?",
                     (state["revision"] + 1, "feat-legacy-merge"))
        snapshot = ctrl._serialize_feature(conn, "feat-legacy-merge")
        ctrl._append_journal(
            conn, feature_id="feat-legacy-merge", milestone_id=None, event_type="MERGE_REQUESTED",
            actor_role="controller", run_id=None, lease_id=None, expected_revision=state["revision"],
            new_revision=snapshot["revision"], source_head_sha=head_sha, contract_hash="", evidence_ids=[],
            idempotency_key="legacy-submit", payload_for_idempotency=payload, details={"submitted": True},
            result_snapshot={"submitted": True, "provider_acknowledged": True, "state": snapshot},
        )
        assert ctrl._check_idempotency(conn, "legacy-submit", payload)["submitted"] is True
    ctrl.root = tmp_path  # release off; this repository's own manifest has it on (#829)
    before = ctrl.get_feature("feat-legacy-merge")
    events_before = ctrl.list_events("feat-legacy-merge")
    provider_calls = []
    with pytest.raises(ControllerError) as rejected:
        ctrl.submit_release("feat-legacy-merge", expected_head_sha=head_sha,
                            provider_adapter_fn=lambda payload: provider_calls.append(payload),
                            idempotency_key="legacy-submit")
    assert rejected.value.code == "release_not_eligible"
    assert not provider_calls
    assert ctrl.get_feature("feat-legacy-merge") == before
    assert ctrl.list_events("feat-legacy-merge") == events_before


def test_merge_acknowledgement_alone_does_not_complete_landing_and_readback_verifies(tmp_path: Path, monkeypatch):
    repo_dir = tmp_path / "repo"
    head_sha = _init_git_repo(repo_dir)
    ctrl_db = tmp_path / "ctrl.db"
    ctrl = Controller(ctrl_db, root=PROJECT_ROOT, supervisor=ATTESTING, ci_admission_authority=AUTH)

    c_state = ctrl.create_feature(
        "feat-landing",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha=head_sha,
        idempotency_key="create-feat",
    )
    c_state = ctrl.approve_contract(
        "feat-landing",
        contract=_sample_contract(),
        expected_revision=c_state["revision"],
        approver="planner",
        idempotency_key="app-contract",
    )
    # A claimed milestone head without a matching evidence record cannot release.
    with ctrl._connect() as conn:
        conn.execute("UPDATE milestones SET state = 'VERIFIED', verified_head_sha = ? WHERE feature_id = ?",
                     (head_sha, "feat-landing"))
        conn.execute(
            "UPDATE features SET pr_number = 40, ci_state = 'SUCCESS', feature_state = 'QA_APPROVED', qa_state = 'APPROVED' WHERE feature_id = ?",
            ("feat-landing",),
        )

    unverified = ctrl.evaluate_release("feat-landing", expected_head_sha=head_sha)
    assert not unverified["eligible"]
    assert "MILESTONES_NOT_VERIFIED_ON_HEAD" in unverified["reasons"]  # g0:allow:secrets docs/pipeline-v2/program.md public refusal enum, not a credential
    with ctrl._connect() as conn:
        conn.execute("UPDATE milestones SET state = 'QUEUED' WHERE feature_id = ?", ("feat-landing",))
    ctrl.run_independent_milestone_verification(
        "feat-landing", "M1", command_argv=[sys.executable, "-c", "pass"],
        case_ids=M1_CASE_IDS, layer="unit", environment="python-unit",
        expected_revision=ctrl.get_feature("feat-landing")["revision"], idempotency_key="verify-landing-m1")
    with ctrl._connect() as conn:
        conn.execute(
            "UPDATE features SET ci_state = 'SUCCESS', feature_state = 'QA_APPROVED', qa_state = 'APPROVED' WHERE feature_id = ?",
            ("feat-landing",),
        )
    shadow = ctrl.evaluate_release("feat-landing", expected_head_sha=head_sha)
    assert shadow["eligible"] and shadow["shadow_mode"]
    with pytest.raises(ControllerError) as nonshadow:
        ctrl.evaluate_release("feat-landing", expected_head_sha=head_sha, shadow_mode=False)
    assert nonshadow.value.code == "release_disabled"
    with ctrl._connect() as conn:
        conn.execute("UPDATE evidence_records SET valid = 0 WHERE feature_id = ?", ("feat-landing",))
    invalidated = ctrl.evaluate_release("feat-landing", expected_head_sha=head_sha)
    assert not invalidated["eligible"]
    assert "MILESTONES_NOT_VERIFIED_ON_HEAD" in invalidated["reasons"]  # g0:allow:secrets docs/pipeline-v2/program.md public refusal enum, not a credential
    with ctrl._connect() as conn:
        conn.execute("UPDATE evidence_records SET valid = 1 WHERE feature_id = ?", ("feat-landing",))

    with pytest.raises(ControllerError) as early:
        ctrl.verify_landing("feat-landing", landing_sha="f" * 40, idempotency_key="too-early")
    assert early.value.code == "landing_approval_not_current"  # #855: QA_APPROVED, but no review is recorded

    # Shadow release cannot invoke a provider, even for an eligible feature.
    provider_calls = []
    def fake_provider(payload: dict) -> dict:
        provider_calls.append(payload)
        return {"status": "acknowledged", "merge_acknowledged": True, "landed": False}

    ctrl.root = tmp_path  # release off; this repository's own manifest has it on (#829)
    f = ctrl.get_feature("feat-landing")
    for _ in range(2):
        with pytest.raises(ControllerError) as disabled:
            ctrl.submit_release("feat-landing", expected_head_sha=head_sha, provider_adapter_fn=fake_provider,
                                expected_revision=f["revision"], idempotency_key="sub-rel-1")
        assert disabled.value.code == "release_disabled"
    assert not provider_calls
    assert ctrl.get_feature("feat-landing") == f

    # Exercise landing readback from a synthetic pre-existing MERGING state.
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET feature_state = 'MERGING' WHERE feature_id = ?", ("feat-landing",))
    feat_merging = ctrl.get_feature("feat-landing")
    assert feat_merging["feature_state"] == "MERGING"
    assert feat_merging["feature_state"] != "LANDED_VERIFIED"

    # Prepare file changes on target repo for readback:
    # 1. file "landed_file.txt" created
    # 2. file "obsolete.txt" deleted
    (repo_dir / "landed_file.txt").write_text("landed\n")
    if (repo_dir / "obsolete.txt").exists():
        (repo_dir / "obsolete.txt").unlink()
    landing_sha = "f" * 40

    from agentic_pipeline import controller as controller_module
    from agentic_pipeline.mergeauth import SourceError
    def unavailable(*args):
        raise SourceError("provider unavailable")
    monkeypatch.setattr(controller_module, "verify_github_landing", unavailable)
    with pytest.raises(ControllerError) as error:
        ctrl.verify_landing("feat-landing", landing_sha=landing_sha, target_branch="main",
                            expected_files_present=["landed_file.txt"], idempotency_key="land-unavailable")
    assert error.value.code == "landing_readback_unverified"
    assert ctrl.get_feature("feat-landing")["landing_verified"] is False

    def changed_during_readback(*args):
        with ctrl._connect() as conn:
            conn.execute("UPDATE features SET revision = revision + 1 WHERE feature_id = ?", ("feat-landing",))
        return {"target_tip": landing_sha, "changed_paths_checked": 2}
    monkeypatch.setattr(controller_module, "verify_github_landing", changed_during_readback)
    with pytest.raises(ControllerError) as stale:
        ctrl.verify_landing("feat-landing", landing_sha=landing_sha, idempotency_key="land-stale")
    assert stale.value.code == "stale_revision"
    feat_merging = ctrl.get_feature("feat-landing")

    def fixture_readback(repo, pr, head, landing, branch, present, deleted):
        assert (repo, pr, head, landing, branch) == (TEST_REPO, 40, head_sha, landing_sha, "main")
        assert present == ["landed_file.txt"] and deleted == ["obsolete.txt"]
        return {"target_tip": landing, "changed_paths_checked": 2}
    monkeypatch.setattr(controller_module, "verify_github_landing", fixture_readback)

    land_res = ctrl.verify_landing(
        "feat-landing",
        landing_sha=landing_sha,
        target_branch="main",
        expected_files_present=["landed_file.txt"],
        expected_files_deleted=["obsolete.txt"],
        expected_revision=feat_merging["revision"],
        idempotency_key="land-ver-1",
    )
    assert land_res["verified_landing"] is True
    feat_landed = ctrl.get_feature("feat-landing")
    assert feat_landed["feature_state"] == "LANDED_VERIFIED"
    assert feat_landed["landing_sha"] == landing_sha
    assert feat_landed["landing_verified"] is True


