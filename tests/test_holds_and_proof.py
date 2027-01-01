"""#826 part 1 at the controller and supervisor: spawn refusal, the take of a lease, token and verifier proof."""
from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
import time

import pytest

from agentic_pipeline import process_supervisor as ps
from agentic_pipeline.controller import Controller, ControllerError
from test_stranded_hold_release import _meta, _stop, _stranded, _worker
from test_takeover_lease import Rig, _lease_again

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs /proc and the supervisor")
SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]


@pytest.fixture
def rig(tmp_path):
    made = Rig(tmp_path)
    yield made
    made.close()


def _spawn(ctl, lease):
    return ctl.spawn_supervised_process("first", "M1", lease_id=lease, argv=SLEEPER)


# -- item 1: never a second worker under a lease -----------------------------------------------------------

@pytest.mark.parametrize("point", ["recorded", "intent", "unobserved"])
def test_a_second_supervisor_starts_nothing_under_a_lease_that_may_have_a_worker(rig, point):
    lease, _, _ = rig.hold("ordinary", point)
    with ps.ProcessSupervisor() as supervisor:
        ctl = Controller(rig.db, process_supervisor=supervisor)
        before = rig.rows("SELECT intent_id FROM spawn_intents")
        with pytest.raises(ControllerError) as refused:
            _spawn(ctl, lease)
        assert refused.value.code == "lease_worker_may_run" and refused.value.category == "INFRA_WAIT"
        assert lease in refused.value.required_action
        assert "Operating worktree holds" in refused.value.required_action
        assert rig.rows("SELECT intent_id FROM spawn_intents") == before
        assert supervisor.roots(lease) == []


def test_the_supervisor_that_started_the_worker_may_start_another(rig):
    supervisor = ps.ProcessSupervisor()
    try:
        ctl = Controller(rig.db, process_supervisor=supervisor)
        lease = _lease_again(ctl, "live")
        first, second = _spawn(ctl, lease), _spawn(ctl, lease)
        assert first["resource_id"] != second["resource_id"]
        rig.workers += [first["metadata"]["pid"], second["metadata"]["pid"]]
    finally:
        supervisor.terminate_lease(lease)
        supervisor.close()


# -- item 2: a belt's lease with nothing started under it --------------------------------------------------

def _take(ctl, key="k", **extra):
    return ctl.acquire_lease("first", "M1", worker_id="w", run_id="r", idempotency_key=key,
                             expected_revision=ctl.get_feature("first")["revision"], **extra)["lease"]["lease_id"]


def _taken_by_a_dead_run(rig) -> str:
    code = ("import sys\nfrom agentic_pipeline.controller import Controller\nc = Controller(sys.argv[1])\n"
            "print(c.acquire_lease('first', 'M1', worker_id='w', run_id='r', idempotency_key='k', "
            "supervised_starts=True, expected_revision=c.get_feature('first')['revision'])['lease']['lease_id'])\n")
    done = subprocess.run([sys.executable, "-c", code, str(rig.db)], capture_output=True, text=True, timeout=60,
                          check=True)
    return done.stdout.strip()


def test_a_lease_for_supervised_starts_of_a_dead_run_is_released(rig):
    lease = _taken_by_a_dead_run(rig)
    ctl, released, notes = rig.release()
    assert released == [lease], notes
    assert not rig.held(ctl)


def test_a_lease_for_supervised_starts_is_kept_while_its_run_lives(rig):
    ctl = rig.controller()
    lease = _take(ctl, supervised_starts=True)
    _, released, notes = rig.release()
    assert released == [] and lease in notes and "is not proven to have ended" in notes, notes
    assert rig.held(ctl)
    assert ctl.expire_leases(now_epoch=time.time() + 10**6)
    assert not rig.held(ctl)


def test_the_new_flag_is_no_part_of_the_idempotency_payload(rig):
    ctl = rig.controller()
    first = _take(ctl, "same")
    assert _take(ctl, "same", supervised_starts=True) == first
    assert rig.rows("SELECT * FROM takeover_leases") == []


# -- item 6: a process that carries the lease's token -------------------------------------------------------

def _carrier(token: str) -> subprocess.Popen:
    return subprocess.Popen(SLEEPER, start_new_session=True, env={**os.environ, ps.TOKEN_ENV: token})


@pytest.mark.parametrize("status", ["ACTIVE", "EXPIRED"])
def test_a_detached_process_with_the_leases_token_keeps_the_hold(tmp_path, status):
    child, info = _worker()
    _stop(child)
    ctrl, _, lease = _stranded(tmp_path, _meta(info), status)
    detached = _carrier(f"sup-dead:{lease}:0f")
    try:
        assert ctrl.release_stranded_worker_holds("other", actor="belt") == []
        (note,) = ctrl.stranded_hold_notes
        assert lease in note and f"pid {detached.pid}" in note and "supervision token" in note, note
        assert "the hold clears after that process ended" in note, note
    finally:
        _stop(detached)
    assert [r["lease_id"] for r in ctrl.release_stranded_worker_holds("other", actor="belt")] == [lease]


def test_the_token_of_another_lease_keeps_nothing(tmp_path):
    child, info = _worker()
    _stop(child)
    ctrl, _, lease = _stranded(tmp_path, _meta(info))
    unrelated = _carrier(f"sup-dead:{lease}-other:0f")
    try:
        assert [r["lease_id"] for r in ctrl.release_stranded_worker_holds("other", actor="belt")] == [lease]
    finally:
        _stop(unrelated)


# -- item 7: what the refusal says --------------------------------------------------------------------------

def test_the_unverified_writer_refusal_names_the_lease_and_the_procedure(tmp_path):
    child, info = _worker()
    _stop(child)
    ctrl, other, lease = _stranded(tmp_path, _meta(info), "EXPIRED")
    with pytest.raises(ControllerError) as refused:
        ctrl.acquire_lease("other", "M1", worker_id="w", run_id="r2", idempotency_key="x",
                           expected_revision=ctrl.get_feature("other")["revision"])
    text = refused.value.required_action
    assert refused.value.code == "worktree_writer_unverified"
    assert lease in text and "'Operating worktree holds' in docs/portable-lifecycle-contract.md" in text
    assert "proof that it ended" in text


# -- item 5: run_isolated when on_spawn raises --------------------------------------------------------------

DETACHES = ("import os, subprocess, sys, time\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)\n"
            "open(sys.argv[1] + '.tmp', 'w').write(str(p.pid)); os.replace(sys.argv[1] + '.tmp', sys.argv[1])\n"
            "time.sleep(60)\n")


@pytest.mark.parametrize("survivor", [True, False], ids=["survivor", "no-survivor"])
def test_a_failed_identity_write_keeps_the_row_only_while_something_survived(tmp_path, monkeypatch, survivor):
    pid_file = tmp_path / "escapee.pid"
    db = tmp_path / "controller.db"
    with ps.ProcessSupervisor() as supervisor:
        ctl = Controller(db, process_supervisor=supervisor)
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TRIGGER full BEFORE UPDATE ON verification_runs BEGIN SELECT RAISE(ABORT, 'full'); END")
        real = supervisor.run_isolated

        def run_isolated(argv, *, on_spawn, **kw):
            def late(identity):
                deadline = time.monotonic() + 30
                while not pid_file.exists():
                    assert time.monotonic() < deadline
                    time.sleep(0.02)
                on_spawn(identity)
            return real(argv, on_spawn=late, **kw)

        monkeypatch.setattr(supervisor, "run_isolated", run_isolated)
        if survivor:  # the escapee cannot be signalled, so it survives the kill
            monkeypatch.setattr(supervisor, "_signal_identity", lambda ident, sig: False)
        try:
            with pytest.raises(RuntimeError if survivor else sqlite3.DatabaseError):
                ctl._run_recorded_verifier(("vres-r", "first", "M1", str(tmp_path)),
                                           [sys.executable, "-c", DETACHES, str(pid_file)], env=dict(os.environ))
            with sqlite3.connect(db) as conn:
                assert conn.execute("SELECT COUNT(*) FROM verification_runs").fetchone()[0] == (1 if survivor else 0)
        finally:
            if pid_file.exists():
                try:
                    os.kill(int(pid_file.read_text()), signal.SIGKILL)
                except ProcessLookupError:
                    pass


def test_the_callbacks_exception_is_kept_as_the_cause_of_a_survivor(tmp_path, monkeypatch):
    with ps.ProcessSupervisor() as supervisor:
        monkeypatch.setattr(supervisor, "_kill_group", lambda pgid, keep=None: [pgid])

        def boom(identity):
            raise ValueError("no record")

        with pytest.raises(RuntimeError, match="survived") as caught:
            supervisor.run_isolated(SLEEPER, cwd=tmp_path, env=dict(os.environ), timeout=5, on_spawn=boom)
        assert isinstance(caught.value.__cause__, ValueError)
