"""#824: a lease taken over without a worker holds the worktree only while something may have been started.

Real processes: the holder of the lease is a child process of the test with the real ``ProcessSupervisor`` and
``Controller``; it is killed at a crash point or kept alive. The controller that looks at the hold afterwards
never spawns anything.
"""
from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
import threading
import time

import pytest

from agentic_pipeline import process_supervisor as ps
from agentic_pipeline.cli import main as apipe_main
from agentic_pipeline.controller import Controller, ControllerError
from test_stranded_hold_release import _NewSupervisor
from test_worktree_quarantine import ready

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the process supervisor is Linux only")

# argv: db, "takeover" or "ordinary", the point to stop at, "kill" or "wait". The points "fail-exec" and "fail-fork"
# stop after a start that failed; "interrupt", "late-error" and "unobserved" after one that may have left a process.
HOLDER = """
import os, signal, subprocess, sys
from agentic_pipeline import process_supervisor as ps
from agentic_pipeline.controller import Controller

db, kind, point, end = sys.argv[1:]
sup = ps.ProcessSupervisor()
ctl = Controller(db, process_supervisor=sup)
lease = ctl.acquire_lease("first", "M1", worker_id="w", run_id="r1", idempotency_key="lease-first",
                          expected_revision=ctl.get_feature("first")["revision"],
                          **({"takeover": True} if kind == "takeover" else {}))["lease"]["lease_id"]
real = sup.spawn


def stop(pid=0):
    print(lease, pid, flush=True)
    if end == "kill":
        os.kill(os.getpid(), signal.SIGKILL)
    sys.stdin.readline()


def spawn(*a, **k):
    if point == "intent":
        stop()
    proc = real(*a, **k)
    if point == "spawned":
        stop(proc.pid)
    return proc


sup.spawn = spawn


def failing_popen(error, *, after_child):
    real_execute = subprocess.Popen._execute_child

    def execute(popen, *a, **k):
        if after_child:
            real_execute(popen, *a, **k)
            print(popen.pid, file=sys.stderr, flush=True)
        raise error
    subprocess.Popen._execute_child = execute


def failed_start(argv):
    try:
        ctl.spawn_supervised_process("first", "M1", lease_id=lease, argv=argv)
    except BaseException as exc:
        print(type(exc).__name__, file=sys.stderr, flush=True)
    else:
        raise SystemExit("the start did not fail")
    stop()


sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
if point == "lease":
    stop()
elif point == "fail-exec":
    failed_start(["/nonexistent/worker"])
elif point == "fail-fork":
    failing_popen(OSError(12, "Cannot allocate memory"), after_child=False)
    failed_start(sleeper)
elif point == "interrupt":
    failing_popen(KeyboardInterrupt(), after_child=True)
    failed_start(sleeper)
elif point == "late-error":
    failing_popen(OSError(5, "after the child exists"), after_child=True)
    failed_start(sleeper)
elif point == "unobserved":
    ps.read_proc = lambda pid: None
    failed_start(sleeper)
else:
    res = ctl.spawn_supervised_process("first", "M1", lease_id=lease,
                                       argv=[sys.executable, "-c", "import time; time.sleep(60)"])
    stop(res["metadata"]["pid"])
"""


LATER = """
import os, signal, sys
from agentic_pipeline import process_supervisor as ps
from agentic_pipeline.controller import Controller

db, lease = sys.argv[1:]
ctl = Controller(db, process_supervisor=ps.ProcessSupervisor())
res = ctl.spawn_supervised_process("first", "M1", lease_id=lease, stdout_path=db + ".out",
                                   argv=[sys.executable, "-c", "import time; time.sleep(60)"])
print(res["metadata"]["pid"], flush=True)
os.kill(os.getpid(), signal.SIGKILL)
"""


class Rig:
    def __init__(self, tmp_path):
        self.db = tmp_path / "controller.db"
        self.repo = tmp_path / "repo"
        self.repo.mkdir()
        ready(Controller(self.db), "first", self.repo)
        self.holders: list[subprocess.Popen] = []
        self.workers: list[int] = []

    def hold(self, kind, point, end="kill"):
        """Start the holder, wait until it is at ``point``; with ``end="kill"`` it is dead on return."""
        holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(self.db), kind, point, end], text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.holders.append(holder)
        lease, pid = holder.stdout.readline().split()
        if int(pid):
            self.workers.append(int(pid))
        if end == "kill":
            assert holder.wait(timeout=60) == -signal.SIGKILL
        return lease, int(pid), holder

    def start_worker_on(self, lease):
        """A later run starts a worker under the same lease and is killed; the worker is left running."""
        later = subprocess.run([sys.executable, "-c", LATER, str(self.db), lease], capture_output=True, text=True,
                               timeout=60)
        assert later.returncode == -signal.SIGKILL, later.stderr
        self.workers.append(int(later.stdout))
        return int(later.stdout)

    def controller(self):
        return Controller(self.db, process_supervisor=_NewSupervisor())

    def release(self):
        ctl = self.controller()
        released = ctl.release_stranded_worker_holds("first", actor="belt")
        return ctl, [r["lease_id"] for r in released], " ".join(ctl.stranded_hold_notes)

    def held(self, ctl=None) -> bool:
        ctl = ctl or self.controller()
        with ctl._connect() as conn:
            return ctl._worktree_conflict(conn, str(self.repo)) is not None

    def end(self, pid):
        os.kill(pid, signal.SIGKILL)
        deadline = time.monotonic() + 30
        while (info := ps.read_proc(pid)) is not None:
            if info.ppid == os.getpid() and info.defunct:  # an earlier test left this process a subreaper
                os.waitpid(pid, 0)
                continue
            assert time.monotonic() < deadline, f"pid {pid} did not end"
            time.sleep(0.02)

    def rows(self, sql):
        with sqlite3.connect(self.db) as conn:
            return conn.execute(sql).fetchall()

    def close(self):
        for holder in self.holders:
            holder.kill()
            holder.wait(timeout=30)
        for pid in self.workers:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


@pytest.fixture
def rig(tmp_path):
    made = Rig(tmp_path)
    yield made
    made.close()


def _lease_again(ctl, key="again"):
    return ctl.acquire_lease("first", "M1", worker_id="w2", run_id=key, idempotency_key=key,
                             expected_revision=ctl.get_feature("first")["revision"])["lease"]["lease_id"]


def test_the_taken_over_lease_of_a_killed_run_is_released(rig):
    lease, _, _ = rig.hold("takeover", "lease")
    ctl, released, notes = rig.release()
    assert released == [lease], notes
    assert ctl.get_feature("first")["milestones"]["M1"]["state"] == "CHECKPOINTED"
    assert not rig.held()
    assert _lease_again(ctl)


@pytest.mark.parametrize("kind,point", [("ordinary", "lease"), ("ordinary", "intent"), ("takeover", "intent"),
                                        ("ordinary", "spawned"), ("takeover", "spawned")])
def test_a_run_killed_where_a_process_may_have_been_started_keeps_the_hold(rig, kind, point):
    lease, pid, _ = rig.hold(kind, point)
    ctl, released, notes = rig.release()
    assert released == [] and lease in notes and "new worktree" in notes, notes
    assert rig.held(ctl)
    with pytest.raises(ControllerError) as refused:
        _lease_again(ctl)
    assert refused.value.code == "worktree_lease_busy"
    if pid:  # the unrecorded worker ending changes nothing: nothing recorded can show it was the only one
        rig.end(pid)
        assert rig.release()[1] == [] and rig.held()


@pytest.mark.parametrize("point", ["intent", "spawned"])
def test_an_expired_lease_with_a_recorded_start_and_no_process_stays_held(rig, point):
    rig.hold("takeover", point)
    ctl = rig.controller()
    assert ctl.expire_leases(now_epoch=time.time() + 10**6)
    assert rig.release()[1] == [] and rig.held()
    with pytest.raises(ControllerError) as refused:
        _lease_again(ctl)
    assert refused.value.code == "worktree_writer_unverified"


def test_a_live_run_keeps_its_taken_over_lease(rig):
    lease, _, holder = rig.hold("takeover", "lease", end="wait")
    ctl, released, notes = rig.release()
    assert released == [] and "is not proven to have ended" in notes and lease in notes, notes
    assert rig.held(ctl)
    holder.kill()
    holder.wait(timeout=30)
    assert rig.release()[1] == [lease]


def test_a_worker_still_alive_keeps_the_hold_of_a_taken_over_lease(rig):
    lease, pid, _ = rig.hold("takeover", "recorded")
    ctl, released, notes = rig.release()
    assert released == [] and "still running" in notes, notes
    assert rig.held(ctl)
    rig.end(pid)
    assert rig.release()[1] == [lease]


def test_an_ended_taken_over_lease_with_nothing_started_holds_nothing(rig):
    """The hand-over, a checkpoint and an expiry end a lease; with no start recorded nothing is left to hold."""
    rig.hold("takeover", "lease", end="wait")
    ctl = rig.controller()
    assert rig.held(ctl)
    assert ctl.expire_leases(now_epoch=time.time() + 10**6)
    assert not rig.held(ctl)
    assert _lease_again(ctl)


def test_nothing_can_be_started_under_a_released_lease(rig):
    lease, _, _ = rig.hold("takeover", "lease")
    rig.release()
    supervisor = ps.ProcessSupervisor()
    try:
        other = Controller(rig.db, process_supervisor=supervisor)
        with pytest.raises(ControllerError) as refused:
            other.spawn_supervised_process("first", "M1", lease_id=lease, argv=[sys.executable, "-c", "pass"])
        assert refused.value.code == "stale_or_fenced_lease"
        assert rig.rows("SELECT * FROM spawn_intents") == []  # refused before a start: nothing is left recorded
    finally:
        supervisor.close()


def test_a_recorded_start_leaves_no_open_intent(rig):
    rig.hold("takeover", "recorded")
    assert rig.rows("SELECT * FROM spawn_intents") == []


def test_two_controllers_release_one_lease_once(rig):
    lease, _, _ = rig.hold("takeover", "lease")
    controllers = [rig.controller(), rig.controller()]
    barrier, results = threading.Barrier(2), []

    def release(ctl):
        barrier.wait()
        results.extend(r["lease_id"] for r in ctl.release_stranded_worker_holds("first", actor="belt"))

    threads = [threading.Thread(target=release, args=(c,)) for c in controllers]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [lease]


@pytest.mark.parametrize("ended", [False, True], ids=["still-active", "expired"])
def test_a_database_written_before_the_change_keeps_its_hold(rig, ended):
    lease, _, _ = rig.hold("takeover", "lease")
    if ended:
        rig.controller().expire_leases(now_epoch=time.time() + 10**6)
    with sqlite3.connect(rig.db) as conn:  # main has neither table
        conn.execute("DROP TABLE takeover_leases")  # db-guard:allow:db-name-guard #824 per-test database in tmp_path
        conn.execute("DROP TABLE spawn_intents")  # db-guard:allow:db-name-guard #824 per-test database in tmp_path
    ctl, released, notes = rig.release()
    assert released == [] and lease in notes and "new worktree" in notes, notes
    assert rig.held(ctl)


@pytest.mark.parametrize("kind", ["ordinary", "takeover"])
@pytest.mark.parametrize("point", ["fail-exec", "fail-fork"])
def test_a_failed_start_does_not_hold_the_lease_once_a_later_worker_ended(rig, kind, point):
    """F1 of #825: the start fails, the run is killed before it saves that; the next run works under the same lease."""
    lease, _, _ = rig.hold(kind, point)
    assert rig.rows("SELECT * FROM spawn_intents") == []
    pid = rig.start_worker_on(lease)
    ctl, released, notes = rig.release()
    assert released == [] and "still running" in notes, notes
    assert rig.held(ctl)
    rig.end(pid)
    ctl, released, notes = rig.release()
    assert released == [lease], notes
    assert not rig.held(ctl)


def test_one_failed_start_under_a_taken_over_lease_leaves_nothing_to_hold(rig):
    lease, _, _ = rig.hold("takeover", "fail-exec")
    ctl, released, notes = rig.release()
    assert released == [lease], notes
    assert not rig.held(ctl)


@pytest.mark.parametrize("kind", ["ordinary", "takeover"])
@pytest.mark.parametrize("point", ["interrupt", "late-error", "unobserved"])
def test_a_failed_start_that_may_have_left_a_process_keeps_the_hold(rig, kind, point):
    lease, _, _ = rig.hold(kind, point)
    assert rig.rows("SELECT lease_id FROM spawn_intents") == [(lease,)]
    ctl, released, notes = rig.release()
    assert released == [] and lease in notes and "new worktree" in notes, notes
    assert rig.held(ctl)


@pytest.mark.parametrize("point", ["intent", "unobserved"])
def test_a_later_recorded_worker_never_clears_an_open_start(rig, point):
    lease, _, _ = rig.hold("takeover", point)
    later = rig.controller()
    with pytest.raises(AssertionError, match="lease_worker_may_run"):  # #826: no later start under an open one
        rig.start_worker_on(lease)
    # A controller from before #826 did start one: hide the intent from it, then put it back.
    (intent,) = rig.rows("SELECT intent_id, lease_id FROM spawn_intents")
    with later._connect() as conn:
        conn.execute("DELETE FROM spawn_intents")
    rig.end(rig.start_worker_on(lease))
    with later._connect() as conn:
        conn.execute("INSERT INTO spawn_intents VALUES (?, ?)", intent)
    ctl, released, notes = rig.release()
    assert released == [] and lease in notes and "besides its recorded worker" in notes, notes
    assert "without the worker" not in notes
    assert rig.held(ctl)


@pytest.fixture
def leased(rig):
    """An in-process supervisor and an ACTIVE lease of it, for starts that fail."""
    supervisor = ps.ProcessSupervisor()
    ctl = Controller(rig.db, process_supervisor=supervisor)
    yield ctl, supervisor, _lease_again(ctl, "live")
    supervisor.close()


def _start(ctl, lease, argv=(sys.executable, "-c", "pass")):
    return ctl.spawn_supervised_process("first", "M1", lease_id=lease, argv=list(argv))


def test_an_error_without_the_statement_keeps_the_start(rig, leased, monkeypatch):
    """Also from another supervisor implementation: the exception's type says nothing."""
    ctl, supervisor, lease = leased

    def spawn(*a, **k):
        raise OSError(12, "Cannot allocate memory")

    monkeypatch.setattr(supervisor, "spawn", spawn)
    with pytest.raises(OSError):
        _start(ctl, lease)
    assert rig.rows("SELECT lease_id FROM spawn_intents") == [(lease,)]


def test_a_discard_that_cannot_attest_keeps_the_start(rig, leased):
    ctl, supervisor, lease = leased
    with sqlite3.connect(rig.db) as conn:
        conn.execute("CREATE TRIGGER no_record BEFORE INSERT ON owned_resources BEGIN SELECT RAISE(ABORT, 'full'); END")
    with pytest.raises(sqlite3.DatabaseError):
        _start(ctl, lease, [sys.executable, "-c", "import time; time.sleep(60)"])
    assert supervisor.attests_writers_terminated(lease) is False
    assert rig.rows("SELECT lease_id FROM spawn_intents") == [(lease,)]


def test_a_removal_that_fails_keeps_the_start_and_reports_the_starts_own_error(rig, leased):
    ctl, _, lease = leased
    with sqlite3.connect(rig.db) as conn:
        conn.execute("CREATE TRIGGER stays BEFORE DELETE ON spawn_intents BEGIN SELECT RAISE(ABORT, 'full'); END")
    with pytest.raises(FileNotFoundError):
        _start(ctl, lease, ["/nonexistent/worker"])
    assert rig.rows("SELECT lease_id FROM spawn_intents") == [(lease,)]


@pytest.mark.parametrize("lease_id,argv", [("", ["true"]), ("lease-a", []), ("lease-a", [1]),
                                           ("lease-a", ["a\0b"]), ("lease-a", ["/nonexistent/worker"])])
def test_the_supervisor_states_that_a_refused_start_left_nothing(tmp_path, lease_id, argv):
    with ps.ProcessSupervisor() as supervisor:
        with pytest.raises((ValueError, OSError)) as refused:
            supervisor.spawn(lease_id, argv, cwd=str(tmp_path))
        assert refused.value.no_process_remains is True


def test_the_supervisor_states_that_a_failed_chdir_left_nothing(tmp_path):
    with ps.ProcessSupervisor() as supervisor:
        with pytest.raises(FileNotFoundError) as refused:
            supervisor.spawn("lease-a", ["true"], cwd=str(tmp_path / "gone"))
        assert refused.value.no_process_remains is True


def test_an_unavailable_supervisor_states_that_it_started_nothing(tmp_path):
    supervisor = ps.ProcessSupervisor()
    supervisor.close()
    with pytest.raises(RuntimeError) as refused:
        supervisor.spawn("lease-a", ["true"], cwd=str(tmp_path))
    assert refused.value.no_process_remains is True


def test_expire_leases_does_not_release_a_lease_with_no_recorded_worker(rig):
    """What the belt and the runbook tell the owner."""
    rig.hold("ordinary", "lease")
    assert apipe_main(["controller", "--db", str(rig.db), "--repo", str(rig.repo), "expire-leases",
                       "--now-epoch", str(time.time() + 10**6)]) == 0
    assert rig.rows("SELECT status FROM leases") == [("EXPIRED",)]
    assert rig.release()[1] == [] and rig.held()


@pytest.mark.parametrize("unaccounted", [False, True], ids=["control", "open-start"])
def test_the_starting_runs_own_attestation_does_not_clear_an_open_start(rig, leased, monkeypatch, unaccounted):
    """The same run: a start whose child was not identified, then a recorded worker that is verified ended."""
    ctl, _, lease = leased
    if unaccounted:
        with monkeypatch.context() as m, pytest.raises(RuntimeError, match="identity"):
            m.setattr(ps, "read_proc", lambda pid: None)
            _start(ctl, lease)
    _start(ctl, lease, [sys.executable, "-c", "import time; time.sleep(60)"])
    feature = ctl.get_feature("first")
    ctl.record_checkpoint("first", "M1", lease_id=lease, head_sha=feature["head_sha"], changed_paths=[], tests_run=[],
                          open_criteria=[], owned_resources=[], next_command=[],
                          expected_revision=feature["revision"], idempotency_key="cp")
    assert rig.rows("SELECT status FROM leases") == [("RELEASED",)]
    assert rig.held(ctl) is unaccounted
