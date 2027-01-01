"""A verification over its time limit stops ``apipe run`` with a typed reason (#841).

Real git repositories, Belt, Controller and ``run_cli``; the verify commands are real processes under short limits.
Fakes: the model, QA, CI and merge (the rigs of the other belt tests).
"""
from __future__ import annotations

import json
import os
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agentic_pipeline import belt, cli
from test_belt_failed_ci import FIX, _fix_rig
from test_belt_repair import _repair_rig
from test_belt_reverify import ATTESTING, FID, _rig, _Stop

pytestmark = [pytest.mark.real_spec_verification,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="needs the process supervisor")]


def _command(code: str) -> list[str]:
    return [sys.executable, "-c", code]


def _rows(ctrl) -> tuple[int, int]:
    with ctrl._connect() as conn:
        return tuple(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608 fixed names
                     for table in ("verification_runs", "verification_reservations"))


def _charged(ctrl):
    """Every counter a timeout must leave alone, and the failed attempts on record."""
    return ctrl.get_feature(FID)["counters"], ctrl.failure_attempts(FID)


def _slow_on(ctrl, run, nth: int):
    """The ``nth`` verification of the rig outlasts a one second limit; the others run as planned."""
    real_plan, seen = run.verifier.plan, []

    def plan(*a):
        seen.append(1)
        planned = real_plan(*a)
        slow = len(seen) == nth
        ctrl._verification_timeout = 1 if slow else 300
        return dict(planned, command_argv=_command("import time; time.sleep(60)")) if slow else planned

    run.verifier.plan = plan


# rig, the verification that is too slow, its milestone, the milestones verified so far, the workers of a whole run
PLACES = {
    "milestone": (_rig, 1, "M1", ["M1"], ["M1", "M2"]),
    "earlier_milestone": (_rig, 2, "M1", ["M1", "M1"], ["M1", "M2"]),
    "earlier_after_repair": (_repair_rig, 4, "M1", ["M1", "M1", "M2", "M1"], ["M1", "M2", "repair"]),
    "targeted_after_repair": (_repair_rig, 5, "M2", ["M1", "M1", "M2", "M1", "M2"], ["M1", "M2", "repair"]),
    "earlier_after_ci_fix": (_fix_rig, 4, "M1", ["M1", "M1", "M2", "M1"], ["M1", "M2", FIX]),
    "milestone_after_ci_fix": (_fix_rig, 5, "M2", ["M1", "M1", "M2", "M1", "M2"], ["M1", "M2", FIX]),
}


@pytest.mark.parametrize("place", PLACES)
def test_a_timeout_charges_nothing_and_the_next_run_verifies_again(tmp_path, place):
    rig, nth, milestone, verified, workers = PLACES[place]
    args = ("DEFECTS_FOUND", "APPROVED") if rig is _repair_rig else ()
    ctrl, run, _ = rig(tmp_path, *args)
    _slow_on(ctrl, run, nth)
    before, execute = [], run._execute

    def watched(*a):
        before.append(_charged(ctrl))
        return execute(*a)

    run._execute = watched
    result = run.run(FID)
    assert result.outcome == "decision", result.render()
    assert result.decision.reason == "owner_decision" and result.decision.milestone_id == milestone
    assert result.decision.evidence["stop"] == "verification_timeout"
    assert "limit of 1 s (--verification-timeout)" in result.decision.evidence["summary"]
    assert run.verifier.milestones == verified
    assert _charged(ctrl) == before[-1] and _rows(ctrl) == (0, 0)

    result = run.run(FID)
    assert result.outcome == "merge_decision", result.render()
    assert run.implementer.starts == workers


def test_the_timeout_of_another_program_is_not_reported_as_the_verification_limit(tmp_path):
    ctrl, run, _ = _rig(tmp_path)

    def verify(*a, **k):
        raise subprocess.TimeoutExpired(["git", "status"], 1)

    ctrl.run_independent_milestone_verification = verify
    with pytest.raises(subprocess.TimeoutExpired):
        run.run(FID)


def _run_cli_rig(tmp_path, monkeypatch, code: str, *, limit: float | None = None, made_rig=None):
    """``apipe run`` over a rig (``made_rig``, else the plain one) whose every verification runs ``code``."""
    ctrl, run, repo = made_rig or _rig(tmp_path)
    real_plan = run.verifier.plan
    run.verifier.plan = lambda *a: dict(real_plan(*a), command_argv=_command(code))

    def controller(db, **kw):
        made = type(ctrl)(db, supervisor=ATTESTING, **kw)
        if limit is not None:
            made._verification_timeout = limit
        return made

    ports = SimpleNamespace(implementer=run.implementer, verifier=run.verifier, ci=run.ci, qa=run.qa, merge=run.merge)
    monkeypatch.setattr(belt, "Controller", controller)
    monkeypatch.setitem(belt.ADAPTERS, "claude", lambda *a, **k: ports)
    monkeypatch.setattr(belt, "check_gh", lambda: None)
    monkeypatch.setattr(belt, "check_claude", lambda: None)  # no real claude
    monkeypatch.setattr(belt, "check_preflight", lambda *a: [])
    monkeypatch.setattr(belt.agent_render, "validate", lambda *a: {})
    monkeypatch.setattr(belt.ci_events, "start_gh", None)  # no real `gh event listen`
    return ctrl, run, repo


def _apipe_run(tmp_path, *more: str) -> int:
    return cli.main(["run", "--feature", FID, "--db", str(tmp_path / "c.db"), *more])


def _resume_line(out: str) -> list[str]:
    (line,) = [x for x in out.splitlines() if x.startswith("resume: ")]
    return shlex.split(line.removeprefix("resume: "))


def test_a_verification_over_the_limit_is_a_stop_not_a_traceback(tmp_path, monkeypatch, capsys):
    """No option: fails on the code before #841, where ``TimeoutExpired`` left ``run_cli``."""
    _run_cli_rig(tmp_path, monkeypatch, "import time; time.sleep(60)", limit=1)
    assert _apipe_run(tmp_path) == 1
    out = capsys.readouterr().out
    assert "STOP owner_decision" in out and "needed: " in out and "resume: apipe run" in out


def test_a_second_run_with_a_higher_limit_succeeds_without_another_worker(tmp_path, monkeypatch, capsys):
    pids = tmp_path / "pids"
    code = ("import os, subprocess, sys, time\n"
            f"if not os.path.exists({str(pids)!r}):\n"  # only the first verification is slow
            "    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"    open({str(pids)!r}, 'a').write(f'{{os.getpid()}} {{child.pid}} ')\n"
            "    child.wait()")
    ctrl, run, _ = _run_cli_rig(tmp_path, monkeypatch, code)
    assert _apipe_run(tmp_path, "--verification-timeout", "10") == 1  # room to start and write the pids under load
    out = capsys.readouterr().out
    assert "limit of 10 s (--verification-timeout)" in out and "it was 10," in out
    for pid in map(int, pids.read_text().split()):  # the whole process group is gone
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)
    assert _rows(ctrl) == (0, 0) and ctrl.failure_attempts(FID) == []
    assert run.implementer.starts == ["M1"]

    assert _apipe_run(tmp_path, "--verification-timeout", "120") == 0, capsys.readouterr()
    assert run.implementer.starts == ["M1", "M2"]  # M2's own worker only: M1 got no second one


@pytest.mark.parametrize("harness", ["claude", "other"])
def test_the_printed_resume_command_runs_as_it_is(tmp_path, monkeypatch, capsys, harness):
    marker = str(tmp_path / "slow once")
    code = ("import os, time\n"
            f"if not os.path.exists({marker!r}):\n"
            f"    open({marker!r}, 'w').close()\n"
            "    time.sleep(60)")
    _run_cli_rig(tmp_path, monkeypatch, code)
    monkeypatch.setitem(belt.ADAPTERS, "other", belt.ADAPTERS["claude"])
    extra = [] if harness == "claude" else ["--harness", harness]
    assert _apipe_run(tmp_path, "--verification-timeout", "5", *extra) == 1
    command = _resume_line(capsys.readouterr().out)
    assert command == ["apipe", "run", "--feature", FID, "--db", str((tmp_path / "c.db").resolve()), *extra,
                       "--verification-timeout", "10"]
    assert cli.main(command[1:]) == 0, capsys.readouterr()


@pytest.mark.parametrize("more, lifetime", [([], 600), (["--verification-timeout", "1000"], 1300)])
def test_the_reservation_lifetime_follows_the_limit_and_no_lease_is_held(tmp_path, monkeypatch, capsys, more, lifetime):
    seen = tmp_path / "seen"
    code = ("import sqlite3\n"
            f"c = sqlite3.connect({str(tmp_path / 'c.db')!r})\n"
            "(life,), = c.execute('SELECT expires_at - reserved_at FROM verification_reservations')\n"
            "(leases,), = c.execute(\"SELECT COUNT(*) FROM leases WHERE status = 'ACTIVE'\")\n"
            f"open({str(seen)!r}, 'a').write(f'{{round(life)}}:{{leases}} ')")
    _run_cli_rig(tmp_path, monkeypatch, code)
    assert _apipe_run(tmp_path, *more) == 0, capsys.readouterr()
    assert set(seen.read_text().split()) == {f"{lifetime}:0"}


@pytest.mark.parametrize("value", ["0", "-1", "1.5", "1e3", "1_000", "abc", "", "86401", "9" * 5000])
def test_a_limit_that_is_not_a_whole_number_in_range_is_a_usage_error(monkeypatch, capsys, value):
    monkeypatch.setattr(belt, "run_cli", lambda args: pytest.fail("the run must not start"))
    with pytest.raises(SystemExit) as refused:
        cli.main(["run", "--feature", FID, f"--verification-timeout={value}"])
    assert refused.value.code == 2
    assert "--verification-timeout" in capsys.readouterr().err


@pytest.mark.parametrize("argv, limit", [([], None), (["--verification-timeout", "1"], 1),
                                         (["--verification-timeout", "86400"], 86400)])
def test_the_limit_reaches_the_run(monkeypatch, argv, limit):
    got = []
    monkeypatch.setattr(belt, "run_cli", lambda args: got.append(args.verification_timeout) or 0)
    assert cli.main(["run", "--feature", FID, *argv]) == 0
    assert got == [limit]


def _leaving(tmp_path, monkeypatch, place: str, names=("leftover.txt",)):
    """``apipe run`` over the place's rig: its slow verification creates ``names``, then outlasts the limit."""
    rig, nth = PLACES[place][:2]
    args = ("DEFECTS_FOUND", "APPROVED") if rig is _repair_rig else ()
    ctrl, run, repo = _run_cli_rig(tmp_path, monkeypatch, "pass", made_rig=rig(tmp_path, *args))
    quick, seen = run.verifier.plan, []
    slow = f"import time\nfor n in {list(names)!r}: open(n, 'w').close()\ntime.sleep(120)"

    def plan(*a):
        seen.append(1)
        planned = quick(*a)
        return dict(planned, command_argv=_command(slow)) if len(seen) == nth else planned

    run.verifier.plan = plan
    return ctrl, run, repo


@pytest.mark.parametrize("place", PLACES)
def test_files_left_by_a_timed_out_command_stop_again_without_a_charge(tmp_path, monkeypatch, capsys, place):
    milestone, verified, workers = PLACES[place][2:]
    ctrl, run, repo = _leaving(tmp_path, monkeypatch, place)
    assert _apipe_run(tmp_path, "--verification-timeout", "10") == 1
    out = capsys.readouterr().out
    assert f"STOP owner_decision: feature {FID} milestone {milestone}:" in out, out
    assert "remove or stash these files" in out and "'leftover.txt'" in out
    charged, started = _charged(ctrl), list(run.implementer.starts)
    assert run.verifier.milestones == verified

    for _ in range(2):  # the mark stays while the worktree stays dirty
        assert _apipe_run(tmp_path, "--verification-timeout", "120") == 1
        out = capsys.readouterr().out
        assert f"STOP owner_decision: feature {FID} milestone {milestone}:" in out, out
        assert "was not run again" in out and "'leftover.txt'" in out
        assert _resume_line(out)[-2:] == ["--verification-timeout", "120"]
        assert _charged(ctrl) == charged and _rows(ctrl) == (0, 0) and run.implementer.starts == started
        assert (repo / "leftover.txt").exists()  # never deleted by the pipeline

    (repo / "leftover.txt").unlink()
    assert _apipe_run(tmp_path, "--verification-timeout", "120") == 0, capsys.readouterr()
    assert run.implementer.starts == workers


def test_the_stop_names_ten_of_the_files_left(tmp_path, monkeypatch, capsys):
    names = [f"left{n:02}.txt" for n in range(13)]
    _leaving(tmp_path, monkeypatch, "milestone", names)
    assert _apipe_run(tmp_path, "--verification-timeout", "10") == 1
    (needed,) = [x for x in capsys.readouterr().out.splitlines() if x.startswith("needed: ")]
    assert [n for n in names if n in needed] == names[:10] and "and 3 more" in needed


def test_a_dirty_worktree_without_the_mark_is_a_failed_attempt_as_before(tmp_path):
    ctrl, run, repo = _rig(tmp_path, stop_worker_at=2)
    start = run.implementer.start

    def start_and_litter(*a):
        started = start(*a)
        (repo / "stray.txt").write_text("x")
        return started

    run.implementer.start = start_and_litter
    with pytest.raises(_Stop):  # the retry starts a second worker
        run.run(FID)
    (attempt,) = ctrl.failure_attempts(FID, "M1")
    assert "dirty_worktree_cannot_verify" in str(attempt) or "clean git worktree" in str(attempt), attempt


def _refusal(code: str) -> belt.ControllerError:
    return belt.ControllerError(code, "$", "e", "o", category="ACCEPTANCE_GAP", retryable=True)


@pytest.mark.parametrize("later", ["passed", "failed", "refused", "new_head"])
def test_the_mark_is_cleared_by_any_other_result_or_a_new_head(tmp_path, later):
    ctrl, run, _ = _rig(tmp_path)
    run.fid, run.st = FID, {}
    f, m, plan = ctrl.get_feature(FID), {"id": "M1"}, {"command_argv": ["verify"]}
    results: list = []

    def verify(*a, **k):
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    ctrl.run_independent_milestone_verification = verify
    dirty = _refusal("dirty_worktree_cannot_verify")
    results += [subprocess.TimeoutExpired(["verify"], 1), dirty]
    for refused in (False, True):
        with pytest.raises(belt._VerificationTimedOut) as hit:
            run._execute(f, m, {}, plan)
        assert hit.value.refused is refused

    if later == "new_head":
        run.st["timed_out"]["M1"]["head"] = "0" * 40
        run.ctl.get_product_direction = lambda fid: {"required": True, "state": "pending"}  # ends the step
        run._step(f)
    else:
        results.append({"passed": {}, "failed": _refusal("verification_command_failed"),
                        "refused": _refusal("verification_writer_active")}[later])
        run._execute(f, m, {}, plan)
    assert run._load()["timed_out"] == {}
    results.append(dirty)
    assert "dirty_worktree_cannot_verify" in run._execute(f, m, {}, plan)["output"]


@pytest.mark.parametrize("seconds, suggested", [(86400, None), (50000, "86400"), (7, "14")])
def test_the_upper_bound_is_not_suggested_again(tmp_path, seconds, suggested):
    ctrl, run, _ = _rig(tmp_path)
    run.fid, run.st = FID, {}
    ctrl._verification_timeout = seconds
    result = run._verification_timeout_stop(belt._VerificationTimedOut("M1", seconds))
    resume = _resume_line("\n".join(result.render()))
    assert resume[-2:] == (["--verification-timeout", suggested] if suggested else ["--feature", FID])
    assert ("a higher limit cannot help" in result.decision.needed) is (suggested is None)


def test_the_resume_command_keeps_the_wait_hours_and_json(tmp_path, monkeypatch, capsys):
    _run_cli_rig(tmp_path, monkeypatch, "import time; time.sleep(60)", limit=1)
    options = ["--worker-wait-hours", "6.0", "--ci-wait-hours", "0.5", "--json"]
    assert _apipe_run(tmp_path, *options) == 1
    resume = shlex.split(json.loads(capsys.readouterr().out)["decision"]["evidence"]["resume"])
    assert resume == ["apipe", "run", "--feature", FID, "--db", str((tmp_path / "c.db").resolve()), *options,
                      "--verification-timeout", "2"]
