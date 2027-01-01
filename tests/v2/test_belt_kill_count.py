"""#826 part 3 with the real ``apipe run``: supervisor, controller and claude adapter, killed for real.

A worker killed together with its run costs no attempt twice; from the third on it counts. The count comes from the
controller's journal, and the printed command keeps the options of the run.
"""
from __future__ import annotations

import shlex
import signal
import sys
import time

import pytest

from agentic_pipeline import belt
from test_belt_holds_and_proof import FIXED, PUSHED, _drivers, _end, _kill_run_while_the_worker_hangs, _leases
from test_belt_supervised_run import FID, FIRST, Rig, _one_milestone
from test_belt_take_over import KINDS, _lose_state, _ok, _over_the_ceiling, _prompt, _waits, rig  # noqa: F401
from test_controller import _controller

pytestmark = [pytest.mark.real_spec_verification,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the process supervisor is Linux only")]
HANG = {"mode": "hang"}
GOOD = {"work": PUSHED, "repair": FIXED, "ci_fix": FIXED}
CI_PROMPT = "You are fixing failed CI"
REPAIR_PROMPT = "You are repairing the defects"


def _rig(rig, kind: str, *calls: dict) -> Rig:
    """The feature whose ``kind`` workers are ``calls``, the last one repeating."""
    first = [] if kind == "work" else [PUSHED]
    return rig(_one_milestone(), [*first, *calls],
               reviews=["REQUEST_CHANGES", "APPROVE"] if kind == "repair" else None)


def _kill(r: Rig, kind: str, *, lose_state: bool = False) -> None:
    """One run that starts a worker and is killed with it."""
    (r.scratch / "worker.pid").unlink(missing_ok=True)
    _end(_kill_run_while_the_worker_hangs(r, **_drivers(kind)))
    if lose_state:
        _lose_state(r)


def _killed_attempts(r: Rig) -> list[dict]:
    rows = _controller().Controller(r.db).failure_attempts(FID)
    return [x for x in rows if belt.KILLED_ID in x["failing_ids"]]


def _stops(r: Rig, kind: str, text: str) -> str:
    calls = r.worker_calls
    for _ in range(2):  # the same stop again, and no further worker
        done = r.run(**_drivers(kind))
        assert "Traceback" not in done.stderr, done.stderr
        assert done.returncode == 1 and "STOP budget_exhausted" in done.stdout, done.stdout + done.stderr
        assert r.worker_calls == calls, done.stdout
        assert f"--db {r.db}" in done.stdout and "--no-merge" in done.stdout
    assert text in done.stdout, done.stdout
    return done.stdout


def _successor_prompts_are_of_their_kind(r: Rig, kind: str) -> None:
    said = {"work": None, "repair": REPAIR_PROMPT, "ci_fix": CI_PROMPT}[kind]
    for n in range(1, r.worker_calls):
        if said:
            assert _prompt(r, n).startswith(said), _prompt(r, n)[:200]


@pytest.mark.parametrize("state", ["kept", "lost"])
@pytest.mark.parametrize("kills", [1, 2, 3, 4])
@pytest.mark.parametrize("kind", KINDS)
def test_a_killed_worker_is_free_twice_then_counts(rig, kind, kills, state):
    r = _rig(rig, kind, *[HANG] * kills, GOOD[kind])
    before = 0 if kind == "work" else 1
    for _ in range(min(kills, 3) if kind == "ci_fix" else kills):
        _kill(r, kind, lose_state=state == "lost")
    if kind == "ci_fix" and kills >= 3:  # the third kill ends the fix run without a commit; no fourth worker
        _stops(r, kind, "killed with its run 3 times")
        assert r.worker_calls == before + 3
    elif kind == "repair" and kills == 4:  # two tries, both used up by the third and fourth kill
        _stops(r, kind, "no pushed new commit in 2 runs")
        assert r.worker_calls == before + 4
    else:
        _ok(r.run(**_drivers(kind)))
        assert r.worker_calls == before + kills + 1
    charged = _killed_attempts(r)
    assert len(charged) == (max(0, kills - 2) if kind == "work" else 0), charged
    assert all(x["classification"] == "product" for x in charged)
    _successor_prompts_are_of_their_kind(r, kind)


def test_five_kills_exhaust_a_milestone_and_the_owner_resolution_renews_the_allowance(rig):
    r = _rig(rig, "work", *[HANG] * 7, PUSHED)
    for _ in range(5):
        _kill(r, "work")
    _stops(r, "work", "budget_exhausted after attempt 3")
    assert [x["decision"] for x in _killed_attempts(r)] == ["retry", "retry_strong", "budget_exhausted"]
    _controller().Controller(r.db).resolve_failure_decision(FID, "M1", decider="the-owner", resolution="go on")
    for _ in range(2):
        _kill(r, "work")
    _ok(r.run())
    assert len(_killed_attempts(r)) == 3 and r.worker_calls == 8


# -- a run killed before its worker started -------------------------------------------------------
@pytest.mark.parametrize("kills", [2, 3])
@pytest.mark.parametrize("point", ["lease-unsaved", "lease-saved", "launching"])
@pytest.mark.parametrize("kind", KINDS)
def test_a_run_killed_before_its_worker_started_uses_the_same_allowance(rig, kind, point, kills):
    r = _rig(rig, kind, GOOD[kind])
    before = 0 if kind == "work" else 1
    for n in range(kills):
        # a further CI fix lease is a take-over lease, which the driver counts as "work"
        at = "work" if kind == "ci_fix" and n else kind
        killed = r.run(kill_at={"kind": at, "point": point}, **_drivers(kind))
        assert killed.returncode == -signal.SIGKILL, killed.stdout + killed.stderr
        assert r.worker_calls == before
    if kind == "ci_fix" and kills == 3:
        _stops(r, kind, "killed with its run 3 times")
        assert r.worker_calls == before
    else:
        _ok(r.run(**_drivers(kind)))
        assert r.worker_calls == before + 1
        _successor_prompts_are_of_their_kind(r, kind)
    assert len(_killed_attempts(r)) == (1 if kind == "work" and kills == 3 else 0)


def test_a_repair_killed_before_its_worker_on_its_last_try_still_gets_a_successor(rig):
    """F3: the first repair run ends without a commit, the second is killed before its worker starts."""
    r = _rig(rig, "repair", {"mode": "nocommit"}, FIXED)
    # the run with the failed first try goes on to lease the second try, and dies before that worker
    argv_kill = {"kill_at": {"kind": "repair", "point": "lease-saved"}}
    import json

    (r.scratch / "config.json").write_text(json.dumps(
        {"dir": str(r.scratch), "reviews": ["REQUEST_CHANGES", "APPROVE"],
         "calls": [PUSHED, {"mode": "nocommit"}, FIXED]}))
    first = r.run(**argv_kill)
    assert first.returncode == -signal.SIGKILL and r.worker_calls == 1, first.stdout + first.stderr
    second = r.run(kill_at={"kind": "repair", "point": "lease-saved"})
    assert second.returncode == -signal.SIGKILL, second.stdout + second.stderr
    _ok(r.run())
    assert r.worker_calls == 3


# -- kills and real failures ----------------------------------------------------------------------
def test_a_worker_that_ends_by_itself_with_an_error_is_not_a_free_one(rig):
    r = _rig(rig, "work", {"mode": "nocommit", "error": True}, HANG, HANG, PUSHED)
    _kill(r, "work")  # the failed worker is filed, its retry is killed
    _kill(r, "work")
    _ok(r.run())
    assert len(_controller().Controller(r.db).failure_attempts(FID)) == 1 and r.worker_calls == 4


def test_a_mix_of_kills_and_failures_counts_both(rig):
    r = _rig(rig, "work", HANG, HANG, {"mode": "nocommit", "error": True}, HANG, PUSHED)
    for _ in range(3):  # the third run files the error of its first worker and is killed with its retry
        _kill(r, "work")
    _ok(r.run())
    rows = _controller().Controller(r.db).failure_attempts(FID)
    assert len(rows) == 2 and len(_killed_attempts(r)) == 1 and r.worker_calls == 5


def test_an_error_result_after_the_run_was_killed_is_taken_over_and_counts(rig):
    r = _rig(rig, "work", {"mode": "nocommit", "error": True, "wait": True}, PUSHED)
    pid = _kill_run_while_the_worker_hangs(r)
    (r.scratch / "go").write_text("")
    _gone(pid)
    _ok(r.run())
    assert len(_controller().Controller(r.db).failure_attempts(FID)) == 1 and not _killed_attempts(r)


def _gone(pid: int) -> None:
    from test_belt_holds_and_proof import _alive
    from test_belt_supervised_run import _wait_for

    _wait_for(lambda: not _alive(pid), "the worker never ended")


@pytest.mark.parametrize("killed", [False, True], ids=["the-run-saw-it", "the-run-was-killed"])
def test_a_usage_limit_is_no_kill(rig, killed):
    limit = {"mode": "nocommit", "limit": True}
    r = _rig(rig, "work", {**limit, "wait": killed}, HANG, HANG, PUSHED)
    if killed:
        pid = _kill_run_while_the_worker_hangs(r)
        (r.scratch / "go").write_text("")
        _gone(pid)
    else:
        done = r.run()
        assert done.returncode == 1 and "harness usage limit" in done.stdout, done.stdout + done.stderr
    _kill(r, "work")
    _kill(r, "work")
    _ok(r.run())
    assert not _killed_attempts(r) and r.worker_calls == 4


def test_a_commit_an_earlier_attempt_pushed_is_not_the_work_of_a_successor_that_did_nothing(rig):
    """F5."""
    r = _rig(rig, "work", {**PUSHED, "error": True}, HANG, {"mode": "nocommit"})
    _kill(r, "work")
    _ok(r.run())
    assert r.worker_calls == 3


# -- ceilings and paths that start a worker -------------------------------------------------------
def test_every_killed_call_is_recorded_and_counts_for_the_ceilings(rig, monkeypatch):
    r = _rig(rig, "work", HANG, HANG, PUSHED)
    _kill(r, "work")
    _kill(r, "work")
    monkeypatch.setenv("APIPE_BELT_MAX_CALLS", "1")
    done = r.run()
    assert done.returncode == 1 and "Quota ceiling exceeded on calls" in done.stdout, done.stdout + done.stderr
    assert r.worker_calls == 2
    assert _controller().Controller(r.db).get_telemetry(FID)["totals"]["calls"] == 2


@pytest.mark.parametrize("kind", ["work", "repair"])
def test_a_lease_a_killed_run_did_not_release_starts_no_worker_over_the_ceiling(rig, monkeypatch, kind):
    """F11."""
    r = _rig(rig, kind, GOOD[kind])
    killed = r.run(kill_at={"kind": kind, "point": "lease-saved"})
    assert killed.returncode == -signal.SIGKILL, killed.stdout + killed.stderr
    calls, leases = r.worker_calls, _leases(r.db)
    _over_the_ceiling(r, monkeypatch)
    done = r.run(keep_active_holds=True)
    assert done.returncode == 1 and "STOP budget_exhausted" in done.stdout, done.stdout + done.stderr
    assert r.worker_calls == calls and _leases(r.db) == leases
    monkeypatch.setenv("APIPE_BELT_MAX_CALLS", "1000")
    _ok(r.run(keep_active_holds=True))
    assert r.worker_calls == calls + 1


def test_a_take_over_lease_that_was_not_saved_starts_the_ci_fix_worker_only_under_the_ceiling(rig, monkeypatch):
    """F11."""
    r = _rig(rig, "ci_fix", HANG, FIXED)
    _kill(r, "ci_fix")
    killed = r.run(kill_at={"kind": "work", "point": "lease-unsaved"}, **_drivers("ci_fix"))
    assert killed.returncode == -signal.SIGKILL, killed.stdout + killed.stderr
    calls = r.worker_calls
    _over_the_ceiling(r, monkeypatch)
    done = r.run(keep_active_holds=True, **_drivers("ci_fix"))
    assert done.returncode == 1 and "STOP budget_exhausted" in done.stdout, done.stdout + done.stderr
    assert r.worker_calls == calls
    monkeypatch.setenv("APIPE_BELT_MAX_CALLS", "1000")
    _ok(r.run(keep_active_holds=True, **_drivers("ci_fix")))
    assert r.worker_calls == calls + 1 and _prompt(r, calls).startswith(CI_PROMPT)


@pytest.mark.parametrize("kind", KINDS)
def test_an_expired_lease_with_an_unproven_writer_names_the_procedure(rig, kind):
    r = _rig(rig, kind, GOOD[kind])
    killed = r.run(kill_at={"kind": kind, "point": "intent"}, **_drivers(kind))
    assert killed.returncode == -signal.SIGKILL, killed.stdout + killed.stderr
    assert _controller().Controller(r.db).expire_leases(now_epoch=time.time() + 10**6)
    calls = r.worker_calls
    done = r.run(**_drivers(kind))
    assert done.returncode == 3 and r.worker_calls == calls, done.stdout + done.stderr
    assert "Operating worktree holds" in done.stdout + done.stderr


# -- the command to run again -----------------------------------------------------------------------
def _resume(out: str) -> list[str]:
    (line,) = [x for x in out.splitlines() if x.startswith("resume: ")]
    return shlex.split(line.removeprefix("resume: "))


OPTIONS = {"worker_wait_hours": 0.00002, "ci_wait_hours": 3.5, "verification_timeout": 900, "no_merge": True}


def test_the_resume_line_of_a_waiting_and_a_stopped_run_keeps_every_option(rig, monkeypatch):
    r = _rig(rig, "work", HANG)
    moved = r.tmp / "a dir 'with\" quotes"
    moved.mkdir()
    r.db = r.db.rename(moved / "c.db")
    waiting = r.run(args=OPTIONS)
    assert waiting.returncode == 3 and "WAITING" in waiting.stdout, waiting.stdout + waiting.stderr
    wanted = ["apipe", "run", "--feature", FID, "--db", str(r.db), "--worker-wait-hours", "2e-05",
              "--ci-wait-hours", "3.5", "--verification-timeout", "900", "--no-merge"]
    assert _resume(waiting.stdout) == wanted
    _controller().Controller(r.db).record_telemetry(FID, dedup_key="five", milestone_id="M1", model="m",
                                                    provider="claude", calls=5)
    _end(int((r.scratch / "worker.pid").read_text()))
    monkeypatch.setenv("APIPE_BELT_MAX_CALLS", "1")
    stopped = r.run(args=OPTIONS)
    assert stopped.returncode == 1, stopped.stdout + stopped.stderr
    assert _resume(stopped.stdout) == wanted
