"""#735: a worktree hold left by an earlier belt process is released only when the recorded worker provably ended.

The fake worker is a real child process of the test; its recorded identity is the one the supervisor stores
(pid, start time = field 22 of /proc/<pid>/stat, sid, pgid) under another supervisor instance.
"""
from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time

import pytest

from agentic_pipeline import process_supervisor as ps
from agentic_pipeline.controller import Controller, ControllerError
from test_worktree_quarantine import ready

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs /proc")
SLEEPER = [sys.executable, "-c", "import time; time.sleep(30)"]


class _NewSupervisor:
    """This belt's supervisor: a fresh instance that spawned and verified nothing."""
    instance_id = "sup-new"

    def terminate_lease(self, lease_id):
        pass

    def attests_writers_terminated(self, lease_id):
        return False

    def owns(self, lease_id, handle_id):
        return False

    def outcomes(self, lease_id):
        return []


def _worker(**popen):
    child = subprocess.Popen(SLEEPER, **({"start_new_session": True} | popen))
    deadline = time.monotonic() + 10
    while ps.read_proc(child.pid) is None and time.monotonic() < deadline:
        time.sleep(0.01)
    return child, ps.read_proc(child.pid)


def _stop(child):
    child.kill()
    child.wait(timeout=10)


def _dead_belt():
    """Recorded identity of a belt process that has ended (a real child, started and killed)."""
    child, info = _worker()
    _stop(child)
    return {"belt_pid": info.pid, "belt_start_time": info.start_time, "belt_boot_id": ps.read_boot_id()}


def _meta(info, **over):
    meta = {"supervised": True, "supervisor_instance": "sup-dead", "pid": info.pid, "pgid": info.pgid,
            "sid": info.sid, "start_time": info.start_time, **_dead_belt()}
    meta.update(over)
    return meta


def _stranded(tmp_path, meta, status="ACTIVE"):
    """A feature whose lease holds a recorded supervised root of a dead supervisor, and an overlapping feature."""
    db = tmp_path / "controller.db"
    ctrl = Controller(db, process_supervisor=_NewSupervisor())
    parent = tmp_path / "repo"
    (parent / "a").mkdir(parents=True)
    first = ready(ctrl, "first", parent / "a")
    other = ready(ctrl, "other", parent)
    lease = ctrl.acquire_lease("first", "M1", worker_id="w", run_id="r1", expected_revision=first["revision"],
                               idempotency_key="lease-first")["lease"]["lease_id"]
    with sqlite3.connect(db) as conn:
        conn.execute("INSERT INTO owned_resources (resource_key, lease_id, feature_id, milestone_id, resource_type, "
                     "resource_id, metadata_json, status, created_at) VALUES (?, ?, 'first', 'M1', 'process', ?, ?, "
                     "'ACTIVE', ?)", (f"{lease}:process:h1", lease, "h1", json.dumps(meta, sort_keys=True), time.time()))
        if status != "ACTIVE":
            conn.execute("UPDATE leases SET status = ? WHERE lease_id = ?", (status, lease))
    return ctrl, other, lease


def _acquire(ctrl, other, key):
    return ctrl.acquire_lease("other", "M1", worker_id="w", run_id="r2",
                              expected_revision=ctrl.get_feature("other")["revision"], idempotency_key=key)


def _events(ctrl, lease):
    with ctrl._connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM journal_events WHERE lease_id = ? AND event_type = 'RUN_EXITED_WITHOUT_TERMINAL'", (lease,))]  # g0:allow:secrets journal event name, not a credential


@pytest.mark.parametrize("status", ["ACTIVE", "EXPIRED"])
def test_a_hold_whose_worker_ended_is_released_and_the_run_proceeds(tmp_path, status):
    child, info = _worker()
    _stop(child)
    ctrl, other, lease = _stranded(tmp_path, _meta(info), status)
    with pytest.raises(ControllerError) as held:
        _acquire(ctrl, other, "before")
    assert held.value.code in {"worktree_lease_busy", "worktree_writer_unverified"}
    released = ctrl.release_stranded_worker_holds("other", actor="belt")
    assert [r["lease_id"] for r in released] == [lease]
    assert _acquire(ctrl, other, "after")["lease"]["lease_id"]  # proceeds as a fresh attempt
    (event,) = _events(ctrl, lease)
    details = json.loads(event["details_json"])
    assert details["actor"] == "belt" and details["lease_status_before"] == status
    (worker,) = details["workers"]
    assert {k: worker[k] for k in ("pid", "start_time", "how", "resource_id")} == {
        "pid": info.pid, "start_time": info.start_time, "how": "no_such_pid", "resource_id": "h1"}
    assert worker["belt"]["how"] in {"no_such_pid", "start_time_differs"}
    assert ctrl.release_stranded_worker_holds("other", actor="belt") == []  # idempotent
    assert ctrl.verify_journal_replay("first")


def test_a_hold_whose_worker_is_still_alive_is_kept(tmp_path):
    child, info = _worker()
    try:
        ctrl, other, lease = _stranded(tmp_path, _meta(info))
        assert ctrl.release_stranded_worker_holds("other", actor="belt") == []
        with pytest.raises(ControllerError) as held:
            _acquire(ctrl, other, "still-held")
        assert held.value.code in {"worktree_lease_busy", "worktree_writer_unverified"}
        assert _events(ctrl, lease) == []
    finally:
        _stop(child)


def test_a_reused_pid_is_proof_only_when_the_start_time_differs(tmp_path):
    child, info = _worker()
    try:
        far = 4_000_000_000  # no live session or process group
        meta = _meta(info, start_time=info.start_time + 1, sid=far, pgid=far)
        ctrl, other, lease = _stranded(tmp_path, meta)
        (rel,) = ctrl.release_stranded_worker_holds("other", actor="belt")
        assert rel["workers"][0]["how"] == "start_time_differs"
        assert _acquire(ctrl, other, "after")["lease"]["lease_id"]
    finally:
        _stop(child)


@pytest.mark.parametrize("drop", ["start_time", "pid", "sid", "pgid"])
def test_a_missing_token_keeps_the_hold_even_for_a_dead_pid(tmp_path, drop):
    child, info = _worker()
    _stop(child)
    meta = _meta(info)
    del meta[drop]
    ctrl, other, lease = _stranded(tmp_path, meta)
    assert ctrl.release_stranded_worker_holds("other", actor="belt") == []
    with pytest.raises(ControllerError):
        _acquire(ctrl, other, "held")


def test_an_unreadable_token_keeps_the_hold(tmp_path):
    child, info = _worker()
    _stop(child)
    ctrl, other, lease = _stranded(tmp_path, _meta(info, start_time="123"))
    assert ctrl.release_stranded_worker_holds("other", actor="belt") == []


def test_a_survivor_in_the_recorded_process_group_keeps_the_hold(tmp_path):
    root, info = _worker(start_new_session=False, process_group=0)
    member = subprocess.Popen(SLEEPER, preexec_fn=lambda: os.setpgid(0, root.pid))
    try:
        deadline = time.monotonic() + 10
        while ps.read_proc(member.pid) is None or ps.read_proc(member.pid).pgid != root.pid:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        _stop(root)
        ctrl, other, lease = _stranded(tmp_path, _meta(info))
        assert ctrl.release_stranded_worker_holds("other", actor="belt") == []
    finally:
        _stop(member)


def test_worker_ended_but_the_owning_belt_still_alive_keeps_the_hold(tmp_path):
    child, info = _worker()
    _stop(child)
    belt, binfo = _worker()  # the earlier belt process, still running
    try:
        meta = _meta(info, belt_pid=binfo.pid, belt_start_time=binfo.start_time)
        ctrl, other, lease = _stranded(tmp_path, meta)
        assert ctrl.release_stranded_worker_holds("other", actor="belt") == []
        with pytest.raises(ControllerError):
            _acquire(ctrl, other, "held")
        assert _events(ctrl, lease) == []
    finally:
        _stop(belt)


def test_a_belt_pid_reused_by_another_process_counts_as_ended(tmp_path):
    child, info = _worker()
    _stop(child)
    belt, binfo = _worker()
    try:
        meta = _meta(info, belt_pid=binfo.pid, belt_start_time=binfo.start_time + 1)
        ctrl, other, lease = _stranded(tmp_path, meta)
        (rel,) = ctrl.release_stranded_worker_holds("other", actor="belt")
        assert rel["workers"][0]["belt"]["how"] == "start_time_differs"
    finally:
        _stop(belt)


def test_a_different_boot_id_proves_the_belt_ended_even_if_its_pid_is_alive(tmp_path):
    child, info = _worker()
    _stop(child)
    belt, binfo = _worker()
    try:
        meta = _meta(info, belt_pid=binfo.pid, belt_start_time=binfo.start_time, belt_boot_id="some-older-boot")
        ctrl, other, lease = _stranded(tmp_path, meta)
        (rel,) = ctrl.release_stranded_worker_holds("other", actor="belt")
        assert rel["workers"][0]["belt"]["how"] == "boot_id_differs"
    finally:
        _stop(belt)


@pytest.mark.parametrize("drop", ["belt_pid", "belt_start_time"])
def test_missing_belt_data_keeps_the_hold(tmp_path, drop):
    """Old rows carry no belt identity: nothing proves the belt gone, so the hold is kept."""
    child, info = _worker()
    _stop(child)
    meta = _meta(info)
    del meta[drop]
    ctrl, other, lease = _stranded(tmp_path, meta)
    assert ctrl.release_stranded_worker_holds("other", actor="belt") == []
    with pytest.raises(ControllerError):
        _acquire(ctrl, other, "held")


def test_malformed_metadata_keeps_the_hold_and_names_the_row(tmp_path):
    child, info = _worker()
    _stop(child)
    ctrl, other, lease = _stranded(tmp_path, _meta(info))
    with sqlite3.connect(tmp_path / "controller.db") as conn:
        conn.execute("UPDATE owned_resources SET metadata_json = '{not json'")
    assert ctrl.release_stranded_worker_holds("other", actor="belt") == []
    (note,) = ctrl.stranded_hold_notes
    assert f"{lease}:process:h1" in note and "hold is kept" in note
    with pytest.raises(ControllerError):
        _acquire(ctrl, other, "held")


def test_a_spawned_root_records_the_belt_identity(tmp_path):
    sup = ps.ProcessSupervisor()
    if not sup.available:
        pytest.skip("process supervision unavailable")
    root = sup.spawn("lease-x", SLEEPER, cwd=str(tmp_path))
    try:
        meta = root.metadata()
        me = ps.read_proc(os.getpid())
        assert (meta["belt_pid"], meta["belt_start_time"]) == (os.getpid(), me.start_time)
        assert ps.prove_belt_ended(meta) is None  # this very process is alive
    finally:
        root.popen.kill()
        root.popen.wait(timeout=10)


def test_a_root_of_this_supervisor_instance_is_left_to_the_ordinary_release(tmp_path):
    child, info = _worker()
    _stop(child)
    ctrl, other, lease = _stranded(tmp_path, _meta(info, supervisor_instance="sup-new"))
    assert ctrl.release_stranded_worker_holds("other", actor="belt") == []


def test_without_proof_capability_nothing_is_proven(monkeypatch):
    monkeypatch.setattr(sys, "platform", "win32")
    assert ps.prove_root_ended({"pid": 999999, "start_time": 1, "sid": 1, "pgid": 1}) is None
    monkeypatch.undo()
    assert ps.prove_root_ended({"pid": 999999, "start_time": 1, "sid": 1, "pgid": 1}, snapshot=lambda: {}) is None
