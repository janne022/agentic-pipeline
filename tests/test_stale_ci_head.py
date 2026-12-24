import sqlite3

import pytest

from agentic_pipeline.ci_admission import CIAdmissionAuthority
from agentic_pipeline.controller import Controller, ControllerError
from repair_repo import commit_change, init_repo


HEAD = "a" * 40
OLD = "b" * 40
AUTH = CIAdmissionAuthority()


def adm(state):
    return AUTH.simulated_admission(HEAD) if state == "SUCCESS" else {}


def controller_with_feature(tmp_path):
    ctrl = Controller(tmp_path / "controller.db", ci_admission_authority=AUTH)
    ctrl.create_feature("feature", repository="example/repo", worktree_path=str(tmp_path),
                        branch="feature", base_sha=HEAD, idempotency_key="create")
    return ctrl


def test_controller_connection_closes_after_success_and_rollback(tmp_path):
    ctrl = controller_with_feature(tmp_path)
    before = ctrl.get_feature("feature")
    with ctrl._connect() as conn:
        assert conn.execute("SELECT 1").fetchone()[0] == 1
    with pytest.raises(sqlite3.ProgrammingError):
        conn.execute("SELECT 1")
    with pytest.raises(RuntimeError):
        with ctrl._connect() as failed:
            failed.execute("BEGIN IMMEDIATE")
            failed.execute("UPDATE features SET ci_state = 'FAILED' WHERE feature_id = 'feature'")
            raise RuntimeError("interrupt transaction")
    with pytest.raises(sqlite3.ProgrammingError):
        failed.execute("SELECT 1")
    assert ctrl.get_feature("feature") == before


@pytest.mark.parametrize("state", ["SUCCESS", "FAILED", "PENDING"])
def test_stale_ci_notification_is_journaled_as_ignored_no_op(tmp_path, state):
    ctrl = controller_with_feature(tmp_path)
    before = ctrl.get_feature("feature")
    result = ctrl.process_ci_notification("feature", head_sha=OLD, ci_state=state, idempotency_key="stale")
    assert result["ignored"] is True and result["ignored_reason"] == "stale_ci_head"
    assert result["substantive_qa_spent"] == 0 and result["source_repair_spent"] == 0
    assert ctrl.get_feature("feature") == before
    events = ctrl.list_events("feature")
    assert events[-1]["event_type"] == "CI_NOTIFICATION_PROCESSED"  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    assert events[-1]["details"]["ignored"] is True
    # Replaying the same ignored notification returns the same receipt and journals nothing new.
    assert ctrl.process_ci_notification("feature", head_sha=OLD, ci_state=state, idempotency_key="stale") == result
    assert len(ctrl.list_events("feature")) == len(events)


def test_ignored_stale_receipt_is_not_reusable_once_that_head_is_current(tmp_path):
    ctrl = controller_with_feature(tmp_path)
    ctrl.process_ci_notification("feature", head_sha=OLD, ci_state="SUCCESS", idempotency_key="stale")
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET head_sha = ? WHERE feature_id = ?", (OLD, "feature"))
    with pytest.raises(ControllerError) as exc:
        ctrl.process_ci_notification("feature", head_sha=OLD, ci_state="SUCCESS", idempotency_key="stale")
    assert exc.value.code == "stale_ci_receipt"


def test_final_qa_returns_to_eligible_after_failed_then_successful_current_head_ci(tmp_path):
    ctrl = controller_with_feature(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET contract_version = 1, pr_number = 1, ci_state = 'FAILED' WHERE feature_id = 'feature'")
    refused = ctrl.request_final_qa("feature", head_sha=HEAD, pr_number=1, ci_state=None,
                                    expected_revision=ctrl.get_feature("feature")["revision"], idempotency_key="qa-1")
    assert not refused["admitted"] and "CI_NOT_SUCCESS" in refused["reasons"]
    # A stale notification for another head must not unblock it.
    ctrl.process_ci_notification("feature", head_sha=OLD, ci_state="SUCCESS", idempotency_key="stale-success")
    assert ctrl.get_feature("feature")["ci_state"] == "FAILED"
    ctrl.process_ci_notification("feature", head_sha=HEAD, ci_state="SUCCESS", idempotency_key="current-success",
                                 **AUTH.simulated_admission(HEAD))
    admitted = ctrl.request_final_qa("feature", head_sha=HEAD, pr_number=1, ci_state=None,
                                     expected_revision=ctrl.get_feature("feature")["revision"], idempotency_key="qa-2")
    assert admitted["admitted"]
    state = ctrl.get_feature("feature")
    assert (state["feature_state"], state["qa_state"], state["ci_state"]) == ("QA_READY", "ELIGIBLE", "SUCCESS")


def test_record_repair_budget_exhausted_only_when_defective_stage_and_rounds_spent(tmp_path):
    ctrl = controller_with_feature(tmp_path)
    args = dict(old_head_sha=HEAD, new_head_sha=OLD, repair_diff="fix",
                affected_paths=["file"], cited_defects=["D1"])
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET source_repair_rounds = 3 WHERE feature_id = 'feature'")  # #823: past 2
    # Not in the defect stage: eligibility is reported first, whatever the round count.
    with pytest.raises(ControllerError) as not_eligible:
        ctrl.record_repair("feature", idempotency_key="r1", **args)
    assert not_eligible.value.code == "repair_not_eligible"
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET feature_state = 'QA_DEFECTS', qa_state = 'DEFECTS_FOUND' WHERE feature_id = 'feature'")
    with pytest.raises(ControllerError) as exhausted:
        ctrl.record_repair("feature", idempotency_key="r2", **args)
    assert exhausted.value.code == "repair_budget_exhausted"
    # One spent round is still within budget (it proceeds to the defect-reference check).
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET source_repair_rounds = 1 WHERE feature_id = 'feature'")
    with pytest.raises(ControllerError) as within:
        ctrl.record_repair("feature", idempotency_key="r3", **args)
    assert within.value.code == "unknown_repair_defect"


def test_original_reviewer_argument_is_deprecated_and_not_required(tmp_path):
    ctrl = controller_with_feature(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET feature_state = 'QA_READY', qa_state = 'TARGETED_REVIEW', ci_state = 'SUCCESS' WHERE feature_id = 'feature'")
    with pytest.warns(DeprecationWarning, match="original_reviewer"):
        with pytest.raises(ControllerError) as mismatch:
            ctrl.record_targeted_verification("feature", head_sha=HEAD, reviewer="a", original_reviewer="b",
                                              passed=True, idempotency_key="t1")
    assert mismatch.value.code == "original_reviewer_mismatch"
    # Omitted: no warning, and the journaled receipt (absent here) decides.
    with pytest.raises(ControllerError) as absent:
        ctrl.record_targeted_verification("feature", head_sha=HEAD, reviewer="a", passed=True, idempotency_key="t2")
    assert absent.value.code == "repair_evidence_not_current"


def test_replay_of_previously_current_notification_is_refused_after_head_changes(tmp_path):
    ctrl = controller_with_feature(tmp_path)
    ctrl.process_ci_notification("feature", head_sha=HEAD, ci_state="PENDING", idempotency_key="event")
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET head_sha = ? WHERE feature_id = ?", (OLD, "feature"))
    before = ctrl.get_feature("feature")
    with pytest.raises(ControllerError) as exc:
        ctrl.process_ci_notification("feature", head_sha=HEAD, ci_state="PENDING", idempotency_key="event")
    assert exc.value.code == "stale_ci_head"
    assert ctrl.get_feature("feature") == before


@pytest.mark.parametrize("first,second", [("PENDING", "SUCCESS"), ("SUCCESS", "FAILED")])
def test_old_ci_notification_replay_does_not_return_an_outdated_state(tmp_path, first, second):
    ctrl = controller_with_feature(tmp_path)
    event = ctrl.process_ci_notification("feature", head_sha=HEAD, ci_state=first, idempotency_key="first", **adm(first))
    assert ctrl.process_ci_notification("feature", head_sha=HEAD, ci_state=first, idempotency_key="first", **adm(first)) == event
    ctrl.process_ci_notification("feature", head_sha=HEAD, ci_state=second, idempotency_key="second", **adm(second))
    before = ctrl.get_feature("feature")
    with pytest.raises(ControllerError) as exc:
        ctrl.process_ci_notification("feature", head_sha=HEAD, ci_state=first, idempotency_key="first", **adm(first))
    assert exc.value.code == "stale_ci_receipt"
    assert ctrl.get_feature("feature") == before


def test_reopening_an_existing_database_does_not_rewrite_state(tmp_path):
    ctrl = controller_with_feature(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("DROP TRIGGER invalidate_ci_on_identity_change")
        conn.execute("UPDATE features SET pr_number = 1, ci_state = 'SUCCESS' WHERE feature_id = 'feature'")
    before = ctrl.get_feature("feature")
    reopened = Controller(ctrl.db_path)
    assert reopened.get_feature("feature") == before
    with reopened._connect() as conn:
        conn.execute("UPDATE features SET head_sha = head_sha, pr_number = pr_number WHERE feature_id = 'feature'")
    assert reopened.get_feature("feature")["ci_state"] == "SUCCESS"
    with reopened._connect() as conn:
        conn.execute("UPDATE features SET pr_number = 2 WHERE feature_id = 'feature'")
    assert reopened.get_feature("feature")["ci_state"] == "STALE"


def test_head_change_invalidates_prior_success_even_before_a_new_notification(tmp_path):
    ctrl = controller_with_feature(tmp_path)
    contract = {
        "id": "f", "version": 1, "schema_version": 2, "contract_sha256": "0" * 64,
        "requirements": [{"id": "REQ-1", "description": "x",
                          "assurance": [{"kind": "scenario", "reference": "case;one"}]}],
        "coverage": [{"requirement_id": "REQ-1", "case_ids": ["case;one"], "layer": "unit"}],
        "milestones": [{"id": "M1", "depends_on": [], "requirements": ["REQ-1"],
                        "case_ids": ["case;one"], "surfaces": [], "risk": "low",
                        "architecture": "local", "visible_behavior": False}],
    }
    feature = ctrl.get_feature("feature")
    ctrl.approve_contract("feature", contract=contract, approver="planner",
                          expected_revision=feature["revision"], idempotency_key="approve")
    ctrl.process_ci_notification("feature", head_sha=HEAD, ci_state="SUCCESS", idempotency_key="success",
                                 **AUTH.simulated_admission(HEAD))
    leased = ctrl.acquire_lease("feature", "M1", worker_id="worker", run_id="run",
                                expected_revision=ctrl.get_feature("feature")["revision"], idempotency_key="lease")
    updated = ctrl.request_milestone_verification(
        "feature", "M1", lease_id=leased["lease"]["lease_id"], head_sha=OLD,
        summary="new head", expected_revision=leased["state"]["revision"], idempotency_key="verify")
    assert updated["head_sha"] == OLD
    assert updated["ci_state"] == "STALE"


@pytest.mark.parametrize("new_head,new_pr", [(OLD, 1), (HEAD, 2), (OLD, 2)])
def test_final_qa_does_not_carry_success_to_a_new_head_or_pr(tmp_path, new_head, new_pr):
    ctrl = controller_with_feature(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET contract_version = 1, pr_number = 1 WHERE feature_id = 'feature'")
        conn.execute("UPDATE features SET ci_state = 'SUCCESS' WHERE feature_id = 'feature'")
    before = ctrl.get_feature("feature")
    result = ctrl.request_final_qa("feature", head_sha=new_head, pr_number=new_pr, ci_state=None,
                                   expected_revision=before["revision"], idempotency_key="qa")
    assert not result["admitted"]
    assert "CI_HEAD_OR_PR_CHANGED" in result["reasons"]
    assert result["state"]["ci_state"] == "STALE"


def test_final_qa_cannot_create_a_success_state_from_its_own_argument(tmp_path):
    ctrl = controller_with_feature(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET contract_version = 1, pr_number = 1, ci_state = 'PENDING' WHERE feature_id = 'feature'")
    before = ctrl.get_feature("feature")
    result = ctrl.request_final_qa("feature", head_sha=HEAD, pr_number=1, ci_state="SUCCESS",
                                   expected_revision=before["revision"], idempotency_key="qa")
    assert not result["admitted"]
    assert "CI_SUCCESS_NOT_OBSERVED" in result["reasons"]
    assert result["state"]["ci_state"] == "PENDING"


@pytest.mark.parametrize("change", ["head", "pr", "ci_failure", "contract", "review_started"])
def test_cached_qa_admission_is_not_replayed_after_evidence_changes(tmp_path, change):
    ctrl = controller_with_feature(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET contract_version = 1, pr_number = 1 WHERE feature_id = 'feature'")
        conn.execute("UPDATE features SET ci_state = 'SUCCESS' WHERE feature_id = 'feature'")
    revision = ctrl.get_feature("feature")["revision"]
    first = ctrl.request_final_qa("feature", head_sha=HEAD, pr_number=1, ci_state=None,
                                  expected_revision=revision, idempotency_key="qa")
    assert first["admitted"]
    assert ctrl.request_final_qa("feature", head_sha=HEAD, pr_number=1, ci_state=None,
                                  expected_revision=revision, idempotency_key="qa") == first
    with ctrl._connect() as conn:
        if change == "head":
            conn.execute("UPDATE features SET head_sha = ? WHERE feature_id = 'feature'", (OLD,))
        elif change == "pr":
            conn.execute("UPDATE features SET pr_number = 2 WHERE feature_id = 'feature'")
        elif change == "contract":
            conn.execute("UPDATE features SET contract_version = contract_version + 1 WHERE feature_id = 'feature'")
        elif change == "review_started":
            conn.execute("UPDATE features SET qa_state = 'APPROVED' WHERE feature_id = 'feature'")
        else:
            conn.execute("UPDATE features SET ci_state = 'FAILED' WHERE feature_id = 'feature'")
    before = ctrl.get_feature("feature")
    with pytest.raises(ControllerError) as exc:
        ctrl.request_final_qa("feature", head_sha=HEAD, pr_number=1, ci_state=None,
                              expected_revision=revision, idempotency_key="qa")
    assert exc.value.code == "stale_qa_admission"
    assert ctrl.get_feature("feature") == before


@pytest.mark.parametrize("ci_state", ["PENDING", "FAILED", "STALE"])
@pytest.mark.parametrize("targeted", [False, True])
def test_review_cannot_advance_or_spend_budget_without_passing_ci(tmp_path, ci_state, targeted):
    ctrl = controller_with_feature(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET feature_state = 'QA_READY', qa_state = ?, ci_state = ? WHERE feature_id = 'feature'",
                     ("TARGETED_REVIEW" if targeted else "ELIGIBLE", ci_state))
    before = ctrl.get_feature("feature")
    with pytest.raises(ControllerError) as exc:
        if targeted:
            ctrl.record_targeted_verification("feature", head_sha=HEAD, reviewer="reviewer",
                                               original_reviewer="reviewer", passed=True, idempotency_key="review")
        else:
            ctrl.record_review_verdict("feature", head_sha=HEAD, verdict="APPROVED",
                                       reviewer="reviewer", idempotency_key="review")
    assert exc.value.code == "review_ci_not_ready"
    assert ctrl.get_feature("feature") == before


@pytest.mark.parametrize("targeted", [False, True])
def test_review_requires_the_matching_qa_stage_even_when_ci_is_green(tmp_path, targeted):
    ctrl = controller_with_feature(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET ci_state = 'SUCCESS' WHERE feature_id = 'feature'")
    before = ctrl.get_feature("feature")
    with pytest.raises(ControllerError) as exc:
        if targeted:
            ctrl.record_targeted_verification("feature", head_sha=HEAD, reviewer="reviewer",
                                               original_reviewer="reviewer", passed=True, idempotency_key="review")
        else:
            ctrl.record_review_verdict("feature", head_sha=HEAD, verdict="APPROVED",
                                       reviewer="reviewer", idempotency_key="review")
    assert exc.value.code == "review_not_eligible"
    assert ctrl.get_feature("feature") == before


# Coverage location (#159): only the full-review replay is covered here; the targeted-review
# replay after a CI regression is covered in tests/v2/test_p3_controller.py.
def test_review_replay_is_refused_after_ci_regresses(tmp_path):
    ctrl = controller_with_feature(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET pr_number = 1, head_sha = ? WHERE feature_id = 'feature'", (HEAD,))
        conn.execute("UPDATE features SET feature_state = 'QA_READY', qa_state = 'ELIGIBLE', ci_state = 'SUCCESS' WHERE feature_id = 'feature'")
    def review():
        return ctrl.record_review_verdict("feature", head_sha=HEAD, verdict="APPROVED",
                                           reviewer="reviewer", idempotency_key="review")
    first = review()
    assert review() == first
    ctrl.process_ci_notification("feature", head_sha=HEAD, ci_state="FAILED", idempotency_key="failed-ci")
    before = ctrl.get_feature("feature")
    with pytest.raises(ControllerError) as exc:
        review()
    assert exc.value.code == "stale_review_receipt"
    assert ctrl.get_feature("feature") == before


def test_targeted_review_without_recorded_defect_and_repair_is_rejected(tmp_path):
    ctrl = controller_with_feature(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET feature_state = 'QA_READY', qa_state = 'TARGETED_REVIEW', ci_state = 'SUCCESS' WHERE feature_id = 'feature'")
    before = ctrl.get_feature("feature")
    with pytest.raises(ControllerError) as exc:
        ctrl.record_targeted_verification("feature", head_sha=HEAD, reviewer="reviewer",
                                           original_reviewer="reviewer", passed=True, idempotency_key="review")
    assert exc.value.code == "repair_evidence_not_current"
    assert ctrl.get_feature("feature") == before


def test_repair_requires_current_recorded_defect_and_fences_replay(tmp_path):
    repo = tmp_path / "wt"
    old = init_repo(repo)  # real commits: record_repair reads the change from git (#384)
    new = commit_change(repo, {"file": "two\n"})
    ctrl = Controller(tmp_path / "controller.db", ci_admission_authority=AUTH)
    ctrl.create_feature("feature", repository="example/repo", worktree_path=str(repo),
                        branch="feature", base_sha=old, idempotency_key="create")
    args = dict(old_head_sha=old, new_head_sha=new, repair_diff="fix",
                affected_paths=["file"], cited_defects=["D1"], idempotency_key="repair")
    before = ctrl.get_feature("feature")
    with pytest.raises(ControllerError) as exc:
        ctrl.record_repair("feature", **args)
    assert exc.value.code == "repair_not_eligible"
    assert ctrl.get_feature("feature") == before
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET feature_state = 'QA_READY', qa_state = 'ELIGIBLE', ci_state = 'SUCCESS' WHERE feature_id = 'feature'")
    ctrl.record_review_verdict("feature", head_sha=old, verdict="DEFECTS_FOUND", reviewer="reviewer",
                               defects=[{"defect_id": "D1", "description": "broken"}], idempotency_key="defect")
    before = ctrl.get_feature("feature")
    for overrides, code in [({"old_head_sha": new}, "invalid_repair_heads"),
                            ({"new_head_sha": old}, "invalid_repair_heads"),
                            ({"cited_defects": ["invented"]}, "unknown_repair_defect")]:
        with pytest.raises(ControllerError) as exc:
            ctrl.record_repair("feature", **(args | overrides))
        assert exc.value.code == code
        assert ctrl.get_feature("feature") == before
    repair = ctrl.record_repair("feature", **args)
    assert ctrl.record_repair("feature", **args) == repair
    with pytest.raises(ControllerError) as exc:
        ctrl.record_repair("feature", **(args | {"repair_diff": "different"}))
    assert exc.value.code == "idempotency_payload_conflict"
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET ci_state = 'SUCCESS' WHERE feature_id = 'feature'")
    with pytest.raises(ControllerError) as exc:
        ctrl.record_repair("feature", **args)
    assert exc.value.code == "stale_repair_receipt"
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET head_sha = ? WHERE feature_id = 'feature'", (old,))
    with pytest.raises(ControllerError) as exc:
        ctrl.record_repair("feature", **args)
    assert exc.value.code == "stale_repair_receipt"


def test_cli_submit_release_reports_release_disabled_without_a_provider(tmp_path, capsys, monkeypatch):
    from agentic_pipeline.cli import main
    ctrl = controller_with_feature(tmp_path)
    # --repo: a root without a release: block. This repository's own manifest has release on (#829).
    argv = ["controller", "--db", str(ctrl.db_path), "--repo", str(tmp_path), "submit-release",
            "--feature", "feature", "--expected-head-sha", HEAD]
    # Ineligible work is refused for eligibility.
    assert main(argv + ["--idempotency-key", "rel-1"]) == 1
    assert "release_not_eligible" in capsys.readouterr().err
    # Even when eligible, the CLI gives the controller's shadow-mode refusal, never an acknowledgement.
    monkeypatch.setattr(Controller, "_evaluate_release",
                        lambda self, conn, feature_id, head, snap, shadow: {"eligible": True, "reasons": []})
    assert main(argv + ["--idempotency-key", "rel-2"]) == 1
    err = capsys.readouterr().err
    assert "release_disabled" in err and "acknowledged" not in err
