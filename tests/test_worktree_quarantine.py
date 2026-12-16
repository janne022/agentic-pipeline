import subprocess
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from conftest import same_state

from agentic_pipeline.controller import Controller, ControllerError
from agentic_pipeline.local_board import board_feature


CONTRACT = {
    "id": "f", "version": 1, "schema_version": 2, "contract_sha256": "0" * 64,
    "requirements": [{"id": "REQ-1", "description": "x", "assurance": [{"kind": "scenario", "reference": "case;one"}]}],
    "coverage": [{"requirement_id": "REQ-1", "case_ids": ["case;one"], "layer": "unit"}],
    "milestones": [{"id": "M1", "depends_on": [], "requirements": ["REQ-1"], "case_ids": ["case;one"],
                    "risk": "low", "surfaces": ["domain"]}],
}


def ready(ctrl, name, path):
    state = ctrl.create_feature(name, repository="example/repo", worktree_path=str(path), branch="main",
                                base_sha="a" * 40, idempotency_key="create-" + name)
    return ctrl.approve_contract(name, contract=CONTRACT, approver="planner", expected_revision=state["revision"],
                                 idempotency_key="approve-" + name)


@pytest.mark.parametrize("end", ["expired", "checkpoint", "recovery", "verification_request", "block"])
def test_lingering_writer_holds_overlapping_worktrees_after_restart(tmp_path, end):
    parent = tmp_path / "repo"
    nested = parent / "nested"
    nested.mkdir(parents=True)
    db = tmp_path / "controller.db"
    ctrl = Controller(db)
    owner = ready(ctrl, "owner", parent)
    other = ready(ctrl, "other", nested)
    draft = ctrl.create_feature("draft", repository="example/repo", worktree_path=str(nested), branch="main",
                                base_sha="a" * 40, idempotency_key="create-draft")
    marker = parent / "still-writing"
    script = "import pathlib,sys,time\np=pathlib.Path(sys.argv[1])\nwhile True:\n p.write_text(str(time.time_ns()))\n time.sleep(.02)"
    writer = subprocess.Popen([sys.executable, "-c", script, str(marker)])
    try:
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert marker.exists() and writer.poll() is None
        lease = ctrl.acquire_lease("owner", "M1", worker_id="worker", run_id="run",
                                   expected_revision=owner["revision"], idempotency_key="lease")
        args = dict(lease_id=lease["lease"]["lease_id"], expected_revision=lease["state"]["revision"])
        if end == "expired":
            ctrl.expire_leases(now_epoch=time.time() + 3600)
        elif end == "checkpoint":
            ctrl.record_checkpoint("owner", "M1", **args, head_sha="a" * 40, changed_paths=[], tests_run=[],
                                   open_criteria=[], owned_resources=[], next_command=[], idempotency_key="checkpoint")
        elif end == "recovery":
            ctrl.recover_interrupted_worker("owner", "M1", **args, outcome="no_receipt", idempotency_key="recover")
        elif end == "verification_request":
            ctrl.request_milestone_verification("owner", "M1", **args, head_sha="a" * 40,
                                               summary="done", idempotency_key="request")
        else:
            ctrl.handle_native_compatibility_request("owner", "M1", **args, native_action="kanban_block",
                                                     head_sha="a" * 40, external_prerequisite="service",
                                                     idempotency_key="block")
        assert writer.poll() is None
        reopened = Controller(db)
        other_now = reopened.get_feature("other")
        assert other_now["revision"] == other["revision"]
        assert other_now["next_safe_action"] == "WAIT_FOR_WORKTREE_SUPERVISION"  # g0:allow:secrets public state label
        assert "previous worker may still write" in other_now["worktree_hold"]
        projected = board_feature(other_now, reopened)
        assert projected["worktree_hold"] == other_now["worktree_hold"]
        assert "not yet supported" in projected["verification_unavailable_reason"]
        with pytest.raises(ControllerError) as denied:
            reopened.acquire_lease("other", "M1", worker_id="other", run_id="run2",
                                   expected_revision=other["revision"], idempotency_key="lease2")
        assert denied.value.code == "worktree_writer_unverified"
        with pytest.raises(ControllerError) as denied_schedule:
            reopened.schedule_next_milestone("other", expected_revision=other["revision"], idempotency_key="schedule")
        assert denied_schedule.value.code == "worktree_writer_unverified"
        with pytest.raises(ControllerError) as denied_approval:
            reopened.approve_contract("draft", contract=CONTRACT, approver="planner", expected_revision=draft["revision"], idempotency_key="approve-draft")
        assert denied_approval.value.code == "worktree_writer_unverified"
        assert reopened.verify_journal_replay("owner") and reopened.verify_journal_replay("other")
    finally:
        writer.terminate()
        writer.wait(timeout=10)


def test_verifier_is_not_launched_or_replayed_without_supervision(tmp_path, monkeypatch):
    ctrl = Controller(tmp_path / "controller.db")
    state = ready(ctrl, "a", tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("verification must not launch"))
    monkeypatch.setattr(ctrl, "_check_idempotency", lambda *args, **kwargs: pytest.fail("cached verification must not replay"))
    with pytest.raises(ControllerError) as denied:
        ctrl.run_independent_milestone_verification("a", "M1", command_argv=[sys.executable, "-c", "pass"],
                                                  case_ids=["case;one"], layer="unit", environment="test",
                                                  expected_revision=state["revision"], idempotency_key="verify")
    assert denied.value.code == "verification_supervision_unsupported"
    assert same_state(ctrl.get_feature("a"), state)
    assert not (tmp_path / ".apipe").exists()



class DecliningSupervisor:
    """A supervisor that is attached but attests nothing."""

    def __init__(self):
        self.asked = []

    def attests_writers_terminated(self, worktree, lease_id):
        self.asked.append(("writers", lease_id))
        return False

    def attests_verifier_isolation(self, feature_id, milestone_id):
        self.asked.append(("verifier", feature_id, milestone_id))
        return False

    def attests_supervised_dispatch(self, feature_id):
        self.asked.append(("dispatch", feature_id))
        return False


def test_an_attached_supervisor_must_attest_before_anything_runs(tmp_path, monkeypatch):
    supervisor = DecliningSupervisor()
    ctrl = Controller(tmp_path / "controller.db", supervisor=supervisor)
    state = ready(ctrl, "a", tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("verification must not launch"))
    with pytest.raises(ControllerError) as denied:
        ctrl.run_independent_milestone_verification("a", "M1", command_argv=[sys.executable, "-c", "pass"],
                                                  case_ids=["case;one"], layer="unit", environment="test",
                                                  expected_revision=state["revision"], idempotency_key="verify")
    assert denied.value.code == "verification_supervision_unsupported"
    assert ("verifier", "a", "M1") in supervisor.asked

    other = ready(ctrl, "other", tmp_path / "nested")
    ctrl.acquire_lease("other", "M1", worker_id="w", run_id="r", expected_revision=other["revision"], idempotency_key="lease")
    ctrl.expire_leases(now_epoch=time.time() + 3600)
    with pytest.raises(ControllerError) as held:
        ctrl.schedule_next_milestone("a", expected_revision=state["revision"], idempotency_key="schedule")
    assert held.value.code == "worktree_writer_unverified"
    assert any(entry[0] == "writers" for entry in supervisor.asked)
    assert board_feature(ctrl.get_feature("a"), ctrl)["worktree_hold"]

def test_cached_schedule_cannot_bypass_another_features_lease(tmp_path):
    ctrl = Controller(tmp_path / "controller.db")
    first = ready(ctrl, "first", tmp_path)
    other = ready(ctrl, "other", tmp_path)
    schedule_args = dict(expected_revision=first["revision"], idempotency_key="schedule")
    assert ctrl.schedule_next_milestone("first", **schedule_args)["scheduled_milestone_id"] == "M1"
    ctrl.acquire_lease("other", "M1", worker_id="other", run_id="run", expected_revision=other["revision"], idempotency_key="lease")
    with pytest.raises(ControllerError) as busy:
        ctrl.schedule_next_milestone("first", **schedule_args)
    assert busy.value.code == "worktree_lease_busy"
    ctrl.expire_leases(now_epoch=time.time() + 3600)
    with pytest.raises(ControllerError) as held:
        ctrl.schedule_next_milestone("first", **schedule_args)
    assert held.value.code == "worktree_writer_unverified"


@pytest.mark.parametrize("kind", ["checkpoint", "verification_request"])
def test_lost_worker_response_replays_only_as_historical_and_never_allows_reuse(tmp_path, kind):
    ctrl = Controller(tmp_path / "controller.db")
    state = ready(ctrl, "owner", tmp_path)
    lease = ctrl.acquire_lease("owner", "M1", worker_id="worker", run_id="run", expected_revision=state["revision"], idempotency_key="lease")
    args = dict(lease_id=lease["lease"]["lease_id"], head_sha="a" * 40,
                expected_revision=lease["state"]["revision"], idempotency_key="done")
    if kind == "checkpoint":
        operation = lambda: ctrl.record_checkpoint("owner", "M1", **args, changed_paths=[], tests_run=[], open_criteria=[], owned_resources=[], next_command=[])
    else:
        operation = lambda: ctrl.request_milestone_verification("owner", "M1", **args, summary="done")
    first = operation()
    event_count = len(ctrl.list_events("owner"))
    replay = operation()
    assert replay["receipt_observation"] == "historical_unverified"
    assert replay["worktree_reuse_authorized"] is False
    assert {key: value for key, value in replay.items() if key not in {"receipt_observation", "worktree_reuse_authorized"}} == first
    assert len(ctrl.list_events("owner")) == event_count
    with pytest.raises(ControllerError) as denied:
        ctrl.acquire_lease("owner", "M1", worker_id="other", run_id="new", expected_revision=first["revision"], idempotency_key="new")
    assert denied.value.code == "worktree_writer_unverified"
    with ctrl._connect() as conn:
        conn.execute("INSERT INTO leases (lease_id,feature_id,milestone_id,canonical_worktree,worker_id,run_id,status,acquired_at,expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     ("later", "other", "M1", str(tmp_path), "other", "later", "EXPIRED", 2, 3))
    with pytest.raises(ControllerError) as stale:
        operation()
    assert stale.value.code == "worktree_writer_unverified"


def test_outbox_callbacks_never_run_and_pending_actions_survive_hold(tmp_path):
    ctrl = Controller(tmp_path / "controller.db")
    state = ready(ctrl, "owner", tmp_path)
    pending = ctrl.enqueue_outbox("owner", action_type="native_review_handoff", target_id="task", payload={}, idempotency_key="outbox")
    invoked = []
    with pytest.raises(ControllerError) as unsupported:
        ctrl.reconcile_outbox("owner", executor_fn=lambda entry: invoked.append("execute"), readback_fn=lambda entry: invoked.append("read"))
    assert unsupported.value.code == "outbox_supervision_unsupported" and invoked == []
    ctrl.acquire_lease("owner", "M1", worker_id="worker", run_id="run", expected_revision=state["revision"], idempotency_key="lease")
    ctrl.expire_leases(now_epoch=time.time() + 3600)
    with pytest.raises(ControllerError) as held:
        ctrl.reconcile_outbox("owner", executor_fn=lambda entry: invoked.append("execute"), readback_fn=lambda entry: invoked.append("read"))
    assert held.value.code == "worktree_writer_unverified" and invoked == []
    with pytest.raises(ControllerError) as enqueue:
        ctrl.enqueue_outbox("owner", action_type="native_review_handoff", target_id="task", payload={}, idempotency_key="new")
    assert enqueue.value.code == "worktree_writer_unverified"
    with ctrl._connect() as conn:
        assert conn.execute("SELECT status FROM outbox WHERE outbox_id = ?", (pending["outbox_id"],)).fetchone()[0] == "PENDING"


def test_outbox_reconciliation_cannot_race_a_new_lease_into_execution(tmp_path):
    ctrl = Controller(tmp_path / "controller.db")
    state = ready(ctrl, "owner", tmp_path)
    pending = ctrl.enqueue_outbox("owner", action_type="native_review_handoff", target_id="task", payload={}, idempotency_key="outbox")
    barrier = Barrier(2)
    invoked = []
    def run(kind):
        barrier.wait(timeout=5)
        try:
            if kind == "lease":
                ctrl.acquire_lease("owner", "M1", worker_id="worker", run_id="run", expected_revision=state["revision"], idempotency_key="lease")
                return "leased"
            ctrl.reconcile_outbox("owner", executor_fn=lambda entry: invoked.append("execute"), readback_fn=lambda entry: invoked.append("read"))
            return "executed"
        except ControllerError as exc:
            return exc.code
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(run, ("lease", "reconcile")))
    assert outcomes[0] == "leased" and outcomes[1] in {"worktree_lease_busy", "outbox_supervision_unsupported"}
    assert invoked == []
    with ctrl._connect() as conn:
        assert conn.execute("SELECT status FROM outbox WHERE outbox_id = ?", (pending["outbox_id"],)).fetchone()[0] == "PENDING"


@pytest.mark.parametrize("prior_status", ["RELEASED", "EXPIRED", "FENCED", "UNKNOWN_LEGACY"])
def test_cached_lease_cannot_bypass_legacy_worktree_history(tmp_path, prior_status):
    ctrl = Controller(tmp_path / "controller.db")
    state = ready(ctrl, "owner", tmp_path)
    args = dict(worker_id="worker", run_id="run", expected_revision=state["revision"], idempotency_key="lease")
    lease = ctrl.acquire_lease("owner", "M1", **args)
    assert ctrl.acquire_lease("owner", "M1", **args) == lease
    with ctrl._connect() as conn:
        conn.execute("INSERT INTO leases (lease_id,feature_id,milestone_id,canonical_worktree,worker_id,run_id,status,acquired_at,expires_at) VALUES (?,?,?,?,?,?,?,?,?)",
                     ("old-lease", "legacy", "M1", str(tmp_path), "old-worker", "old-run", prior_status, 0, 1))
    with pytest.raises(ControllerError) as denied:
        ctrl.acquire_lease("owner", "M1", **args)
    assert denied.value.code == "worktree_writer_unverified"
    with pytest.raises(ControllerError) as checkpoint:
        ctrl.record_checkpoint("owner", "M1", lease_id=lease["lease"]["lease_id"], head_sha="a" * 40,
                               changed_paths=[], tests_run=[], open_criteria=[], owned_resources=[], next_command=[],
                               expected_revision=lease["state"]["revision"], idempotency_key="checkpoint")
    assert checkpoint.value.code == "worktree_writer_unverified"
    with pytest.raises(ControllerError) as completion:
        ctrl.request_milestone_verification("owner", "M1", lease_id=lease["lease"]["lease_id"], head_sha="a" * 40,
                                           summary="done", expected_revision=lease["state"]["revision"], idempotency_key="done")
    assert completion.value.code == "worktree_writer_unverified"


def test_legacy_verifier_history_holds_all_paths_without_a_worker_lease(tmp_path, monkeypatch):
    db = tmp_path / "controller.db"
    ctrl = Controller(db)
    ready_state = ready(ctrl, "old", tmp_path)
    draft = ctrl.create_feature("draft", repository="example/repo", worktree_path=str(tmp_path), branch="main",
                                base_sha="a" * 40, idempotency_key="create-draft")
    schedule_args = dict(expected_revision=ready_state["revision"], idempotency_key="schedule")
    ctrl.schedule_next_milestone("old", **schedule_args)
    # Simulate a database created by an older controller: it has no boundary marker
    # and old verification attempts may have left no lease or durable reservation.
    with ctrl._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM leases").fetchone()[0] == 0
        conn.execute("DROP TABLE controller_verifier_history")  # db-guard:allow:db-name-guard #168 disposable tmp_path database
    reopened = Controller(db)
    with reopened._connect() as conn:
        assert conn.execute("SELECT initialized_without_legacy_schema FROM controller_verifier_history").fetchone()[0] == 0
    marker = tmp_path / "legacy-writer"
    script = "import pathlib,sys,time\np=pathlib.Path(sys.argv[1])\nwhile True:\n p.write_text(str(time.time_ns()))\n time.sleep(.02)"
    writer = subprocess.Popen([sys.executable, "-c", script, str(marker)])
    try:
        deadline = time.monotonic() + 10
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.02)
        assert marker.exists() and writer.poll() is None
        current = reopened.get_feature("old")
        assert "unknown legacy verifier history" in current["worktree_hold"]
        assert current["next_safe_action"] == "WAIT_FOR_WORKTREE_SUPERVISION"  # g0:allow:secrets public state label
        with pytest.raises(ControllerError) as denied:
            reopened.acquire_lease("old", "M1", worker_id="new", run_id="new", expected_revision=current["revision"], idempotency_key="lease")
        assert denied.value.code == "worktree_history_unknown"
        with pytest.raises(ControllerError) as schedule:
            reopened.schedule_next_milestone("old", **schedule_args)
        assert schedule.value.code == "worktree_history_unknown"
        monkeypatch.setattr('agentic_pipeline.controller.freeze', lambda *_: pytest.fail("held worktree must not be frozen"))
        with pytest.raises(ControllerError) as approval:
            reopened.approve_contract("draft", contract=CONTRACT, approver="planner", expected_revision=draft["revision"], idempotency_key="approve")
        assert approval.value.code == "worktree_history_unknown"
        assert "VERIFIER_HISTORY_UNKNOWN" in reopened.evaluate_release("old", expected_head_sha="a" * 40)["reasons"]  # g0:allow:secrets #168 public reason code
    finally:
        writer.terminate()
        writer.wait(timeout=10)


@pytest.mark.parametrize("legacy", [False, True])
def test_concurrent_initialization_cannot_misclassify_legacy_schema(tmp_path, legacy):
    db = tmp_path / "controller.db"
    if legacy:
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE legacy_schema (id INTEGER)")
    barrier = Barrier(2)
    def start(_):
        barrier.wait(timeout=5)
        c = Controller(db)
        with c._connect() as conn:
            return conn.execute("SELECT initialized_without_legacy_schema FROM controller_verifier_history").fetchone()[0]
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(start, range(2))) == [int(not legacy)] * 2


@pytest.mark.parametrize("schema", [
    "CREATE VIEW old_view AS SELECT 1 AS value",
    "CREATE TABLE controller_verifier_history (id INTEGER PRIMARY KEY, initialized_without_legacy_schema INTEGER NOT NULL)",
])
def test_ambiguous_existing_schema_never_becomes_fresh(tmp_path, schema):
    db = tmp_path / "ambiguous.db"
    with sqlite3.connect(db) as conn:
        conn.execute(schema)
    ctrl = Controller(db)
    with ctrl._connect() as conn:
        assert conn.execute("SELECT initialized_without_legacy_schema FROM controller_verifier_history").fetchone()[0] == 0


@pytest.mark.parametrize("legacy", [False, True])
def test_initialization_failure_rolls_back_marker_and_schema(tmp_path, monkeypatch, legacy):
    import agentic_pipeline.controller as module
    db = tmp_path / "interrupted.db"
    if legacy:
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE legacy_schema (id INTEGER)")
    schema = module.SCHEMA_SQL
    monkeypatch.setattr(module, "SCHEMA_SQL", schema + "\nINVALID SQL;")
    with pytest.raises(sqlite3.OperationalError):
        Controller(db)
    with sqlite3.connect(db) as conn:
        assert not conn.execute("SELECT name FROM sqlite_master WHERE name IN ('features', 'controller_verifier_history')").fetchall()
    monkeypatch.setattr(module, "SCHEMA_SQL", schema)
    ctrl = Controller(db)
    with ctrl._connect() as conn:
        assert conn.execute("SELECT initialized_without_legacy_schema FROM controller_verifier_history").fetchone()[0] == int(not legacy)


def test_prior_writer_holds_legacy_verified_state_and_review_actions(tmp_path):
    ctrl = Controller(tmp_path / "controller.db")
    state = ready(ctrl, "old", tmp_path)
    ctrl.acquire_lease("old", "M1", worker_id="worker", run_id="run", expected_revision=state["revision"], idempotency_key="lease")
    ctrl.expire_leases(now_epoch=time.time() + 3600)
    with ctrl._connect() as conn:
        conn.execute("UPDATE milestones SET state = 'VERIFIED', verified_head_sha = ? WHERE feature_id = 'old'", ("a" * 40,))
        conn.execute("UPDATE features SET feature_state = 'QA_READY', qa_state = 'ELIGIBLE', ci_state = 'SUCCESS', pr_number = 1 WHERE feature_id = 'old'")
    current = ctrl.get_feature("old")
    assert current["next_safe_action"] == "WAIT_FOR_WORKTREE_SUPERVISION"  # g0:allow:secrets public state label
    operations = [
        lambda: ctrl.schedule_next_milestone("old", expected_revision=current["revision"], idempotency_key="schedule"),
        lambda: ctrl.process_ci_notification("old", head_sha="a" * 40, ci_state="SUCCESS", idempotency_key="ci"),
        lambda: ctrl.request_final_qa("old", head_sha="a" * 40, pr_number=1, expected_revision=current["revision"], idempotency_key="qa"),
        lambda: ctrl.record_review_verdict("old", head_sha="a" * 40, verdict="APPROVED", reviewer="reviewer", idempotency_key="review"),
        lambda: ctrl.record_repair("old", old_head_sha="a" * 40, new_head_sha="b" * 40, repair_diff="fix", affected_paths=["file"], cited_defects=["defect"], idempotency_key="repair"),
        lambda: ctrl.record_targeted_verification("old", head_sha="a" * 40, reviewer="reviewer", original_reviewer="reviewer", passed=True, idempotency_key="targeted"),
    ]
    for operation in operations:
        with pytest.raises(ControllerError) as held:
            operation()
        assert held.value.code == "worktree_writer_unverified"
    result = ctrl.evaluate_release("old", expected_head_sha="a" * 40)
    assert not result["eligible"] and "WORKTREE_WRITER_UNVERIFIED" in result["reasons"]


class FakeProcessSupervisor:
    """ProcessSupervisor stand-in: attests a lease only after a simulated verified termination."""

    def __init__(self):
        self.terminated = set()
        self.terminate_calls = []
        self.attest_calls = []

    def terminate_lease(self, lease_id):
        self.terminate_calls.append(lease_id)
        self.terminated.add(lease_id)

    def attests_writers_terminated(self, lease_id):
        self.attest_calls.append(lease_id)
        return lease_id in self.terminated


def _expired_sibling_leases(tmp_path, ctrl):
    parent = tmp_path / "repo"
    (parent / "a").mkdir(parents=True)
    (parent / "b").mkdir()
    first = ready(ctrl, "first", parent / "a")
    second = ready(ctrl, "second", parent / "b")
    other = ready(ctrl, "other", parent)
    lease_a = ctrl.acquire_lease("first", "M1", worker_id="w", run_id="r1", expected_revision=first["revision"],
                                 idempotency_key="lease-a")["lease"]["lease_id"]
    lease_b = ctrl.acquire_lease("second", "M1", worker_id="w", run_id="r2", expected_revision=second["revision"],
                                 idempotency_key="lease-b")["lease"]["lease_id"]
    ctrl.expire_leases(now_epoch=time.time() + 3600)
    return other, lease_a, lease_b


def test_process_supervisor_releases_hold_only_for_the_verified_lease(tmp_path):
    fake = FakeProcessSupervisor()
    ctrl = Controller(tmp_path / "controller.db", process_supervisor=fake)
    other, lease_a, lease_b = _expired_sibling_leases(tmp_path, ctrl)

    def attempt(key):
        return ctrl.acquire_lease("other", "M1", worker_id="w", run_id="r3",
                                  expected_revision=other["revision"], idempotency_key=key)

    with pytest.raises(ControllerError) as held:
        attempt("other-1")
    assert held.value.code == "worktree_writer_unverified"
    fake.terminate_lease(lease_a)
    with pytest.raises(ControllerError) as still:  # lease_b is not attested
        attempt("other-2")
    assert still.value.code == "worktree_writer_unverified"
    fake.terminate_lease(lease_b)
    assert attempt("other-3")["lease"]["lease_id"]
    assert fake.terminate_calls == [lease_a, lease_b]  # only the test's own calls; attestation never signals


def test_process_supervisor_alone_never_attests_verification_or_dispatch(tmp_path, monkeypatch):
    fake = FakeProcessSupervisor()
    ctrl = Controller(tmp_path / "controller.db", process_supervisor=fake)
    state = ready(ctrl, "a", tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("verification must not launch"))
    with pytest.raises(ControllerError) as denied:
        ctrl.run_independent_milestone_verification("a", "M1", command_argv=[sys.executable, "-c", "pass"],
                                                  case_ids=["case;one"], layer="unit", environment="test",
                                                  expected_revision=state["revision"], idempotency_key="verify")
    assert denied.value.code == "verification_supervision_unsupported"
    with pytest.raises(ControllerError) as dispatch:
        ctrl._require_outbox_supervision("a")
    assert dispatch.value.code == "outbox_supervision_unsupported"
    assert "not yet supported" in board_feature(ctrl.get_feature("a"), ctrl)["verification_unavailable_reason"]
    assert fake.terminate_calls == []


def test_restart_with_a_fresh_process_supervisor_keeps_the_hold(tmp_path):
    db = tmp_path / "controller.db"
    fake = FakeProcessSupervisor()
    ctrl = Controller(db, process_supervisor=fake)
    other, lease_a, lease_b = _expired_sibling_leases(tmp_path, ctrl)
    fake.terminate_lease(lease_a)
    fake.terminate_lease(lease_b)
    fresh = FakeProcessSupervisor()  # a new instance has spawned and verified nothing
    reopened = Controller(db, process_supervisor=fresh)
    with pytest.raises(ControllerError) as held:
        reopened.acquire_lease("other", "M1", worker_id="w", run_id="r3",
                               expected_revision=other["revision"], idempotency_key="after-restart")
    assert held.value.code == "worktree_writer_unverified"
    assert fresh.attest_calls and fresh.terminate_calls == []
    assert "previous worker may still write" in reopened.get_feature("other")["worktree_hold"]


@pytest.mark.parametrize("kwargs", [{}, {"process_supervisor": FakeProcessSupervisor()}])
def test_default_and_process_supervisor_only_controllers_still_refuse_verification(tmp_path, kwargs):
    ctrl = Controller(tmp_path / "controller.db", **kwargs)
    state = ready(ctrl, "a", tmp_path)
    with pytest.raises(ControllerError) as denied:
        ctrl.run_independent_milestone_verification("a", "M1", command_argv=[sys.executable, "-c", "pass"],
                                                  case_ids=["case;one"], layer="unit", environment="test",
                                                  expected_revision=state["revision"], idempotency_key="verify")
    assert denied.value.code == "verification_supervision_unsupported"


def test_simulation_only_supervisor_is_private_to_native_adapter():
    from pathlib import Path
    import agentic_pipeline

    src = Path(agentic_pipeline.__file__).resolve().parent
    name = "_Simulation" + "Only" + "Supervisor"
    users = []
    for path in src.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if name in text:
            users.append(path.name)
    assert users == ["native_adapter.py"]


def test_controller_wraps_a_process_supervisor_in_the_attestation_adapter(tmp_path):
    from agentic_pipeline.controller import ProcessSupervisorAttestation

    fake = FakeProcessSupervisor()
    ctrl = Controller(tmp_path / "controller.db", process_supervisor=fake)
    assert isinstance(ctrl.supervisor, ProcessSupervisorAttestation)
    assert ctrl.supervisor._ps is fake
    assert ctrl.process_supervisor is fake


def test_explicit_supervisor_is_not_replaced_by_the_process_supervisor_wrapper(tmp_path):
    declining = DecliningSupervisor()
    ctrl = Controller(tmp_path / "controller.db", process_supervisor=FakeProcessSupervisor(), supervisor=declining)
    assert ctrl.supervisor is declining


def test_process_attestation_is_repeatable_and_has_no_side_effects(tmp_path):
    from agentic_pipeline.controller import ProcessSupervisorAttestation

    fake = FakeProcessSupervisor()
    fake.terminated.add("done")
    attestation = ProcessSupervisorAttestation(fake)
    before = (set(fake.terminated), list(fake.terminate_calls))
    first = [attestation.attests_writers_terminated("/w", lease) for lease in ("done", "unknown")]
    second = [attestation.attests_writers_terminated("/w", lease) for lease in ("done", "unknown")]
    assert first == second == [True, False]
    assert (set(fake.terminated), list(fake.terminate_calls)) == before
    for _ in range(2):
        assert attestation.attests_verifier_isolation("a", "M1") is False
        assert attestation.attests_supervised_dispatch("a") is False


def test_attestation_queries_do_not_change_controller_state(tmp_path):
    fake = FakeProcessSupervisor()
    ctrl = Controller(tmp_path / "controller.db", process_supervisor=fake)
    other, lease_a, lease_b = _expired_sibling_leases(tmp_path, ctrl)

    def snapshot():
        with ctrl._connect() as conn:
            return [tuple(r) for r in conn.execute("SELECT lease_id, status FROM leases ORDER BY lease_id")]

    before = snapshot()
    for _ in range(2):
        with pytest.raises(ControllerError) as held:
            ctrl.acquire_lease("other", "M1", worker_id="w", run_id="r3", expected_revision=other["revision"],
                               idempotency_key="probe")
        assert held.value.code == "worktree_writer_unverified"
    assert snapshot() == before
    assert fake.terminate_calls == []


def test_non_attesting_supervisor_is_refused_for_dispatch(tmp_path):
    supervisor = DecliningSupervisor()
    ctrl = Controller(tmp_path / "controller.db", supervisor=supervisor)
    ready(ctrl, "a", tmp_path)
    supervisor.asked.clear()
    with pytest.raises(ControllerError) as dispatch:
        ctrl._require_outbox_supervision("a")
    assert dispatch.value.code == "outbox_supervision_unsupported"
    assert supervisor.asked == [("dispatch", "a")]


def test_simulation_only_supervisor_is_not_importable_from_public_modules():
    import agentic_pipeline.controller as controller_module
    import agentic_pipeline.native_adapter as adapter

    name = "_Simulation" + "Only" + "Supervisor"
    assert not hasattr(controller_module, name)
    assert name not in getattr(adapter, "__all__", [])


def test_production_controller_has_no_supervisor_by_default(tmp_path):
    ctrl = Controller(tmp_path / "controller.db")
    assert ctrl.supervisor is None and ctrl.process_supervisor is None


class TruthyNonBoolSupervisor:
    """Answers with truthy values that are not ``True``; none of them may count as attestation."""

    def attests_writers_terminated(self, worktree, lease_id):
        return "yes"

    def attests_verifier_isolation(self, feature_id, milestone_id):
        return 1

    def attests_supervised_dispatch(self, feature_id):
        return "yes"


def test_truthy_non_bool_never_attests_writer_termination(tmp_path):
    ctrl = Controller(tmp_path / "controller.db", supervisor=TruthyNonBoolSupervisor())
    other, _lease_a, _lease_b = _expired_sibling_leases(tmp_path, ctrl)
    with pytest.raises(ControllerError) as held:
        ctrl.acquire_lease("other", "M1", worker_id="w", run_id="r3", expected_revision=other["revision"],
                           idempotency_key="truthy")
    assert held.value.code == "worktree_writer_unverified"


def test_truthy_non_bool_never_attests_verifier_isolation(tmp_path, monkeypatch):
    ctrl = Controller(tmp_path / "controller.db", supervisor=TruthyNonBoolSupervisor())
    state = ready(ctrl, "a", tmp_path)
    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: pytest.fail("verification must not launch"))
    with pytest.raises(ControllerError) as denied:
        ctrl.run_independent_milestone_verification("a", "M1", command_argv=[sys.executable, "-c", "pass"],
                                                  case_ids=["case;one"], layer="unit", environment="test",
                                                  expected_revision=state["revision"], idempotency_key="verify")
    assert denied.value.code == "verification_supervision_unsupported"
    assert "not yet supported" in board_feature(ctrl.get_feature("a"), ctrl)["verification_unavailable_reason"]


def test_truthy_non_bool_never_attests_supervised_dispatch(tmp_path):
    ctrl = Controller(tmp_path / "controller.db", supervisor=TruthyNonBoolSupervisor())
    ready(ctrl, "a", tmp_path)
    with pytest.raises(ControllerError) as dispatch:
        ctrl._require_outbox_supervision("a")
    assert dispatch.value.code == "outbox_supervision_unsupported"


def test_active_lease_on_legacy_history_cannot_submit_worker_transitions(tmp_path):
    # #168 bypass: a lease that was ACTIVE before the history marker existed must
    # not keep acting as a trusted writer once the database history is unknown.
    ctrl = Controller(tmp_path / "controller.db")
    state = ready(ctrl, "old", tmp_path)
    lease = ctrl.acquire_lease("old", "M1", worker_id="worker", run_id="run", expected_revision=state["revision"], idempotency_key="lease")
    lease_id = lease["lease"]["lease_id"]
    with ctrl._connect() as conn:
        conn.execute("UPDATE controller_verifier_history SET initialized_without_legacy_schema = 0")
    revision = ctrl.get_feature("old")["revision"]
    operations = [
        lambda: ctrl.record_checkpoint("old", "M1", lease_id=lease_id, head_sha="a" * 40, changed_paths=[], tests_run=[],
                                       open_criteria=[], owned_resources=[], next_command=[],
                                       expected_revision=revision, idempotency_key="cp"),
        lambda: ctrl.request_milestone_verification("old", "M1", lease_id=lease_id, head_sha="a" * 40, summary="done",
                                                   expected_revision=revision, idempotency_key="done"),
        lambda: ctrl.register_owned_resource("old", "M1", lease_id=lease_id, resource_type="process", resource_id="1"),
    ]
    for operation in operations:
        with pytest.raises(ControllerError) as denied:
            operation()
        assert denied.value.code == "worktree_history_unknown"
