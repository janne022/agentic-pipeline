import pytest

from hermes_pipeline.controller import Controller, ControllerError


def create(ctrl, path, feature):
    return ctrl.create_feature(feature, repository="example/repo", worktree_path=str(path), branch="main",
                               base_sha="a" * 40, idempotency_key="create-" + feature)


def test_dependencies_are_durable_acyclic_and_hold_untrusted_completion(tmp_path):
    db = tmp_path / "controller.db"
    ctrl = Controller(db)
    a = create(ctrl, tmp_path, "a")
    b = create(ctrl, tmp_path, "b")
    c = create(ctrl, tmp_path, "c")
    a = ctrl.set_feature_dependencies("a", dependencies=["b"], expected_revision=a["revision"], idempotency_key="deps-a")
    assert a["feature_dependencies"] == ["b"]
    assert a["next_safe_action"] == "WAIT_FOR_DEPENDENCIES"
    assert ctrl.set_feature_dependencies("a", dependencies=["b"], expected_revision=1, idempotency_key="deps-a") == a
    b = ctrl.set_feature_dependencies("b", dependencies=["c"], expected_revision=b["revision"], idempotency_key="deps-b")
    with pytest.raises(ControllerError) as cycle:
        ctrl.set_feature_dependencies("c", dependencies=["a"], expected_revision=c["revision"], idempotency_key="cycle")
    assert cycle.value.code == "feature_dependency_cycle"
    assert ctrl.get_feature("c") == c
    with pytest.raises(ControllerError) as unknown:
        ctrl.set_feature_dependencies("c", dependencies=["missing"], expected_revision=c["revision"], idempotency_key="unknown")
    assert unknown.value.code == "feature_not_found"
    with pytest.raises(ControllerError) as self_cycle:
        ctrl.set_feature_dependencies("c", dependencies=["c"], expected_revision=c["revision"], idempotency_key="self")
    assert self_cycle.value.code == "feature_dependency_cycle"
    reopened = Controller(db)
    assert reopened.get_feature("a")["feature_dependencies"] == ["b"]
    assert reopened.verify_journal_replay("a")
    # A recorded landed state alone is not authenticated predecessor completion.
    with reopened._connect() as conn:
        conn.execute("UPDATE features SET feature_state = 'LANDED_VERIFIED', landing_verified = 1 WHERE feature_id = 'b'")
    before = reopened.get_feature("a")
    for operation in (
        lambda: reopened.schedule_next_milestone("a", expected_revision=before["revision"], idempotency_key="schedule"),
        lambda: reopened.acquire_lease("a", "M1", worker_id="worker", run_id="run", expected_revision=before["revision"], idempotency_key="lease"),
        lambda: reopened.request_final_qa("a", head_sha="a" * 40, pr_number=None, expected_revision=before["revision"], idempotency_key="qa"),
        lambda: reopened.process_ci_notification("a", head_sha="a" * 40, ci_state="SUCCESS", idempotency_key="ci"),
        lambda: reopened.run_independent_milestone_verification("a", "M1", command_argv=["unused"], case_ids=[], layer="unit", environment="test", expected_revision=before["revision"], idempotency_key="verify"),
        lambda: reopened.record_review_verdict("a", head_sha="a" * 40, verdict="APPROVED", reviewer="reviewer", idempotency_key="review"),
        lambda: reopened.record_repair("a", old_head_sha="a" * 40, new_head_sha="b" * 40, repair_diff="fix", affected_paths=["file"], cited_defects=["defect"], idempotency_key="repair"),
        lambda: reopened.record_targeted_verification("a", head_sha="a" * 40, reviewer="reviewer", original_reviewer="reviewer", passed=True, idempotency_key="targeted"),
    ):
        with pytest.raises(ControllerError) as held:
            operation()
        assert held.value.code == "feature_dependencies_unverified"
        assert reopened.get_feature("a") == before
    assert "FEATURE_DEPENDENCIES_UNVERIFIED" in reopened.evaluate_release("a", expected_head_sha="a" * 40)["reasons"]
    cleared = reopened.set_feature_dependencies("a", dependencies=[], expected_revision=before["revision"], idempotency_key="clear")
    assert cleared["feature_dependencies"] == []
    assert reopened.verify_journal_replay("a")
    with pytest.raises(ControllerError) as stale:
        reopened.set_feature_dependencies("a", dependencies=["b"], expected_revision=1, idempotency_key="deps-a")
    assert stale.value.code == "stale_dependency_receipt"


def test_dependency_edits_are_refused_after_work_starts(tmp_path):
    ctrl = Controller(tmp_path / "controller.db")
    a = create(ctrl, tmp_path, "a")
    create(ctrl, tmp_path, "b")
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET feature_state = 'ACTIVE', worker_attempts = 1 WHERE feature_id = 'a'")
    with pytest.raises(ControllerError) as exc:
        ctrl.set_feature_dependencies("a", dependencies=["b"], expected_revision=a["revision"], idempotency_key="late")
    assert exc.value.code == "dependency_edit_not_allowed"
