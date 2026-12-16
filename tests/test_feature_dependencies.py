import pytest
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from conftest import same_state

from agentic_pipeline.controller import Controller, ControllerError

CONTRACT = {
    "id": "f", "version": 1, "schema_version": 2, "contract_sha256": "0" * 64,
    "requirements": [{"id": "REQ-1", "description": "x", "assurance": [{"kind": "scenario", "reference": "case;one"}]}],
    "coverage": [{"requirement_id": "REQ-1", "case_ids": ["case;one"], "layer": "unit"}],
    "milestones": [{"id": "M1", "depends_on": [], "requirements": ["REQ-1"], "case_ids": ["case;one"],
                    "risk": "low", "surfaces": ["domain"]}],
}


def test_replayed_approval_returns_slim_receipt_and_get_feature_the_full_lists(tmp_path):
    ctrl = Controller(tmp_path / "controller.db")
    created = create(ctrl, tmp_path, "a")
    assert ctrl.create_feature("a", repository="example/repo", worktree_path=str(tmp_path), branch="main",
                               base_sha="a" * 40, idempotency_key="create-a") == created
    args = dict(contract=CONTRACT, approver="planner", expected_revision=created["revision"], idempotency_key="approve-a")
    approved = ctrl.approve_contract("a", **args)
    replay = ctrl.approve_contract("a", **args)
    assert replay == approved
    assert "coverage" not in replay["contract"] and "invariants" not in replay["contract"]
    assert replay["contract"]["coverage_count"] == 1
    assert replay["contract"]["invariants_count"] == 0
    full = ctrl.get_feature("a")
    assert len(full["contract"]["coverage"]) == 1 and full["contract"]["invariants"] == []
    assert same_state(full, replay)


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
    assert a["next_safe_action"] == "WAIT_FOR_DEPENDENCIES"  # g0:allow:secrets docs/portable-lifecycle-contract.md public state label
    assert ctrl.set_feature_dependencies("a", dependencies=["b"], expected_revision=1, idempotency_key="deps-a") == a
    b = ctrl.set_feature_dependencies("b", dependencies=["c"], expected_revision=b["revision"], idempotency_key="deps-b")
    with pytest.raises(ControllerError) as cycle:
        ctrl.set_feature_dependencies("c", dependencies=["a"], expected_revision=c["revision"], idempotency_key="cycle")
    assert cycle.value.code == "feature_dependency_cycle"
    assert same_state(ctrl.get_feature("c"), c)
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


def test_held_draft_can_refresh_and_correct_dependencies_before_approval(tmp_path):
    ctrl = Controller(tmp_path / "controller.db")
    state = create(ctrl, tmp_path, "a")
    create(ctrl, tmp_path, "b")
    state = ctrl.set_feature_dependencies("a", dependencies=["b"], expected_revision=state["revision"], idempotency_key="set")
    contract = {
        "id": "f", "version": 1, "schema_version": 2, "contract_sha256": "0" * 64,
        "requirements": [{"id": "REQ-1", "description": "x", "assurance": [{"kind": "scenario", "reference": "case;one"}]}],
        "coverage": [{"requirement_id": "REQ-1", "case_ids": ["case;one"], "layer": "unit"}],
        "milestones": [{"id": "M1", "depends_on": [], "requirements": ["REQ-1"], "case_ids": ["case;one"],
                    "risk": "low", "surfaces": ["domain"]}],
    }
    with pytest.raises(ControllerError) as held:
        ctrl.approve_contract("a", contract=contract, approver="planner", expected_revision=state["revision"], idempotency_key="approve")
    assert held.value.code == "feature_dependencies_unverified"
    assert same_state(ctrl.get_feature("a"), state)
    state = ctrl.detect_source_or_contract_mutation("a", current_head_sha="b" * 40,
                                                    expected_revision=state["revision"], idempotency_key="refresh")
    assert state["feature_state"] == "DRAFT"
    state = ctrl.set_feature_dependencies("a", dependencies=[], expected_revision=state["revision"], idempotency_key="clear")
    state = ctrl.approve_contract("a", contract=contract, approver="planner", expected_revision=state["revision"], idempotency_key="approve")
    assert state["feature_state"] == "READY"


def test_dependencies_block_outbox_and_prior_actions_block_new_hold(tmp_path):
    ctrl = Controller(tmp_path / "controller.db")
    a = create(ctrl, tmp_path, "a")
    create(ctrl, tmp_path, "b")
    assert ctrl.dependency_add_blocked("a") is False
    queued = ctrl.enqueue_outbox("a", action_type="native_review_handoff", target_id="task",
                                 payload={}, idempotency_key="outbox")
    assert ctrl.dependency_add_blocked("a") is True
    assert ctrl.dependency_add_blocked("b") is False
    with pytest.raises(ControllerError) as conflict:
        ctrl.set_feature_dependencies("a", dependencies=["b"], expected_revision=a["revision"], idempotency_key="deps")
    assert conflict.value.code == "dependency_outbox_exists"
    # A legacy or externally altered database may already contain both a hold and a pending action.
    with ctrl._connect() as conn:
        conn.execute("INSERT INTO feature_dependencies (feature_id, depends_on_id) VALUES ('a', 'b')")
    called = []
    with pytest.raises(ControllerError) as held:
        ctrl.reconcile_outbox("a", executor_fn=lambda entry: called.append(entry))
    assert held.value.code == "feature_dependencies_unverified"
    assert called == []
    with pytest.raises(ControllerError) as denied:
        ctrl.enqueue_outbox("a", action_type="native_review_handoff", target_id="task",
                            payload={}, idempotency_key="outbox-new")
    assert denied.value.code == "feature_dependencies_unverified"
    with ctrl._connect() as conn:
        assert conn.execute("SELECT status FROM outbox WHERE outbox_id = ?", (queued["outbox_id"],)).fetchone()[0] == "PENDING"


def test_cli_can_set_and_clear_draft_dependencies(tmp_path, capsys):
    from agentic_pipeline.cli import main
    db = tmp_path / "controller.db"
    ctrl = Controller(db)
    create(ctrl, tmp_path, "a")
    create(ctrl, tmp_path, "b")
    common = ["controller", "--db", str(db), "set-dependencies", "--feature", "a"]
    assert main(common + ["--depends-on", "b", "--expected-revision", "1", "--idempotency-key", "set"]) == 0
    assert ctrl.get_feature("a")["feature_dependencies"] == ["b"]
    assert main(common + ["--expected-revision", "2", "--idempotency-key", "clear"]) == 0
    assert ctrl.get_feature("a")["feature_dependencies"] == []
    assert capsys.readouterr().out


def test_dependency_and_outbox_race_cannot_create_both(tmp_path):
    ctrl = Controller(tmp_path / "controller.db")
    state = create(ctrl, tmp_path, "a")
    create(ctrl, tmp_path, "b")
    barrier = Barrier(2)
    def attempt(kind):
        barrier.wait(timeout=5)
        try:
            if kind == "dependency":
                ctrl.set_feature_dependencies("a", dependencies=["b"], expected_revision=state["revision"], idempotency_key="deps-race")
            else:
                ctrl.enqueue_outbox("a", action_type="native_review_handoff", target_id="task", payload={}, idempotency_key="outbox-race")
            return "accepted"
        except ControllerError as exc:
            return exc.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, ("dependency", "outbox")))
    assert outcomes.count("accepted") == 1
    assert set(outcomes) & {"dependency_outbox_exists", "feature_dependencies_unverified"}
    with ctrl._connect() as conn:
        deps = conn.execute("SELECT COUNT(*) FROM feature_dependencies WHERE feature_id = 'a'").fetchone()[0]
        pending = conn.execute("SELECT COUNT(*) FROM outbox WHERE feature_id = 'a'").fetchone()[0]
    assert (deps, pending) in {(1, 0), (0, 1)}
