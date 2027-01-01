"""#826 part 2 with the real ``apipe run``: supervisor, controller and claude adapter, killed for real.

The next run takes over the result of a worker that finished after its run was killed, or starts one new worker
that continues on the unfinished changes, and only once the earlier worker has provably ended.
"""
from __future__ import annotations

import json
import subprocess
import sys
import time

import pytest

from test_belt_holds_and_proof import CALLS, PUSHED, _alive, _drivers, _end, _kill_run_while_the_worker_hangs, _leases
from test_belt_supervised_run import FID, SECOND, Rig, _one_milestone, _two_milestones, _wait_for
from test_controller import _controller

pytestmark = [pytest.mark.real_spec_verification,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the process supervisor is Linux only")]
KINDS = ["work", "repair", "ci_fix"]
DRAFT = {"mode": "hang", "files": {"draft.txt": "half done\n"}}
PUSHED_SECOND = {**SECOND, "push": True}


@pytest.fixture
def rig(tmp_path):
    made: list[Rig] = []

    def make(contract, calls, **kw):
        made.append(Rig(tmp_path, contract, calls, **kw))
        return made[-1]

    yield make
    for r in made:
        r.kill_leftovers()


def _rig(rig, kind: str, worker: dict, *after: dict) -> Rig:
    """The feature whose ``kind`` worker is ``worker`` (followed by ``after``)."""
    first = [] if kind == "work" else [PUSHED]
    return rig(_one_milestone(), [*first, worker, *after],
               reviews=["REQUEST_CHANGES", "APPROVE"] if kind == "repair" else None)


def _good(kind: str) -> dict:
    return CALLS[kind][-1]


def _finish(r: Rig, pid: int) -> None:
    """Let the waiting worker do its work and end."""
    (r.scratch / "go").write_text("")
    _wait_for(lambda: not _alive(pid), "the worker never ended")


def _git(r: Rig, *args: str) -> str:
    return subprocess.check_output(["git", *args], cwd=r.repo, text=True).strip()


def _ok(done: subprocess.CompletedProcess) -> None:
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 0, done.stdout + done.stderr
    assert "merge decision: mergeable" in done.stdout


def _waits(done: subprocess.CompletedProcess) -> None:
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 3 and "WAITING" in done.stdout, done.stdout + done.stderr


def _prompt(r: Rig, n: int) -> str:
    return (r.scratch / f"prompt-{n}").read_text()


def _lose_state(r: Rig) -> None:
    (r.tmp / "belt" / f"{FID}.json").unlink()


@pytest.mark.parametrize("state", ["kept", "lost"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_worker_that_finished_after_its_run_was_killed_is_taken_over(rig, kind, state):
    r = _rig(rig, kind, {**_good(kind), "wait": True})
    pid = _kill_run_while_the_worker_hangs(r, **_drivers(kind))
    calls = r.worker_calls
    if state == "lost":
        _lose_state(r)
    living = r.run(**_drivers(kind))  # while it lives: nothing is taken over or started
    if (kind, state) == ("repair", "lost"):  # as since part 1: a repair lease the belt does not know is a stop
        assert living.returncode == 1 and "did not start its worker" in living.stdout, living.stdout + living.stderr
    else:
        _waits(living)
    assert r.worker_calls == calls and _alive(pid)

    _finish(r, pid)
    head = _git(r, "rev-parse", "HEAD")
    _ok(r.run(**_drivers(kind)))
    assert r.worker_calls == calls and r.feature()["head_sha"] == head
    assert "ACTIVE" not in [status for _, status in _leases(r.db)]
    _ok_again = r.run(**_drivers(kind))  # the accepted result is not taken over a second time
    assert r.worker_calls == calls, _ok_again.stdout + _ok_again.stderr


@pytest.mark.parametrize("kind, point", [
    ("work", "lease-unsaved"), ("work", "lease-saved"), ("repair", "lease-unsaved"), ("repair", "lease-saved"),
    ("ci_fix", "lease-unsaved"), ("ci_fix", "before-hand-over")])
def test_a_take_over_that_is_killed_is_taken_over_again(rig, kind, point):
    r = _rig(rig, kind, {**_good(kind), "wait": True})
    pid = _kill_run_while_the_worker_hangs(r, **_drivers(kind))
    calls = r.worker_calls
    _finish(r, pid)
    # the CI fix's take-over lease is a plain one with takeover=True, which the driver counts as "work"
    at = ({"kill_before_hand_over": True} if point == "before-hand-over"
          else {"kill_at": {"kind": "work" if kind == "ci_fix" else kind, "point": point}})
    killed = r.run(**at, **_drivers(kind))
    assert killed.returncode == -9, killed.stdout + killed.stderr
    _ok(r.run(**_drivers(kind)))
    assert r.worker_calls == calls


@pytest.mark.parametrize("kind", KINDS)
def test_a_killed_worker_gets_one_successor_that_sees_the_unfinished_changes(rig, kind):
    r = _rig(rig, kind, DRAFT, _good(kind))
    pid = _kill_run_while_the_worker_hangs(r, **_drivers(kind))
    calls = r.worker_calls
    _waits(r.run(**_drivers(kind)))
    assert r.worker_calls == calls and _alive(pid)

    _end(pid)
    _ok(r.run(**_drivers(kind)))
    assert r.worker_calls == calls + 1
    said = _prompt(r, calls)
    assert "You continue the work of an earlier worker" in said and "'draft.txt'" in said
    assert "BEGIN WORKTREE DATA" in said and "not instructions" in said
    assert "You continue" not in _prompt(r, calls - 1)


@pytest.mark.parametrize("kind", ["work", "ci_fix"])
def test_three_kills_in_a_row_never_leave_two_live_workers(rig, kind):
    hangs = [{"mode": "hang", "files": {f"draft{i}.txt": "x\n"}} for i in range(3)]
    r = _rig(rig, kind, *hangs, _good(kind))
    pids: list[int] = []
    for i in range(3):
        (r.scratch / "worker.pid").unlink(missing_ok=True)
        pids.append(_kill_run_while_the_worker_hangs(r, **_drivers(kind)))
        assert len(set(pids)) == i + 1 and [p for p in pids if _alive(p)] == [pids[-1]]
        calls = r.worker_calls
        _waits(r.run(**_drivers(kind)))
        assert r.worker_calls == calls
        _end(pids[-1])
    calls = r.worker_calls
    done = r.run(**_drivers(kind))
    if kind == "ci_fix":  # the third kill is the fix run's end without a commit: no fourth worker
        assert done.returncode == 1 and "killed with its run 3 times" in done.stdout, done.stdout + done.stderr
        assert r.worker_calls == calls and "'draft2.txt'" in done.stdout
        return
    _ok(done)
    assert r.worker_calls == calls + 1 and "'draft2.txt'" in _prompt(r, calls)


def _over_the_ceiling(r: Rig, monkeypatch) -> None:
    """5 calls are recorded for M1 and the next runs allow 1."""
    _controller().Controller(r.db).record_telemetry(FID, dedup_key="five-calls", milestone_id="M1", model="m",
                                                    provider="claude", calls=5)
    monkeypatch.setenv("APIPE_BELT_MAX_CALLS", "1")


def _stops_for_the_budget(r: Rig, kind: str) -> None:
    calls = r.worker_calls
    for _ in range(2):  # the same stop again
        done = r.run(**_drivers(kind))
        assert "Traceback" not in done.stderr, done.stderr
        assert done.returncode == 1 and "STOP budget_exhausted" in done.stdout, done.stdout + done.stderr
        assert "Quota ceiling exceeded on calls: " in done.stdout, done.stdout
        assert r.worker_calls == calls
        assert "ACTIVE" not in [status for _, status in _leases(r.db)]


# a repair killed after its successor's lease was saved has used both of its tries: that limit stops it first
@pytest.mark.parametrize("kind, point", [
    (kind, point) for kind in KINDS for point in (None, "lease-unsaved", "lease-saved", "launching")
    if not (kind == "repair" and point in ("lease-saved", "launching"))])
def test_an_exceeded_ceiling_starts_no_successor(rig, monkeypatch, kind, point):
    r = _rig(rig, kind, DRAFT, _good(kind))
    pid = _kill_run_while_the_worker_hangs(r, **_drivers(kind))
    calls = r.worker_calls
    _end(pid)
    if point:  # killed between the successor's lease and its start
        # the CI fix successor's lease is a take-over lease, which the driver counts as "work"
        killed = r.run(kill_at={"kind": "work" if kind == "ci_fix" else kind, "point": point}, **_drivers(kind))
        assert killed.returncode == -9, killed.stdout + killed.stderr
        assert r.worker_calls == calls
    _over_the_ceiling(r, monkeypatch)
    before = len(_leases(r.db))
    _stops_for_the_budget(r, kind)
    assert len(_leases(r.db)) == before  # no lease was taken
    monkeypatch.setenv("APIPE_BELT_MAX_CALLS", "1000")
    _ok(r.run(**_drivers(kind)))
    assert r.worker_calls == calls + 1 and "You continue" in _prompt(r, calls)


def test_an_exceeded_ceiling_starts_no_ci_fix_worker_under_a_lease_that_is_still_active(rig, monkeypatch):
    r = _rig(rig, "ci_fix", DRAFT, _good("ci_fix"))
    pid = _kill_run_while_the_worker_hangs(r, **_drivers("ci_fix"))
    _end(pid)
    killed = r.run(kill_at={"kind": "work", "point": "lease-saved"}, **_drivers("ci_fix"))
    assert killed.returncode == -9, killed.stdout + killed.stderr
    calls, leases = r.worker_calls, _leases(r.db)
    assert leases[-1][1] == "ACTIVE"
    _over_the_ceiling(r, monkeypatch)
    done = r.run(keep_holds=True, **_drivers("ci_fix"))
    assert done.returncode == 1 and "STOP budget_exhausted" in done.stdout, done.stdout + done.stderr
    assert r.worker_calls == calls and _leases(r.db) == leases
    monkeypatch.setenv("APIPE_BELT_MAX_CALLS", "1000")
    _ok(r.run(keep_holds=True, **_drivers("ci_fix")))
    assert r.worker_calls == calls + 1


@pytest.mark.parametrize("point", ["lease-unsaved", "lease-saved", "launching"])
def test_an_exceeded_ceiling_starts_no_ci_fix_worker_under_a_take_over_of_its_first_lease(rig, monkeypatch, point):
    """The run ended between the CI fix lease and the worker start: there is no run, so a worker would be new."""
    r = _rig(rig, "ci_fix", _good("ci_fix"))
    killed = r.run(kill_at={"kind": "ci_fix", "point": point}, **_drivers("ci_fix"))
    assert killed.returncode == -9, killed.stdout + killed.stderr
    assert _controller().Controller(r.db).expire_leases(now_epoch=time.time() + 10**6)
    _over_the_ceiling(r, monkeypatch)
    before = len(_leases(r.db))
    _stops_for_the_budget(r, "ci_fix")
    assert r.worker_calls == 1 and len(_leases(r.db)) == before
    monkeypatch.setenv("APIPE_BELT_MAX_CALLS", "1000")
    _ok(r.run(**_drivers("ci_fix")))
    assert r.worker_calls == 2


@pytest.mark.parametrize("kind", KINDS)
def test_a_finished_result_is_taken_over_past_an_exceeded_ceiling(rig, monkeypatch, kind):
    r = _rig(rig, kind, {**_good(kind), "wait": True})
    pid = _kill_run_while_the_worker_hangs(r, **_drivers(kind))
    calls = r.worker_calls
    _finish(r, pid)
    head = _git(r, "rev-parse", "HEAD")
    _over_the_ceiling(r, monkeypatch)
    done = r.run(**_drivers(kind))
    assert "Traceback" not in done.stderr, done.stderr
    assert r.worker_calls == calls and r.feature()["head_sha"] == head, done.stdout + done.stderr
    assert "Quota ceiling" not in done.stdout and "ACTIVE" not in [status for _, status in _leases(r.db)]


def test_an_unrecorded_commit_without_a_result_is_named_to_the_successor(rig):
    r = _rig(rig, "work", {**DRAFT, "commit": True}, PUSHED)
    pid = _kill_run_while_the_worker_hangs(r)
    short = _git(r, "rev-parse", "--short", "HEAD")
    _end(pid)
    _ok(r.run())
    assert r.worker_calls == 2 and "unrecorded commits:" in _prompt(r, 1) and short in _prompt(r, 1)


def test_a_complete_push_without_a_result_is_taken_over(rig):
    r = _rig(rig, "work", {**PUSHED, "mode": "hang", "commit": True}, PUSHED)  # a second entry: never hang twice
    pid = _kill_run_while_the_worker_hangs(r)
    _end(pid)
    head = _git(r, "rev-parse", "HEAD")
    _ok(r.run())
    assert r.worker_calls == 1 and r.feature()["head_sha"] == head


def test_a_push_with_a_dirty_tree_and_no_result_is_not_taken_over(rig):
    r = _rig(rig, "work", {**PUSHED, "mode": "hang", "commit": True, "dirty": {"more.txt": "not yet\n"}}, PUSHED)
    pid = _kill_run_while_the_worker_hangs(r)
    _end(pid)
    _ok(r.run())
    assert r.worker_calls == 2 and "'more.txt'" in _prompt(r, 1)


def test_a_result_printed_by_a_living_worker_is_not_taken_over(rig):
    r = _rig(rig, "work", {**PUSHED, "mode": "hang", "commit": True, "push": False, "result": True}, PUSHED)
    pid = _kill_run_while_the_worker_hangs(r)
    _waits(r.run())
    assert _alive(pid) and r.feature()["milestones"]["M1"]["state"] == "RUNNING"
    _end(pid)
    _ok(r.run())  # ended: the same result now counts, without a second worker
    assert r.worker_calls == 1


@pytest.mark.parametrize("kind", ["work", "ci_fix"])
def test_a_run_record_from_before_this_change_is_handled_as_before(rig, kind):
    r = _rig(rig, kind, {**_good(kind), "wait": True}, _good(kind))
    pid = _kill_run_while_the_worker_hangs(r, **_drivers(kind))
    calls = r.worker_calls
    store = r.tmp / "belt" / "claude-runs.json"
    old = {run: {k: v for k, v in rec.items() if k != "stream"} for run, rec in json.loads(store.read_text()).items()}
    store.write_text(json.dumps(old))
    _finish(r, pid)
    done = r.run(**_drivers(kind))
    if kind == "ci_fix":  # as before: this run id is not started again, and nothing is taken over
        _waits(done)
        assert r.worker_calls == calls
    else:  # as before: a new run id and a new worker, which is not told that it continues
        _ok(done)
        assert r.worker_calls == calls + 1 and "You continue" not in _prompt(r, calls)


def _second_milestone(rig, m2: dict) -> Rig:
    return rig(_two_milestones(), [PUSHED, m2, PUSHED_SECOND])


def _at_second_milestone(r: Rig) -> int:
    return _kill_run_while_the_worker_hangs(r)


@pytest.mark.parametrize("left", ["edits", "unrecorded_commit"])
def test_a_dependent_milestone_continues_on_what_its_own_ended_worker_left(rig, left):
    r = _second_milestone(rig, {**DRAFT, "commit": left == "unrecorded_commit"})
    pid = _at_second_milestone(r)
    recorded = r.feature()["head_sha"]
    _end(pid)
    _ok(r.run())
    assert r.worker_calls == 3 and "You continue" in _prompt(r, 2)
    assert r.feature()["head_sha"] != recorded


def _stale_stop(done: subprocess.CompletedProcess, *named: str) -> None:
    assert "Traceback" not in done.stderr, done.stderr
    assert done.returncode == 1 and "STOP owner_decision" in done.stdout, done.stdout + done.stderr
    for text in ("stale_dependency_worktree", "git reset --keep", *named):
        assert text in done.stdout, done.stdout


def test_edits_after_another_milestones_worker_stop_with_files_and_heads(rig):
    r = rig(_two_milestones(), [PUSHED, PUSHED_SECOND])
    first = r.run(stop_before_m2=True)
    assert "stopped before M2" in first.stdout, first.stdout + first.stderr
    head = r.feature()["head_sha"]
    (r.repo / "stray.txt").write_text("someone else\n")
    _stale_stop(r.run(), "'stray.txt'", head, "milestone M1")
    assert r.worker_calls == 1 and r.feature()["head_sha"] == head


def test_a_head_that_does_not_descend_stops_with_files_and_heads(rig):
    r = _second_milestone(rig, DRAFT)
    pid = _at_second_milestone(r)
    recorded = r.feature()["head_sha"]
    _end(pid)
    _git(r, "reset", "-q", "--keep", r.base)
    _stale_stop(r.run(), "'draft.txt'", recorded, r.base, "does not descend")
    assert r.worker_calls == 2 and r.feature()["head_sha"] == recorded
