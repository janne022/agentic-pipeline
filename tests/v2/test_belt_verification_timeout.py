"""A verification over its time limit stops ``apipe run`` with a typed reason (#841).

Real git repositories, Belt, Controller and ``run_cli``; the verify commands are real processes under short limits.
Fakes: the model, QA, CI and merge (the rigs of the other belt tests).
"""
from __future__ import annotations

import os
import shlex
import subprocess
import sys
from types import SimpleNamespace

import pytest

from agentic_pipeline import belt, cli
from test_belt_failed_ci import FIX, _fix_rig
from test_belt_repair import _repair_rig
from test_belt_reverify import ATTESTING, FID, _rig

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


def _run_cli_rig(tmp_path, monkeypatch, code: str, *, limit: float | None = None):
    """``apipe run`` over a rig whose every verification runs ``code``."""
    ctrl, run, repo = _rig(tmp_path)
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
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(3)'])\n"
            f"open({str(pids)!r}, 'a').write(f'{{os.getpid()}} {{child.pid}} ')\n"
            "child.wait()")
    ctrl, run, _ = _run_cli_rig(tmp_path, monkeypatch, code)
    assert _apipe_run(tmp_path, "--verification-timeout", "1") == 1
    out = capsys.readouterr().out
    assert "limit of 1 s (--verification-timeout)" in out and "this run used 1," in out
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
