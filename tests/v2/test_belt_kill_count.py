"""#826 part 3 with the real ``apipe run``: supervisor, controller and claude adapter, killed for real.

A worker killed together with its run costs no attempt twice; from the third on it counts. The count comes from the
controller's journal, and the printed command keeps the options of the run.
"""
from __future__ import annotations

import argparse
import dataclasses
import shlex
import signal
import sys
import time

import pytest

from agentic_pipeline import belt, cli
from agentic_pipeline.controller import ControllerError
from test_belt_holds_and_proof import FIXED, PUSHED, _alive, _drivers, _end, _kill_run_while_the_worker_hangs, _leases
from test_belt_supervised_run import FID, Rig, _one_milestone, _wait_for
from test_belt_take_over import KINDS, _lose_state, _ok, _over_the_ceiling, _prompt
from test_belt_verification_timeout import _rig as _fake_rig
from test_controller import _controller

pytestmark = [pytest.mark.real_spec_verification,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the process supervisor is Linux only")]
HANG = {"mode": "hang"}
GOOD = {"work": PUSHED, "repair": FIXED, "ci_fix": FIXED}
CI_PROMPT = "You are fixing failed CI"
REPAIR_PROMPT = "You are repairing the defects"


@pytest.fixture
def rig(tmp_path):
    made: list[Rig] = []

    def make(contract, calls, **kw):
        made.append(Rig(tmp_path, contract, calls, **kw))
        return made[-1]

    yield make
    for r in made:
        r.kill_leftovers()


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


def test_a_state_lost_after_the_last_kill_of_a_ci_fix_starts_no_worker(rig):
    draft = {"mode": "hang", "files": {"draft.txt": "half done\n"}}
    r = _rig(rig, "ci_fix", draft, draft, draft, FIXED)
    for _ in range(3):
        _kill(r, "ci_fix")
    calls = r.worker_calls
    for _ in range(2):
        done = r.run(**_drivers("ci_fix"))
        assert done.returncode == 1 and "killed with its run 3 times" in done.stdout, done.stdout + done.stderr
        assert "'draft.txt'" in done.stdout and r.worker_calls == calls
        _lose_state(r)


def test_a_give_up_before_an_owner_resolution_does_not_end_a_later_ci_fix(rig):
    r = _rig(rig, "ci_fix", HANG, HANG, HANG, FIXED)
    for _ in range(3):
        _kill(r, "ci_fix")
    _stops(r, "ci_fix", "killed with its run 3 times")
    ctrl = _controller().Controller(r.db)
    for n in range(5):  # more failures of the milestone, up to a decision only the owner resolves
        row = ctrl.record_failed_attempt(FID, "M1", recorder="belt", idempotency_key=f"more-{n}",
                                         failing_ids=["unit"], output="still failing")
        if row["decision"] not in ("retry", "retry_strong"):
            break
    ctrl.resolve_failure_decision(FID, "M1", decider="the-owner", resolution="go on")
    calls, attempts = r.worker_calls, len(ctrl.failure_attempts(FID))
    killed = r.run(kill_at={"kind": "ci_fix", "point": "lease-saved"}, **_drivers("ci_fix"))
    assert killed.returncode == -signal.SIGKILL and r.worker_calls == calls, killed.stdout + killed.stderr
    _lose_state(r)
    done = r.run(**_drivers("ci_fix"))
    assert r.worker_calls == calls + 1, done.stdout + done.stderr  # the first loss since the resolution is free
    _ok(done)
    assert _prompt(r, calls).startswith(CI_PROMPT)
    assert len(ctrl.failure_attempts(FID)) == attempts + 1  # the failed CI itself, no attempt for the kill


def _new_contract(r: Rig, ctrl, milestone: str, key: str) -> None:
    """The owner's way to a new contract on the same head: invalidate-mutation, approve-contract, spec verification."""
    f = ctrl.get_feature(FID)
    ctrl.detect_source_or_contract_mutation(FID, current_head_sha=f["head_sha"], expected_revision=f["revision"],
                                            idempotency_key=f"mutate-{key}")
    contract = _one_milestone()
    contract["milestones"][0]["id"] = milestone
    contract["invariants"][0]["milestone_ids"] = [milestone]
    ctrl.approve_contract(FID, contract=contract, approver="planner",
                          expected_revision=ctrl.get_feature(FID)["revision"], idempotency_key=key)
    ctrl.record_spec_verification(FID, verifier="spec-verifier", planner="planner",
                                  contract_hash=ctrl.get_feature(FID)["contract_sha256"], verdict="ACCEPTED",
                                  findings=["ok"])


def test_a_ci_fix_without_a_commit_under_an_earlier_contract_does_not_hide_a_later_one(rig):
    """F3: the successor of a CI fix lost with its state gets the CI fix prompt, not the milestone's."""
    nothing = {"mode": "nocommit"}
    r = _rig(rig, "ci_fix", nothing, nothing, FIXED)
    for _ in range(2):  # the second run releases the ended worker's hold and stops the same way
        done = r.run(**_drivers("ci_fix"))
        assert done.returncode == 1 and "made no new pushed commit" in done.stdout, done.stdout + done.stderr
    ctrl = _controller().Controller(r.db)
    head = r.feature()["head_sha"]
    _new_contract(r, ctrl, "M9", "renamed")
    killed = r.run(kill_at={"kind": "ci_fix", "point": "lease-saved"}, **_drivers("ci_fix"))
    assert killed.returncode == -signal.SIGKILL, killed.stdout + killed.stderr
    assert r.feature()["head_sha"] == head and r.worker_calls == 3
    _lose_state(r)
    _ok(r.run(**_drivers("ci_fix")))
    assert r.worker_calls == 4 and _prompt(r, 3).startswith(CI_PROMPT), _prompt(r, 3)[:200]


@pytest.mark.parametrize("state", ["kept", "lost"])
def test_resolving_a_decision_of_a_removed_milestone_does_not_end_the_open_ci_fix(rig, state):
    """The resolution restarts the CI budget count, which is per feature; the fix of the new milestone goes on."""
    nothing = {"mode": "nocommit"}
    r = _rig(rig, "ci_fix", nothing, nothing, FIXED)
    for _ in range(2):
        assert "made no new pushed commit" in r.run(**_drivers("ci_fix")).stdout
    ctrl = _controller().Controller(r.db)
    row = ctrl.record_failed_attempt(FID, "M1", recorder="belt", idempotency_key="more",
                                     failing_ids=[belt.CI_CHECK_ID], output="still failing")
    assert row["decision"] == "budget_exhausted"
    _new_contract(r, ctrl, "M9", "renamed")
    killed = r.run(kill_at={"kind": "ci_fix", "point": "lease-saved"}, **_drivers("ci_fix"))
    assert killed.returncode == -signal.SIGKILL, killed.stdout + killed.stderr
    ctrl.resolve_failure_decision(FID, "M1", decider="the-owner", resolution="go on")
    if state == "lost":
        _lose_state(r)
    _ok(r.run(**_drivers("ci_fix")))
    assert r.worker_calls == 4 and _prompt(r, 3).startswith(CI_PROMPT), _prompt(r, 3)[:200]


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
    assert _controller().Controller(r.db).verify_journal_replay(FID)  # the new journal rows keep the chain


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
    """F3: the first repair worker ends without a commit; the run is killed after leasing the second and last try."""
    r = _rig(rig, "repair", {"mode": "nocommit"}, FIXED)
    killed = r.run(kill_at={"kind": "repair", "point": "lease-saved", "skip": 1})
    assert killed.returncode == -signal.SIGKILL and r.worker_calls == 2, killed.stdout + killed.stderr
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


def test_a_verification_held_by_a_lease_names_the_hold_procedure(tmp_path):
    ctrl, run, _ = _fake_rig(tmp_path)

    def held(*a, **k):
        raise ControllerError("verification_writer_active", "$.worktree", "no writer", "lease-1",
                              category="INFRA_WAIT", required_action="wait for the writer lease")

    ctrl.run_independent_milestone_verification = held
    result = run.run(FID)
    assert result.outcome == "waiting" and "Operating worktree holds" in result.waiting_on, result.render()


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
              "--ci-wait-hours", "3.5", "--no-merge", "--verification-timeout", "900"]
    assert _resume(waiting.stdout) == wanted
    _controller().Controller(r.db).record_telemetry(FID, dedup_key="five", milestone_id="M1", model="m",
                                                    provider="claude", calls=5)
    _end(int((r.scratch / "worker.pid").read_text()))
    monkeypatch.setenv("APIPE_BELT_MAX_CALLS", "1")
    stopped = r.run(args=OPTIONS)
    assert stopped.returncode == 1, stopped.stdout + stopped.stderr
    assert _resume(stopped.stdout) == wanted


# -- where the allowance starts again ---------------------------------------------------------------
def test_a_new_contract_starts_the_allowance_again(rig, monkeypatch):
    r = _rig(rig, "work", HANG, HANG, HANG, HANG, PUSHED)
    _kill(r, "work")
    _kill(r, "work")
    monkeypatch.setenv("APIPE_BELT_MAX_CALLS", "2")  # this run releases the hold and starts nothing
    assert r.run().returncode == 1
    monkeypatch.delenv("APIPE_BELT_MAX_CALLS")
    ctrl = _controller().Controller(r.db)
    contract = _one_milestone()
    contract["requirements"][0]["description"] += ", revised"
    ctrl.approve_contract(FID, contract=contract, approver="planner",
                          expected_revision=ctrl.get_feature(FID)["revision"], idempotency_key="again")
    ctrl.record_spec_verification(FID, verifier="spec-verifier", planner="planner",
                                  contract_hash=ctrl.get_feature(FID)["contract_sha256"], verdict="ACCEPTED",
                                  findings=["ok"])
    _kill(r, "work")
    _kill(r, "work")
    _ok(r.run())
    assert not _killed_attempts(r) and r.worker_calls == 5


def test_the_repair_of_a_new_head_has_its_own_allowance(rig):
    r = rig(_one_milestone(), [PUSHED, HANG, HANG, FIXED, HANG, HANG, FIXED],
            reviews=["REQUEST_CHANGES", "REQUEST_CHANGES", "APPROVE"])
    for _ in range(2):
        _kill(r, "repair")
    first = r.feature()["head_sha"]
    for _ in range(2):  # the first of these runs repairs the first head, is reviewed and starts the second repair
        _kill(r, "repair")
    assert r.feature()["head_sha"] != first
    _ok(r.run())
    assert r.worker_calls == 7


def test_a_worker_not_proven_ended_is_not_charged(rig):
    r = _rig(rig, "work", HANG, HANG, PUSHED)
    _kill(r, "work")
    _kill(r, "work")
    killed = r.run(kill_at={"kind": "work", "point": "intent"})
    assert killed.returncode == -signal.SIGKILL, killed.stdout + killed.stderr
    assert _controller().Controller(r.db).expire_leases(now_epoch=time.time() + 10**6)
    done = r.run()
    assert done.returncode == 3 and "worktree_writer_unverified" in done.stderr, done.stdout + done.stderr
    assert "Operating worktree holds" in done.stderr
    assert not _killed_attempts(r) and r.worker_calls == 2


@pytest.mark.parametrize("kind", KINDS)
def test_the_ceiling_counts_the_killed_call_before_a_successor_starts(rig, monkeypatch, kind):
    r = _rig(rig, kind, HANG, GOOD[kind])
    _kill(r, kind)
    calls = r.worker_calls
    recorded = _controller().Controller(r.db).get_telemetry(FID)["totals"]["calls"]
    monkeypatch.setenv("APIPE_BELT_MAX_CALLS", str(recorded + 1))  # only the killed call fills it
    done = r.run(**_drivers(kind))
    assert done.returncode == 1 and "Quota ceiling exceeded on calls" in done.stdout, done.stdout + done.stderr
    assert r.worker_calls == calls
    assert _controller().Controller(r.db).get_telemetry(FID)["totals"]["calls"] == recorded + 1


# -- every option of `apipe run` ------------------------------------------------------------------------
def _run_parser() -> argparse.ArgumentParser:
    (sub,) = [a for a in cli.build_parser()._actions if isinstance(a, argparse._SubParsersAction)]
    return sub.choices["run"]


def _parsed(argv: list[str]) -> dict:
    return vars(_run_parser().parse_args(argv))


def _changed() -> dict[str, str | None]:
    """A value other than the default for every kept option (None: a switch)."""
    return {"db": "/tmp/a dir 'with\" quotes/c.db", "harness": "other", "worker_wait_hours": "6.5",
            "ci_wait_hours": "0.5", "verification_timeout": "900", "as_json": None, "no_merge": None}


def test_every_option_of_apipe_run_is_kept_or_left_out_with_a_reason():
    options = {a.dest: a.option_strings[-1] for a in _run_parser()._actions if a.dest != "help"}
    kept, left_out = belt.RESUME_FLAGS, belt.RESUME_LEFT_OUT
    assert set(options) == {"feature"} | set(kept) | set(left_out), "a new option: keep it or say why not"
    assert not set(kept) & set(left_out) and all(reason.strip() for reason in left_out.values())
    assert {dest: options[dest] for dest in kept} == kept
    assert set(_changed()) == set(kept), "give the new option a value in _changed"


@pytest.mark.parametrize("explicit_defaults", [False, True])
def test_the_resume_command_parses_back_to_the_options_of_the_run(explicit_defaults):
    argv = ["--feature", "a feature"]
    for dest, value in _changed().items():
        argv += [belt.RESUME_FLAGS[dest], *([] if value is None else [value])]
    if explicit_defaults:
        argv = ["--feature", FID, "--worker-wait-hours", "4", "--ci-wait-hours", "4.0", "--harness", "claude"]
    ran = _parsed(argv)
    command = shlex.split(belt.resume_command(ran))
    assert command[:2] == ["apipe", "run"]
    assert _parsed(command[2:]) == ran


def test_waiting_stopped_and_timed_out_results_print_the_same_options(tmp_path):
    ctrl, run, _ = _fake_rig(tmp_path)
    run.fid, run.st = FID, {}
    ctrl._verification_timeout = 900
    argv = ["--feature", FID]
    for dest, value in _changed().items():
        argv += [belt.RESUME_FLAGS[dest], *([] if value is None else [value])]
    run.resume_options = _parsed(argv)
    waiting = belt.RunResult("waiting", feature_id=FID, waiting_on="a worker", resume=run._resume())
    stopped = dataclasses.replace(run._stop("owner_decision", None, "why", "what"), resume=run._resume())
    timed_out = run._verification_timeout_stop(belt._VerificationTimedOut("M1", 900))
    for result, limit in ((waiting, 900), (stopped, 900), (timed_out, 1800)):
        said = shlex.split(result.to_dict()["resume"])
        assert said == _resume("\n".join(result.render()))
        assert _parsed(said[2:]) == {**run.resume_options, "verification_timeout": limit}
