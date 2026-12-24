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
        sup.close()  # else this process stays a subreaper, and later tests' orphans stay its zombies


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


# -- #817: an ended lease whose supervised roots are already CLEANED (the record of live run 4) ----------

ENDED = ["EXPIRED", "FENCED", "RELEASED"]


def _verified(meta, **over):
    """``meta`` as the earlier run left it: CLEANED by its own supervisor after the worker ended normally."""
    termination = {"outcome": "terminated_verified", "exit_code": 0, "root_status": "exited_before_recovery",
                   "supervisor_instance": meta["supervisor_instance"], "surviving_pids": [], "unattributed_pids": []}
    termination.update(over)
    return {**meta, "termination": termination}


def _cleaned(tmp_path, meta, status="RELEASED"):
    ctrl, other, lease = _stranded(tmp_path, meta, status)
    with sqlite3.connect(tmp_path / "controller.db") as conn:
        conn.execute("UPDATE owned_resources SET status = 'CLEANED', cleaned_at = 1.0")
    return ctrl, other, lease


def _add_root(tmp_path, lease, meta, status):
    with sqlite3.connect(tmp_path / "controller.db") as conn:
        conn.execute("INSERT INTO owned_resources (resource_key, lease_id, feature_id, milestone_id, resource_type, "
                     "resource_id, metadata_json, status, created_at) VALUES (?, ?, 'first', 'M1', 'process', 'h2', ?, "
                     "?, ?)", (f"{lease}:process:h2", lease, json.dumps(meta, sort_keys=True), status, time.time()))


def _rows(tmp_path):
    with sqlite3.connect(tmp_path / "controller.db") as conn:
        return conn.execute("SELECT resource_id, status, cleaned_at, metadata_json FROM owned_resources "
                            "ORDER BY resource_id").fetchall()


def _assert_kept(ctrl, other, lease, tmp_path, why):
    before = _rows(tmp_path)
    assert ctrl.release_stranded_worker_holds("other", actor="belt") == []
    (note,) = ctrl.stranded_hold_notes
    assert lease in note and "hold is kept" in note and why in note, note
    assert _rows(tmp_path) == before and _events(ctrl, lease) == []
    with pytest.raises(ControllerError) as held:
        _acquire(ctrl, other, "held")
    assert held.value.code in {"worktree_lease_busy", "worktree_writer_unverified"}
    assert "not yet supported" not in held.value.required_action


@pytest.mark.parametrize("status", ENDED)
def test_an_ended_lease_with_a_cleaned_root_is_released_on_proof(tmp_path, status):
    child, info = _worker()
    _stop(child)
    meta = _verified(_meta(info))
    ctrl, other, lease = _cleaned(tmp_path, meta, status)
    with pytest.raises(ControllerError) as held:
        _acquire(ctrl, other, "before")  # the recorded outcome alone releases nothing
    assert held.value.code == "worktree_writer_unverified"
    assert "not yet supported" not in held.value.required_action and lease in held.value.required_action
    (released,) = ctrl.release_stranded_worker_holds("other", actor="belt")
    assert released["lease_id"] == lease and ctrl.stranded_hold_notes == []
    assert _acquire(ctrl, other, "after")["lease"]["lease_id"]
    ((_, row_status, cleaned_at, text),) = _rows(tmp_path)
    stored = json.loads(text)
    assert (row_status, cleaned_at) == ("CLEANED", 1.0)
    assert stored["termination"] == meta["termination"]  # the original record stays
    assert stored["stranded_release"]["outcome"] == "foreign_proven_ended"
    assert stored["stranded_release"]["proof"]["how"] == "no_such_pid"
    (event,) = _events(ctrl, lease)
    details = json.loads(event["details_json"])
    assert details["lease_status_before"] == status and details["workers"][0]["pid"] == info.pid
    assert ctrl.release_stranded_worker_holds("other", actor="belt") == []  # idempotent
    assert len(_events(ctrl, lease)) == 1 and ctrl.verify_journal_replay("first")


def test_a_cleaned_root_whose_worker_is_alive_keeps_the_hold(tmp_path):
    child, info = _worker()
    try:
        ctrl, other, lease = _cleaned(tmp_path, _verified(_meta(info)))
        _assert_kept(ctrl, other, lease, tmp_path, f"worker pid {info.pid} is still running")
    finally:
        _stop(child)


def test_a_cleaned_root_whose_earlier_run_is_alive_keeps_the_hold(tmp_path):
    child, info = _worker()
    _stop(child)
    belt, binfo = _worker()
    try:
        meta = _verified(_meta(info, belt_pid=binfo.pid, belt_start_time=binfo.start_time))
        ctrl, other, lease = _cleaned(tmp_path, meta)
        _assert_kept(ctrl, other, lease, tmp_path, f"earlier apipe run (pid {binfo.pid}) is still running")
    finally:
        _stop(belt)


def test_a_cleaned_root_with_a_survivor_in_its_group_keeps_the_hold(tmp_path):
    root, info = _worker(start_new_session=False, process_group=0)
    member = subprocess.Popen(SLEEPER, preexec_fn=lambda: os.setpgid(0, root.pid))
    try:
        deadline = time.monotonic() + 10
        while ps.read_proc(member.pid) is None or ps.read_proc(member.pid).pgid != root.pid:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        _stop(root)
        ctrl, other, lease = _cleaned(tmp_path, _verified(_meta(info)))
        _assert_kept(ctrl, other, lease, tmp_path, "session or process group")
    finally:
        _stop(member)


@pytest.mark.parametrize("drop", ["pid", "start_time", "sid", "pgid", "belt_pid", "belt_start_time",
                                  "supervisor_instance", "termination"])
def test_a_cleaned_root_with_missing_data_keeps_the_hold(tmp_path, drop):
    child, info = _worker()
    _stop(child)
    meta = _verified(_meta(info))
    del meta[drop]
    ctrl, other, lease = _cleaned(tmp_path, meta)
    _assert_kept(ctrl, other, lease, tmp_path, "incomplete record")


@pytest.mark.parametrize("over", [{"outcome": "termination_unverified"}, {"outcome": None},
                                  {"supervisor_instance": "sup-other"}, {"surviving_pids": [1]},
                                  {"unattributed_pids": [1]}, {"surviving_pids": None}])
def test_any_other_recorded_termination_keeps_the_hold(tmp_path, over):
    child, info = _worker()
    _stop(child)
    ctrl, other, lease = _cleaned(tmp_path, _verified(_meta(info), **over))
    _assert_kept(ctrl, other, lease, tmp_path, "incomplete record")


@pytest.mark.parametrize("termination", ["terminated_verified", ["x"], None])
def test_a_malformed_termination_keeps_the_hold(tmp_path, termination):
    child, info = _worker()
    _stop(child)
    ctrl, other, lease = _cleaned(tmp_path, {**_meta(info), "termination": termination})
    _assert_kept(ctrl, other, lease, tmp_path, "incomplete record")


def test_unreadable_metadata_next_to_a_provable_root_keeps_the_hold(tmp_path):
    child, info = _worker()
    _stop(child)
    ctrl, other, lease = _cleaned(tmp_path, _verified(_meta(info)))
    _add_root(tmp_path, lease, {}, "CLEANED")
    with sqlite3.connect(tmp_path / "controller.db") as conn:
        conn.execute("UPDATE owned_resources SET metadata_json = '{not json' WHERE resource_id = 'h2'")
    _assert_kept(ctrl, other, lease, tmp_path, "incomplete record")


@pytest.mark.parametrize("rows", ["cleaned", "cleaned-and-active"])
def test_an_active_lease_with_a_cleaned_root_keeps_the_hold(tmp_path, rows):
    child, info = _worker()
    _stop(child)
    ctrl, other, lease = _cleaned(tmp_path, _verified(_meta(info)), "ACTIVE")
    if rows == "cleaned-and-active":
        _add_root(tmp_path, lease, _meta(info), "ACTIVE")
    _assert_kept(ctrl, other, lease, tmp_path, "still active")


def test_a_platform_without_proof_keeps_a_cleaned_root_held(tmp_path, monkeypatch):
    child, info = _worker()
    _stop(child)
    ctrl, other, lease = _cleaned(tmp_path, _verified(_meta(info)))
    monkeypatch.setattr(sys, "platform", "darwin")
    assert ctrl.release_stranded_worker_holds("other", actor="belt") == []
    (note,) = ctrl.stranded_hold_notes
    assert lease in note and "Linux" in note


def test_an_ended_lease_without_a_recorded_worker_says_so(tmp_path):
    child, info = _worker()
    _stop(child)
    ctrl, other, lease = _cleaned(tmp_path, _verified(_meta(info)))
    with sqlite3.connect(tmp_path / "controller.db") as conn:
        conn.execute("DELETE FROM owned_resources")
    _assert_kept(ctrl, other, lease, tmp_path, "no supervised worker process is recorded")


@pytest.mark.parametrize("alive", [None, "cleaned", "active"])
@pytest.mark.parametrize("status", ENDED)
def test_an_ended_lease_with_an_active_and_a_cleaned_root_needs_both_proven(tmp_path, status, alive):
    done, dinfo = _worker()
    _stop(done)
    child, info = _worker()
    if alive is None:
        _stop(child)
    try:
        first = info if alive == "cleaned" else dinfo
        second = info if alive == "active" else dinfo
        ctrl, other, lease = _cleaned(tmp_path, _verified(_meta(first)), status)
        _add_root(tmp_path, lease, _meta(second), "ACTIVE")
        if alive:
            _assert_kept(ctrl, other, lease, tmp_path, f"worker pid {info.pid} is still running")
            return
        (released,) = ctrl.release_stranded_worker_holds("other", actor="belt")
        assert {w["resource_id"] for w in released["workers"]} == {"h1", "h2"}
        assert [r[1] for r in _rows(tmp_path)] == ["CLEANED", "CLEANED"]
        assert _acquire(ctrl, other, "after")["lease"]["lease_id"]
    finally:
        if alive:
            _stop(child)


# -- #818 F2: a verification that was never recorded as finished ---------------------------------------


def _interrupted(tmp_path, meta):
    with sqlite3.connect(tmp_path / "controller.db") as conn:
        conn.execute("INSERT INTO verification_runs VALUES ('vres-x', 'first', 'M1', ?, ?)",
                     (str((tmp_path / "repo" / "a").resolve()), json.dumps(meta)))


def _identity(info, **over):
    return {"boot_id": ps.read_boot_id(), "pid": info.pid, "pgid": info.pgid, "sid": info.sid,
            "start_time": info.start_time, **over}


def _runs(ctrl):
    with ctrl._connect() as conn:
        return [json.loads(r["metadata_json"]) for r in conn.execute("SELECT metadata_json FROM verification_runs")]


def _releasable(tmp_path):
    child, info = _worker()
    _stop(child)
    return _cleaned(tmp_path, _verified(_meta(info)))


@pytest.mark.parametrize("identity", ["alive", "not-recorded"])
def test_an_unfinished_verification_keeps_the_hold(tmp_path, identity):
    verifier, info = _worker()
    try:
        ctrl, other, lease = _releasable(tmp_path)
        _interrupted(tmp_path, _identity(info) if identity == "alive" else {"boot_id": ps.read_boot_id()})
        _assert_kept(ctrl, other, lease, tmp_path, "never recorded as finished")
    finally:
        _stop(verifier)


@pytest.mark.parametrize("how", ["ended", "boot-differs", "boot-differs-without-identity"])
def test_an_unfinished_verification_whose_verifier_provably_ended_releases(tmp_path, how):
    verifier, info = _worker()
    try:
        ctrl, other, lease = _releasable(tmp_path)
        if how == "ended":
            _stop(verifier)
            _interrupted(tmp_path, _identity(info))
        elif how == "boot-differs":
            _interrupted(tmp_path, _identity(info, boot_id="some-older-boot"))
        else:
            _interrupted(tmp_path, {"boot_id": "some-older-boot"})
        assert [r["lease_id"] for r in ctrl.release_stranded_worker_holds("other", actor="belt")] == [lease]
        assert _runs(ctrl) == []
        assert _acquire(ctrl, other, "after")["lease"]["lease_id"]
    finally:
        _stop(verifier)


def test_a_hold_released_before_the_interrupted_verification_still_admits_no_writer(tmp_path):
    verifier, info = _worker()
    try:
        ctrl, other, lease = _releasable(tmp_path)
        assert ctrl.release_stranded_worker_holds("other", actor="belt")
        _interrupted(tmp_path, _identity(info))
        for controller in (ctrl, Controller(tmp_path / "controller.db")):  # another controller, same database
            with controller._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                with pytest.raises(ControllerError) as held:
                    controller._require_no_verification_reservation(conn, str((tmp_path / "repo").resolve()))
                conn.execute("ROLLBACK")
        with pytest.raises(ControllerError) as held:
            _acquire(ctrl, other, "held")
        assert held.value.code == "worktree_verification_in_progress" and f"pid {info.pid}" in held.value.required_action
        _stop(verifier)
        assert _acquire(ctrl, other, "after")["lease"]["lease_id"]
    finally:
        _stop(verifier)


def _run(ctrl, tmp_path, code):
    return ctrl._run_recorded_verifier(("vres-r", "first", "M1", str(tmp_path)), [sys.executable, "-c", code],
                                       env=dict(os.environ))


@pytest.fixture(params=["supervised", "unsupervised"])
def verifying(request, tmp_path):
    sup = ps.ProcessSupervisor() if request.param == "supervised" else None
    if sup is not None and not sup.available:
        pytest.skip("process supervision unavailable")
    try:
        yield Controller(tmp_path / "controller.db", process_supervisor=sup)
    finally:
        if sup is not None:
            sup.close()


@pytest.mark.parametrize("code", [0, 7])
def test_a_finished_verification_leaves_no_record(verifying, tmp_path, code):
    returncode, _isolation = _run(verifying, tmp_path, f"raise SystemExit({code})")
    assert returncode == code and _runs(verifying) == []


def test_a_timed_out_verification_leaves_no_record(verifying, tmp_path):
    verifying._verification_timeout = 1
    with pytest.raises(subprocess.TimeoutExpired):
        _run(verifying, tmp_path, "import time; time.sleep(60)")
    assert _runs(verifying) == []


def test_a_verifier_that_never_started_leaves_no_record(verifying, tmp_path):
    with pytest.raises(OSError):
        verifying._run_recorded_verifier(("vres-r", "first", "M1", str(tmp_path)), ["/no/such/verifier"], env={})
    assert _runs(verifying) == []


def test_an_interrupted_verification_keeps_the_verifiers_identity(verifying, tmp_path, monkeypatch):
    def interrupt(pid, timeout):
        raise KeyboardInterrupt

    monkeypatch.setattr(ps.ProcessSupervisor, "_wait_exit", staticmethod(interrupt))
    with pytest.raises(KeyboardInterrupt):
        _run(verifying, tmp_path, "pass")
    (meta,) = _runs(verifying)
    assert meta["boot_id"] == ps.read_boot_id()
    assert all(type(meta[k]) is int for k in ("pid", "start_time", "sid", "pgid"))


def test_an_active_lease_of_this_feature_without_a_recorded_worker_says_so(tmp_path):
    """#818 F3."""
    ctrl = Controller(tmp_path / "controller.db", process_supervisor=_NewSupervisor())
    (tmp_path / "repo").mkdir()
    first = ready(ctrl, "first", tmp_path / "repo")
    lease = ctrl.acquire_lease("first", "M1", worker_id="w", run_id="r1", expected_revision=first["revision"],
                               idempotency_key="lease-first")["lease"]["lease_id"]
    assert ctrl.release_stranded_worker_holds("first", actor="belt") == []
    (note,) = ctrl.stranded_hold_notes
    assert lease in note and "no supervised worker is recorded" in note


def test_the_signed_verdict_stop_says_how_a_hold_is_released(monkeypatch):
    """#818 F4."""
    from agentic_pipeline import belt

    monkeypatch.setattr(belt, "demanding_roots", lambda *a, **k: ["root"])
    stopped = belt.Belt.__new__(belt.Belt)
    stopped.ctl, stopped.fid = object(), "first"
    stopped._stop = lambda reason, mid, summary, needed: needed
    needed = stopped._signature_stop({"head_sha": "a" * 40})
    assert "run apipe run once first" in needed and "no supported way" not in needed
