"""P5 native adapter, adversarial pilot, shadow mode, and rehearsed rollback tests."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile
import pytest

from hermes_pipeline.controller import Controller, ControllerError
from hermes_pipeline.native_adapter import (
    probe_native_environment,
    create_disposable_native_board,
    NativeBoardAdapter,
    run_shadow_comparison,
    rehearse_rollout,
    execute_rollback,
    redact_sensitive_payload,
    evaluate_retention_policy,
    record_unmeasured_metric,
    run_fault_matrix_simulation,
)


@pytest.fixture
def disposable_env():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        board_db = base / "isolated_kanban.db"
        work_dir = base / "work"
        work_dir.mkdir()
        ctrl_db = base / "controller.db"
        yield {
            "base": base,
            "board_db": board_db,
            "work_dir": work_dir,
            "ctrl_db": ctrl_db,
        }


def test_probe_native_environment():
    import shutil
    if shutil.which("hermes") is None or not Path("/home/hermes/.hermes/hermes-agent").is_dir():
        facts = probe_native_environment()
        assert facts["ok"] is False
        assert facts["runtime_isolation"] is False
        return
    facts = probe_native_environment()
    assert facts["ok"] is True
    assert "python_command" in facts
    assert isinstance(facts["python_command"], list)
    assert len(facts["python_command"]) >= 2
    assert "version" in facts
    assert "capabilities" in facts
    caps = facts["capabilities"]
    assert caps.get("kanban_db") is True
    assert caps.get("scheduled_wait") is True
    assert facts.get("runtime_isolation") is True


def test_disposable_native_board_lifecycle(disposable_env):
    board = create_disposable_native_board(disposable_env["board_db"])
    assert board.db_path.exists()

    # 1. Producer: create task
    task = board.create_task(
        title="P5 native lifecycle test card",
        body="## Acceptance\nExercise producer, scheduler, worker, and review admission",
        assignee="backend-worker",
        priority=10,
    )
    task_id = task["id"]
    assert task_id.startswith("t_") or len(task_id) >= 4

    # 2. Scheduler: list ready / tasks
    tasks = board.list_tasks(status="ready")
    assert any(t["id"] == task_id for t in tasks)

    # 3. Worker: claim task
    claim = board.claim_task(task_id, worker_profile="backend-worker", ttl_seconds=300)
    assert claim["ok"] is True
    assert claim["task"]["status"] == "running"

    # 4. Checkpoint / heartbeat
    cp = board.record_checkpoint(
        task_id,
        summary="Work in progress on M1",
        metadata={"milestone": "M1", "progress": 50},
    )
    assert cp["ok"] is True

    # 5. Scheduled CI wait
    consumer = {"pr": 12, "head": "f" * 40, "base": "main"}
    wait_res = board.begin_scheduled_wait(
        task_id,
        caller="backend-worker",
        consumer=consumer,
        delay_seconds=60,
    )
    assert wait_res["ok"] is True
    assert wait_res["event_id"] is not None

    apply_res = board.apply_scheduled_wait_result(
        task_id,
        caller="backend-worker",
        verdict="passed",
        event_id=wait_res["event_id"],
        snapshot=wait_res["snapshot"],
        reviewer="qa-judge",
    )
    assert apply_res["ok"] is True
    t_after_wait = board.get_task(task_id)
    assert t_after_wait is not None and t_after_wait["status"] == "review"

    # 6. Complete task
    comp = board.complete_task(
        task_id,
        summary="M1 verified and done",
        metadata={"verified": True},
    )
    assert comp["ok"] is True
    assert comp["task"]["status"] == "done"


def test_shadow_mode_and_replay_comparison(disposable_env):
    board = create_disposable_native_board(disposable_env["board_db"])
    t1 = board.create_task(title="Feature 1 task", body="Spec 1", assignee="backend-worker")
    board.claim_task(t1["id"], worker_profile="backend-worker")
    board.record_checkpoint(t1["id"], summary="50%", metadata={"step": 1})

    ctrl = Controller(disposable_env["ctrl_db"], root=disposable_env["work_dir"])
    shadow_result = run_shadow_comparison(board, ctrl)
    assert shadow_result["ok"] is True
    assert shadow_result["legacy_mutations"] == 0
    assert shadow_result["tasks_replayed"] >= 1
    assert shadow_result.get("controller_events_recorded", 0) >= 1
    shadow_fid = f"shadow-{t1['id']}"
    shadow_feat = ctrl.get_feature(shadow_fid)
    assert shadow_feat["feature_id"] == shadow_fid
    assert ctrl.verify_journal_replay(shadow_fid) is True
    assert "comparison_receipt" in shadow_result

    # Confirm legacy board state is untouched
    current_tasks = board.list_tasks()
    matching = [t for t in current_tasks if t["id"] == t1["id"]]
    assert len(matching) == 1
    assert matching[0]["status"] == "running"


def test_rehearsed_rollout_and_rollback(disposable_env):
    board = create_disposable_native_board(disposable_env["board_db"])

    # Setup legacy board with historical runs, counters and active-card sentinel
    h1 = board.create_task(title="Historical done task", body="Done", assignee="backend-worker")
    board.claim_task(h1["id"], worker_profile="backend-worker")
    board.complete_task(h1["id"], summary="Finished previously", metadata={"counter": 42})

    sentinel = board.create_task(title="Active Sentinel Card", body="Do not lose", assignee="backend-worker")
    claimed_sentinel = board.claim_task(sentinel["id"], worker_profile="backend-worker")
    assert claimed_sentinel["task"]["status"] == "running"

    baseline_state = board.snapshot_board()
    assert baseline_state["counters"]["completed"] >= 1
    assert baseline_state["active_cards_count"] >= 1

    # Rehearse rollout
    rollback_dir = disposable_env["base"] / "rollback_snapshots"
    rehearsal = rehearse_rollout(board, rollback_dir=rollback_dir)
    assert rehearsal["ok"] is True
    assert rehearsal["snapshot_saved"] is True

    # Mutate board after snapshot to prove rollback actually restores state
    mutated_card = board.create_task(title="Post-rollout transient card", body="Should vanish on rollback", assignee="backend-worker")
    board.complete_task(sentinel["id"], summary="Accidental rollout mutation", metadata={"mutated": True})
    assert board.get_task(sentinel["id"])["status"] == "done"

    # Simulate operator rollback
    rollback_res = execute_rollback(rollback_dir, board)
    assert rollback_res["ok"] is True
    assert rollback_res["restored"] is True

    # Assert post-rollout transient card is gone and historical events/counters/sentinel are intact
    assert board.get_task(mutated_card["id"]) is None
    post_state = board.snapshot_board()
    assert post_state["events_count"] == baseline_state["events_count"]
    assert post_state["counters"] == baseline_state["counters"]

    sentinel_task = board.get_task(sentinel["id"])
    assert sentinel_task["status"] == "running"
    assert sentinel_task["claim_lock"] == claimed_sentinel["task"]["claim_lock"]

    # Verify legacy dispatch path resumes without invented approvals
    resumed_claim = board.claim_task(sentinel["id"], worker_profile="backend-worker", force=True)
    assert resumed_claim["ok"] is True


def test_privacy_redaction_and_retention_policies():
    # 1. Privacy / Redaction
    raw_payload = {
        "user": "janne",
        "email": "jannis020609@gmail.com",
        "api_key": "sk-proj-secret1234567890abcdef",
        "github_token": "ghp" + "_" + "1234567890abcdefghijklmnopqrstuvwxyz",  # assembled at runtime: not a real token (#202),
        "nested": {
            "authorization": "Bearer ya29.a0AfH6SMA...",
            "safe_counter": 10,
        },
    }
    redacted = redact_sensitive_payload(raw_payload)
    assert redacted["user"] == "janne"
    assert redacted["email"] == "[REDACTED_EMAIL]"
    assert redacted["api_key"] == "[REDACTED_SECRET]"
    assert redacted["github_token"] == "[REDACTED_SECRET]"
    assert redacted["nested"]["authorization"] == "[REDACTED_SECRET]"
    assert redacted["nested"]["safe_counter"] == 10

    # 2. Retention policy
    events = [
        {"id": 1, "created_at": 1000, "kind": "heartbeat"},
        {"id": 2, "created_at": 5000000, "kind": "task_completed"},
    ]
    retention = evaluate_retention_policy(events, current_time=5000000, retention_seconds=100000)
    assert 1 in retention["eligible_gc_ids"]
    assert 2 not in retention["eligible_gc_ids"]
    assert retention["immutable_audit_preserved"] is True

    # 3. NOT_MEASURED metric recording
    unmeasured = record_unmeasured_metric("visual_accessibility_score", reason="requires_interactive_canvas")
    assert unmeasured["status"] == "NOT_MEASURED"
    assert unmeasured["metric"] == "visual_accessibility_score"
    assert unmeasured["fabricated"] is False


def test_rfc16_fault_matrix_simulation(disposable_env):
    matrix_results = run_fault_matrix_simulation(disposable_env["work_dir"])
    assert matrix_results["total"] == 12
    assert matrix_results["passed"] == 12
    for scenario_name, res in matrix_results["scenarios"].items():
        assert res["ok"] is True, f"Scenario {scenario_name} failed: {res}"
        assert res.get("executed") is True, f"Scenario {scenario_name} was not genuinely executed"
        assert isinstance(res.get("evidence"), dict) and res["evidence"], f"Scenario {scenario_name} missing evidence"
