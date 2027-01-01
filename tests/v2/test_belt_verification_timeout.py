"""A verification over its time limit stops ``apipe run`` with a typed reason (#841).

Real git repositories, Belt, Controller and ``run_cli``; the verify commands are real processes under short limits.
Fakes: the model, QA, CI and merge (the rigs of the other belt tests).
"""
from __future__ import annotations

import json
import multiprocessing
import os
import shlex
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from agentic_pipeline import belt, cli, testing_contracts
from agentic_pipeline.controller import _git_source_is_current
from test_belt_failed_ci import FIX, _fix_rig
from test_belt_repair import _repair_rig, _time_passes
from test_belt_reverify import ATTESTING, FID, TEST_REPO, _rig, _Stop, _two_milestones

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


def _leaving(tmp_path, monkeypatch, place: str, names=("leftover.txt",), *, then: str = "", prepare=None):
    """``apipe run`` over the place's rig: its slow verification creates ``names`` and runs ``then``, then
    outlasts the limit."""
    rig, nth = PLACES[place][:2]
    args = ("DEFECTS_FOUND", "APPROVED") if rig is _repair_rig else ()
    more = {} if prepare is None else {"prepare": prepare}
    ctrl, run, repo = _run_cli_rig(tmp_path, monkeypatch, "pass", made_rig=rig(tmp_path, *args, **more))
    quick, seen = run.verifier.plan, []
    slow = (f"import os, time\nfor n in {list(names)!r}:\n"
            "    os.makedirs(os.path.dirname(n) or '.', exist_ok=True)\n"
            f"    open(n, 'w').close()\n{then}\ntime.sleep(120)")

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
    for refused in ("", "dirty_worktree_cannot_verify"):
        with pytest.raises(belt._VerificationTimedOut) as hit:
            run._execute(f, m, {}, plan)
        assert hit.value.refused == refused

    if later == "new_head":
        run.st["timed_out"]["M1"]["head"] = "0" * 40
        run.ctl.get_product_direction = lambda fid: {"required": True, "state": "pending"}  # ends the step
        run._step(f)
    else:
        results.append({"passed": {}, "failed": _refusal("verification_command_failed"),
                        "refused": _refusal("verification_supervision_unsupported")}[later])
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


def _ignoring_pyc(repo):
    (repo / ".gitignore").write_text("*.pyc\n")


def _stop_of(capsys, milestone: str) -> str:
    out = capsys.readouterr().out
    assert f"STOP owner_decision: feature {FID} milestone {milestone}:" in out, out
    return out


def _run_again(tmp_path) -> int:
    return _apipe_run(tmp_path, "--verification-timeout", "120")


def _restore(repo, path: str) -> None:
    subprocess.run(["git", "checkout", "-q", "HEAD", "--", path], cwd=repo, check=True)


MODIFIED, DELETED = "skills/testing-unit/SKILL.md", "skills/testing-security/SKILL.md"
# name of the case: the file the timed-out command touches, what it does to it, the refusal of the next run
LEFT = {
    "features": ("features/left.txt", "new", "frozen_oracle_modified"),
    "skills": ("skills/left.txt", "new", "frozen_oracle_modified"),
    "contracts": ("contracts/out.json", "new", "frozen_oracle_modified"),
    "modified": (MODIFIED, "modified", "frozen_oracle_modified"),
    "deleted": (DELETED, "deleted", "frozen_oracle_modified"),
    "ignored": ("features/__pycache__/m.pyc", "ignored", "frozen_oracle_modified"),
    "extension": (".apipe/steps/left.md", "new", "frozen_oracle_modified"),
    "root_with_newline": ("left dir/new\nline.txt", "new", "dirty_worktree_cannot_verify"),
}


@pytest.mark.parametrize("place", ["milestone", "earlier_milestone", "targeted_after_repair"])
@pytest.mark.parametrize("case", LEFT)
def test_a_file_left_in_a_frozen_folder_stops_again_and_is_named(tmp_path, monkeypatch, capsys, place, case):
    path, kind, code = LEFT[case]
    milestone, _verified, workers = PLACES[place][2:]
    names = [path] if kind in ("new", "ignored") else []
    then = {"modified": f"open({path!r}, 'a').write('changed')", "deleted": f"os.remove({path!r})"}.get(kind, "")
    ctrl, run, repo = _leaving(tmp_path, monkeypatch, place, names, then=then, prepare=_ignoring_pyc)
    assert _apipe_run(tmp_path, "--verification-timeout", "10") == 1
    out = _stop_of(capsys, milestone)
    assert repr(path) in out, out
    assert ("git stash does not remove git-ignored files; delete these: " + repr(path) in out) is (kind == "ignored")
    charged, started = _charged(ctrl), list(run.implementer.starts)

    for _ in range(2):
        assert _run_again(tmp_path) == 1
        out = _stop_of(capsys, milestone)
        assert f"refused ({code})" in out and repr(path) in out, out
        assert _charged(ctrl) == charged and _rows(ctrl) == (0, 0) and run.implementer.starts == started

    if kind in ("modified", "deleted"):
        _restore(repo, path)
    else:
        (repo / path).unlink()
    assert _run_again(tmp_path) == 0, capsys.readouterr()
    assert run.implementer.starts == workers


@pytest.mark.parametrize("place", ["milestone_after_ci_fix", "earlier_after_ci_fix"])
def test_a_tracked_file_left_after_a_ci_fix_is_the_timeout_stop(tmp_path, monkeypatch, capsys, place):
    milestone, _verified, workers = PLACES[place][2:]
    ctrl, run, repo = _leaving(tmp_path, monkeypatch, place, [], then=f"open({MODIFIED!r}, 'a').write('x')")
    assert _apipe_run(tmp_path, "--verification-timeout", "10") == 1
    _stop_of(capsys, milestone)
    charged, started = _charged(ctrl), list(run.implementer.starts)
    assert _run_again(tmp_path) == 1
    assert "refused (frozen_oracle_modified)" in _stop_of(capsys, milestone)
    assert _charged(ctrl) == charged and run.implementer.starts == started
    _restore(repo, MODIFIED)
    assert _run_again(tmp_path) == 0, capsys.readouterr()
    assert run.implementer.starts == workers


@pytest.mark.parametrize("folder", ["", "features/"])
def test_a_name_that_is_not_utf8_is_named_escaped_without_a_traceback(tmp_path, monkeypatch, capsys, folder):
    ctrl, run, repo = _leaving(tmp_path, monkeypatch, "milestone", [],
                               then=f"open(os.fsencode({folder!r}) + b'bad\\xff', 'w').close()")
    if folder:
        (repo / "features").mkdir(exist_ok=True)  # git keeps no empty folder
    assert _apipe_run(tmp_path, "--verification-timeout", "10", "--json") == 1
    decision = json.loads(capsys.readouterr().out)["decision"]
    assert f"'{folder}bad\\udcff'" in decision["needed"], decision
    assert decision["evidence"]["dirty_paths"] == [f"{folder}bad\\udcff"]
    charged, started = _charged(ctrl), list(run.implementer.starts)
    assert _run_again(tmp_path) == 1
    assert f"'{folder}bad\\udcff'" in _stop_of(capsys, "M1")
    assert _charged(ctrl) == charged and run.implementer.starts == started
    os.unlink(os.fsencode(repo) + b"/" + os.fsencode(folder) + b"bad\xff")
    assert _run_again(tmp_path) == 0, capsys.readouterr()


def test_a_deleted_receipt_of_an_earlier_milestone_stops_again_with_its_content(tmp_path, monkeypatch, capsys):
    """M2's verification removes M1's receipt: the next run would refuse M2 for an unverified dependency."""
    then = ("import glob, json, subprocess\n"
            "head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip()\n"
            "for f in glob.glob('.apipe/artifacts/controller/M1-*.json'):\n"
            "    if json.load(open(f))['head_sha'] == head:\n"  # the receipt of this head: the one that counts
            "        os.rename(f, '../moved'); open('../name', 'w').write(f)")
    ctrl, run, repo = _leaving(tmp_path, monkeypatch, "targeted_after_repair", [], then=then)
    assert _apipe_run(tmp_path, "--verification-timeout", "10") == 1
    path, content = (tmp_path / "name").read_text(), (tmp_path / "moved").read_text()
    out = _stop_of(capsys, "M2")
    assert f"restore the verification receipt {path!r}" in out and content in out, out
    charged, started = _charged(ctrl), list(run.implementer.starts)
    assert _run_again(tmp_path) == 1
    assert "refused (milestone_dependency_unsatisfied)" in _stop_of(capsys, "M2")
    assert _charged(ctrl) == charged and run.implementer.starts == started
    (repo / path).write_text(content)
    assert _run_again(tmp_path) == 0, capsys.readouterr()


@pytest.mark.parametrize("change", ["committed", "contract"])
def test_a_commit_or_another_contract_ends_the_mark(tmp_path, monkeypatch, capsys, change):
    """A committed change of the frozen harness is handled as without a timeout: a failed attempt."""
    ctrl, run, repo = _leaving(tmp_path, monkeypatch, "milestone", [MODIFIED + ".new"])
    assert _apipe_run(tmp_path, "--verification-timeout", "10") == 1
    capsys.readouterr()
    state_file = tmp_path / "belt" / f"{FID}.json"
    if change == "committed":
        subprocess.run(["git", "add", "."], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "harness"], cwd=repo, check=True)
    else:
        state = json.loads(state_file.read_text())
        state["timed_out"]["M1"]["contract"] = "0" * 64
        state_file.write_text(json.dumps(state))
    run.implementer.start = lambda *a: (_ for _ in ()).throw(_Stop())  # the retry would start a worker
    with pytest.raises(_Stop):
        _run_again(tmp_path)
    (attempt,) = ctrl.failure_attempts(FID, "M1")
    assert "frozen_oracle_modified" in str(attempt) or "frozen harness" in str(attempt), attempt
    assert json.loads(state_file.read_text())["timed_out"] == {}
    assert ctrl.get_feature(FID)["milestones"]["M1"]["state"] != "VERIFIED"


@pytest.mark.parametrize("failing", ["_strategy", "plan"])
def test_a_plan_that_a_left_file_breaks_is_the_timeout_stop(tmp_path, monkeypatch, capsys, failing):
    ctrl, run, repo = _leaving(tmp_path, monkeypatch, "milestone")
    assert _apipe_run(tmp_path, "--verification-timeout", "10") == 1
    capsys.readouterr()
    charged = _charged(ctrl)

    def broken(real):
        def call(*a, **k):
            if (repo / "leftover.txt").exists():
                raise testing_contracts.ContractError("UNMAPPABLE_CASE", "$.case_ids", "a test file", "x")
            return real(*a, **k)
        return call

    if failing == "plan":
        run.verifier.plan = broken(run.verifier.plan)
    else:
        monkeypatch.setattr(belt.Belt, "_strategy", broken(belt.Belt._strategy))
    assert _run_again(tmp_path) == 1
    assert "refused (UNMAPPABLE_CASE)" in _stop_of(capsys, "M1")
    assert _charged(ctrl) == charged and run.implementer.starts == ["M1"]
    (repo / "leftover.txt").unlink()
    assert _run_again(tmp_path) == 0, capsys.readouterr()


@pytest.mark.parametrize("code", belt.LEFTOVER_REFUSALS + ("verification_supervision_unsupported",))
def test_which_refusals_are_the_timeout_stop_while_a_file_is_left(tmp_path, code):
    """Another refusal is not caused by a file: it is filed as before, and the mark stays for the file."""
    ctrl, run, repo = _rig(tmp_path)
    run.fid, f = FID, ctrl.get_feature(FID)
    mark = {"head": f["head_sha"], "contract": f["contract_sha256"], "seconds": 1}
    run.st = {"timed_out": {"M1": dict(mark)}}
    (repo / "left.txt").write_text("x")

    def verify(*a, **k):
        raise _refusal(code)

    ctrl.run_independent_milestone_verification = verify
    if code in belt.LEFTOVER_REFUSALS:
        with pytest.raises(belt._VerificationTimedOut) as hit:
            run._execute(f, {"id": "M1"}, {}, {"command_argv": ["verify"]})
        assert hit.value.refused == code
    else:
        assert code in run._execute(f, {"id": "M1"}, {}, {"command_argv": ["verify"]})["output"]
    assert run.st["timed_out"] == {"M1": mark}


def test_more_files_than_one_git_call_takes_are_still_told_apart(tmp_path):
    ctrl, _, repo = _rig(tmp_path, prepare=_ignoring_pyc)
    names = [f"features/c{n:04}.pyc" for n in range(1203)]
    (repo / "features").mkdir(exist_ok=True)
    for name in names:
        (repo / name).write_text("x")
    left = ctrl.verification_leftovers(FID)
    assert left["ignored"] == names and left["lost"] == []


def test_a_name_that_is_not_utf8_is_dirty_for_every_caller_of_the_source_check(tmp_path):
    ctrl, _, repo = _rig(tmp_path)
    head = ctrl.get_feature(FID)["head_sha"]
    assert _git_source_is_current(repo, head)
    with open(os.fsencode(repo) + b"/bad\xff", "wb"):
        pass
    assert _git_source_is_current(repo, head) is False


# -- with #820: a held worktree and one run per feature ---------------------------------------------

def _state(tmp_path) -> bytes:
    return (tmp_path / "belt" / f"{FID}.json").read_bytes()


def _other_writer(ctrl, repo):
    """A writer lease of another feature on the same worktree."""
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    state = ctrl.create_feature("feat-other", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key="create-other")
    ctrl.approve_contract("feat-other", contract=_two_milestones(), approver="planner",
                          expected_revision=state["revision"], idempotency_key="approve-other")
    ctrl.record_spec_verification("feat-other", verifier="spec-verifier", planner="planner", verdict="ACCEPTED",
                                  contract_hash=ctrl.get_feature("feat-other")["contract_sha256"], findings=["ok"])
    ctrl.acquire_lease("feat-other", "M1", worker_id="other", run_id="other", expected_revision=ctrl.get_feature("feat-other")["revision"],
                       idempotency_key="lease-other")


HOLDERS = {
    "worktree_verification_in_progress": lambda ctrl, repo: ctrl._reserve_verification("feat-other", "M9", str(repo)),
    "verification_writer_active": _other_writer,
}


@pytest.mark.parametrize("place", ["milestone", "earlier_milestone"])
@pytest.mark.parametrize("code", HOLDERS)
def test_a_held_worktree_waits_and_keeps_the_timeout_mark(tmp_path, monkeypatch, capsys, code, place):
    milestone = PLACES[place][2]
    ctrl, run, repo = _leaving(tmp_path, monkeypatch, place)
    assert _apipe_run(tmp_path, "--verification-timeout", "10") == 1
    _stop_of(capsys, milestone)
    charged, started, mark = _charged(ctrl), list(run.implementer.starts), json.loads(_state(tmp_path))["timed_out"]
    assert list(mark) == [milestone]
    HOLDERS[code](ctrl, repo)
    for _ in range(2):
        assert _run_again(tmp_path) == 3
        out = capsys.readouterr().out
        assert f"WAITING: {code}" in out and "STOP" not in out, out
        assert _charged(ctrl) == charged and run.implementer.starts == started
        assert json.loads(_state(tmp_path))["timed_out"] == mark

    _time_passes(monkeypatch, 100_000)  # the holder's time is over
    assert _run_again(tmp_path) == 1
    out = _stop_of(capsys, milestone)
    assert "refused (dirty_worktree_cannot_verify)" in out and "'leftover.txt'" in out
    assert _charged(ctrl) == charged and run.implementer.starts == started
    (repo / "leftover.txt").unlink()
    assert _run_again(tmp_path) == 0, capsys.readouterr()


def test_the_resume_line_runs_at_once_and_a_second_run_during_it_changes_nothing(tmp_path, monkeypatch, capsys):
    ctrl, run, _ = _leaving(tmp_path, monkeypatch, "milestone", names=())
    assert _apipe_run(tmp_path, "--verification-timeout", "10") == 1
    resume = _resume_line(_stop_of(capsys, "M1"))
    real, seen = belt.Belt._execute, []

    def execute(self, *a):
        if not seen:
            before = _state(tmp_path)
            assert json.loads(before)["timed_out"]
            seen.append(_apipe_run(tmp_path))
            assert "run_in_progress" in capsys.readouterr().err
            assert _state(tmp_path) == before
        return real(self, *a)

    monkeypatch.setattr(belt.Belt, "_execute", execute)
    assert resume[:2] == ["apipe", "run"]
    assert cli.main(resume[1:]) == 0, capsys.readouterr()  # no run_in_progress: the stopped run holds no lock
    assert seen == [2]
    assert run.implementer.starts == ["M1", "M2"]


def test_a_run_killed_while_verifying_again_leaves_the_mark_and_the_files_are_still_named(tmp_path, monkeypatch,
                                                                                          capsys):
    ctrl, run, repo = _run_cli_rig(tmp_path, monkeypatch, "pass")
    quick, started = run.verifier.plan, tmp_path / "started"
    slow = "import time; time.sleep(600)"
    leaving = f"import time; open('leftover.txt', 'w').close(); open({str(started)!r}, 'w').close(); time.sleep(600)"
    commands = [slow, leaving]  # the first run times out, the second is killed

    def plan(*a):
        planned = quick(*a)
        return dict(planned, command_argv=_command(commands.pop(0))) if commands else planned

    run.verifier.plan = plan
    assert _apipe_run(tmp_path, "--verification-timeout", "1") == 1
    _stop_of(capsys, "M1")
    charged, mark = _charged(ctrl), json.loads(_state(tmp_path))["timed_out"]

    killed = multiprocessing.get_context("fork").Process(target=_run_again, args=(tmp_path,))
    killed.start()
    meta, deadline = {}, time.monotonic() + 120
    while not (started.exists() and "pid" in meta):
        assert killed.is_alive() and time.monotonic() < deadline
        time.sleep(0.05)
        with ctrl._connect() as conn:
            row = conn.execute("SELECT metadata_json FROM verification_runs").fetchone()
        meta = json.loads(row[0]) if row else {}
    killed.kill()
    killed.join()
    group = os.getpgid(meta["pid"])
    assert group != os.getpgrp()
    os.killpg(group, signal.SIGKILL)  # the verifier the killed run left

    assert _run_again(tmp_path) == 3  # the killed run's reservation
    assert "WAITING: worktree_verification_in_progress" in capsys.readouterr().out
    assert json.loads(_state(tmp_path))["timed_out"] == mark and _charged(ctrl) == charged
    _time_passes(monkeypatch, 3600)
    assert _run_again(tmp_path) == 1
    out = _stop_of(capsys, "M1")
    assert "refused (dirty_worktree_cannot_verify)" in out and "'leftover.txt'" in out
    assert _charged(ctrl) == charged and run.implementer.starts == ["M1"]
    (repo / "leftover.txt").unlink()
    assert _run_again(tmp_path) == 0, capsys.readouterr()
    assert run.implementer.starts == ["M1", "M2"] and _rows(ctrl) == (0, 0)  # the next writer removed the dead row
