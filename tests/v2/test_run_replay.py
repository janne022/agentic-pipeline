"""A second or restarted `apipe run` neither crashes nor costs an attempt (#820).

Real Controller and real Belt on real git commits; the model, QA, CI and merge are the fakes of the belt tests.
"""
from __future__ import annotations

import json
import multiprocessing
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import _controller_verification
from agentic_pipeline._controller_base import _payload_digest
from agentic_pipeline.controller import ControllerError
from test_belt_failed_ci import FIX, _fix_rig
from test_belt_repair import _repair_rig, _time_passes
from test_belt_reverify import FID, ROOT, _rig
from test_controller import TEST_REPO, _controller, _init_git_repo
from test_verification_reservation import _ready_to_verify, _reservations, _setup, _verify_kwargs
from test_verify_slug_cases import _contract

TESTS_DIR = Path(__file__).resolve().parents[1]
ROUTED, DISPATCHED = "MODEL_ROUTED", "MODEL_DISPATCH_ROUTED"  # g0:allow:secrets journal event names, not credentials


class _Crash(Exception):
    """The belt process ends here."""


def _events(ctrl, name, fid=FID):
    return [e for e in ctrl.list_events(fid) if e["event_type"] == name]


def _route(ctrl, **kw):
    args = {"surfaces": ["api"], "rationale": "r", "idempotency_key": "route-1", **kw}
    return ctrl.resolve_milestone_routing(FID, args.pop("milestone", "M1"), **args)


def _dispatch(ctrl, **kw):
    args = {"milestone": "M1", "routing": {"resolved_model": "m"}, "run_id": "run-1", "lease_id": "l1",
            "idempotency_key": "dispatch-1", **kw}
    return ctrl.record_dispatch_routing(FID, args.pop("milestone"), args.pop("routing"), **args)


# -- 1: a repeated key -------------------------------------------------------------------------

def test_a_repeated_routing_key_returns_the_recorded_decision(tmp_path):
    ctrl, _, _ = _rig(tmp_path)
    first, sent = _route(ctrl), _dispatch(ctrl)
    revision = ctrl.get_feature(FID)["revision"]
    assert _route(ctrl) == first and _dispatch(ctrl) == sent
    assert len(_events(ctrl, ROUTED)) == 1 and len(_events(ctrl, DISPATCHED)) == 1
    assert ctrl.get_feature(FID)["revision"] == revision
    with ctrl._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM model_selections").fetchone()[0] == 1


@pytest.mark.parametrize("other", [{"milestone": "M2"}, {"rationale": "x"}, {"requested_tier": "strong"},
                                   {"surfaces": ["ui"]}, {"risk_scores": {"novelty": 1}},
                                   {"user_override": {"tier": "standard"}}, {"allowlist": {"provider": "codex"}}])
def test_a_routing_key_with_other_content_is_refused(tmp_path, other):
    ctrl, _, _ = _rig(tmp_path)
    _route(ctrl)
    with pytest.raises(ControllerError) as refused:
        _route(ctrl, **other)
    assert refused.value.code == "idempotency_payload_conflict"
    assert len(_events(ctrl, ROUTED)) == 1


@pytest.mark.parametrize("other", [{"milestone": "M2"}, {"routing": {"resolved_model": "n"}}, {"run_id": "run-2"},
                                   {"lease_id": "l2"}])
def test_a_dispatch_key_with_other_content_is_refused(tmp_path, other):
    ctrl, _, _ = _rig(tmp_path)
    _dispatch(ctrl)
    with pytest.raises(ControllerError) as refused:
        _dispatch(ctrl, **other)
    assert refused.value.code == "idempotency_payload_conflict"
    assert len(_events(ctrl, DISPATCHED)) == 1


def _call_at_the_barrier(db, call, content, barrier, out):
    ctrl = _controller().Controller(Path(db))
    barrier.wait(timeout=600)
    try:
        if call == "route":
            out.put(("ok", _route(ctrl, rationale=content)["selection_id"]))
        else:
            out.put(("ok", _dispatch(ctrl, run_id=content)["resolved_model"]))
    except ControllerError as exc:
        out.put(("refused", exc.code))
    except sqlite3.Error as exc:  # reported to the parent, which fails on it
        out.put(("raised", repr(exc)))


@pytest.mark.parametrize("call", ["route", "dispatch"])
@pytest.mark.parametrize("same", [True, False])
def test_two_processes_with_one_key_record_one_decision(tmp_path, call, same):
    ctrl, _, _ = _rig(tmp_path)
    mp = multiprocessing.get_context("spawn")
    barrier, out = mp.Barrier(2), mp.Queue()
    procs = [mp.Process(target=_call_at_the_barrier, args=(str(tmp_path / "c.db"), call, content, barrier, out))
             for content in ("one", "one" if same else "two")]
    for p in procs:
        p.start()
    answers = sorted(out.get(timeout=600) for _ in procs)
    for p in procs:
        p.join(timeout=600)
    assert len(_events(ctrl, ROUTED if call == "route" else DISPATCHED)) == 1
    if same:
        assert [a[0] for a in answers] == ["ok", "ok"] and answers[0] == answers[1], answers
    else:
        assert answers[0][0] == "ok" and answers[1] == ("refused", "idempotency_payload_conflict"), answers


# -- 2: a belt that died between the journal and its own state ------------------------------------

def _die_after(ctrl, name, marker):
    """``ctrl.name`` journals, then the belt process ends, at the first call whose key holds ``marker``."""
    real, died = getattr(ctrl, name), []

    def call(*args, **kw):
        out = real(*args, **kw)
        if not died and marker in str(kw.get("idempotency_key")):
            died.append(1)
            raise _Crash(name)
        return out

    setattr(ctrl, name, call)
    return died


@pytest.mark.parametrize("call", ["resolve_milestone_routing", "record_dispatch_routing"])
@pytest.mark.parametrize("site", ["work", "repair", "ci-fix"])
def test_a_restart_goes_on_with_the_recorded_decision(tmp_path, site, call):
    if site == "work":
        ctrl, run, _ = _rig(tmp_path)
        marker, starts = f"belt-{FID}-M1-", ["M1", "M2"]
    elif site == "repair":
        ctrl, run, _ = _repair_rig(tmp_path, "DEFECTS_FOUND", "APPROVED")
        marker, starts = "-repair-", ["M1", "M2", "repair"]
    else:
        ctrl, run, _ = _fix_rig(tmp_path)
        marker, starts = "-cifix-", ["M1", "M2", FIX]
    died = _die_after(ctrl, call, marker)
    with pytest.raises(_Crash):
        run.run(FID)
    result = run.run(FID)
    assert died and result.outcome == "merge_decision", result.render()
    assert run.implementer.starts == starts
    name = ROUTED if call == "resolve_milestone_routing" else DISPATCHED
    mine = [e for e in _events(ctrl, name) if marker in e["idempotency_key"]]
    assert len(mine) == 1, mine
    assert len(_events(ctrl, ROUTED)) == len(starts)  # no second selection anywhere


def test_a_ci_fix_lease_that_ran_out_after_the_dispatch_record_is_taken_over(tmp_path, monkeypatch):
    ctrl, run, _ = _fix_rig(tmp_path, commit_fix=False)
    _die_after(ctrl, "record_dispatch_routing", "-cifix-")
    with pytest.raises(_Crash):
        run.run(FID)
    _time_passes(monkeypatch, run.lease_ttl_seconds + 60)
    assert ctrl.expire_leases()
    result = run.run(FID)
    assert result.outcome == "decision" and "no new pushed commit" in result.decision.evidence["summary"], result.render()
    assert len([e for e in _events(ctrl, ROUTED) if "-cifix-" in e["idempotency_key"]]) == 1
    assert run.implementer.starts == ["M1", "M2", FIX]


# -- 2: a CI fix whose run id cannot be used again gets a new one ------------------------------------

def _retries_commit_nothing(worker):
    """The milestone worker commits once per milestone; a later run of it pushes nothing new."""
    start = worker.start

    def again(task, role, context, ownership):
        if context.startswith("You are fixing failed CI") or task["milestone_id"] not in worker.starts:
            return start(task, role, context, ownership)
        if task["run_id"] not in worker.runs:
            worker.starts.append(task["milestone_id"])
            worker.runs[task["run_id"]] = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=worker.worktree, text=True).strip()
        return {"run_id": task["run_id"], "milestone_id": task["milestone_id"]}

    worker.start = again


def _fix_leases(ctrl):
    return [e for e in _events(ctrl, "MILESTONE_LEASE_ACQUIRED")  # g0:allow:secrets journal event name
            if "-cifix-" in e["idempotency_key"]]


def _crash_at_the_fix_lease(ctrl, run, monkeypatch):
    """The belt dies right after the controller leased the milestone to a CI fix, and that lease runs out."""
    real = ctrl.acquire_lease
    _die_after(ctrl, "acquire_lease", "-cifix-")
    with pytest.raises(_Crash):
        run.run(FID)
    ctrl.acquire_lease = real
    _time_passes(monkeypatch, run.lease_ttl_seconds + 60)
    assert ctrl.expire_leases()


@pytest.mark.parametrize("crashes", [1, 2])
def test_a_ci_fix_whose_unsaved_lease_ran_out_gets_a_new_run(tmp_path, monkeypatch, crashes):
    ctrl, run, _ = _fix_rig(tmp_path)
    _retries_commit_nothing(run.implementer)
    for _ in range(crashes):
        _crash_at_the_fix_lease(ctrl, run, monkeypatch)
    result = run.run(FID)
    assert result.outcome == "merge_decision", result.render()
    assert run.implementer.starts == ["M1", "M2", *["M2"] * crashes, FIX]  # one retry per crash, one fix worker
    assert len({e["run_id"] for e in _fix_leases(ctrl)}) == len(_fix_leases(ctrl)) == crashes + 1
    assert len(ctrl.failure_attempts(FID)) == 1  # the crashes are charged no attempt


def test_the_third_ci_fix_run_lost_before_its_worker_ends_the_fix_of_the_head(tmp_path, monkeypatch):
    """#826: a run lost between its lease and its worker is free twice; from the third on no fix worker starts."""
    ctrl, run, _ = _fix_rig(tmp_path)
    _retries_commit_nothing(run.implementer)
    for _ in range(3):
        _crash_at_the_fix_lease(ctrl, run, monkeypatch)
    for _ in range(2):  # the same stop again
        result = run.run(FID)
        assert result.outcome == "decision" and result.decision.reason == "budget_exhausted", result.render()
        assert "killed with its run 3 times" in "\n".join(result.render())
        assert run.implementer.starts == ["M1", "M2", "M2", "M2", "M2"]  # the retries; no fix worker


def test_the_lease_of_an_ordinary_retry_is_not_taken_for_the_ci_fix(tmp_path, monkeypatch):
    ctrl, run, _ = _fix_rig(tmp_path)
    _retries_commit_nothing(run.implementer)
    _crash_at_the_fix_lease(ctrl, run, monkeypatch)
    observe, alive = run.implementer.observe, [True]
    run.implementer.observe = lambda w: ({"state": "running", "waiting_on": "the retry works"}
                                         if alive and "cifix" not in w["run_id"] else observe(w))
    for _ in range(2):
        result = run.run(FID)
        assert result.outcome == "waiting" and "the retry works" in result.waiting_on, result.render()
    assert run.implementer.starts == ["M1", "M2", "M2"] and len(_fix_leases(ctrl)) == 1  # no second worker
    alive.clear()
    assert run.run(FID).outcome == "merge_decision"
    assert run.implementer.starts == ["M1", "M2", "M2", FIX]


def test_a_ci_fix_routed_by_an_earlier_version_gets_a_new_run(tmp_path):
    ctrl, run, _ = _fix_rig(tmp_path)
    real, died = ctrl.resolve_milestone_routing, []

    def as_the_earlier_version(*args, **kw):
        out = real(*args, **kw)
        if died or "-cifix-" not in kw["idempotency_key"]:
            return out
        old = {"resolved_model": out["resolved_model"], "resolved_provider": out["resolved_provider"]}
        with ctrl._connect() as conn:  # the row as it was journaled: digest of the selection, a short snapshot
            assert conn.execute(
                "UPDATE journal_events SET payload_sha256 = ?, result_snapshot_json = ? WHERE idempotency_key = ?",
                (_payload_digest({"selection": out}), json.dumps(old), kw["idempotency_key"])).rowcount == 1
        died.append(1)
        raise _Crash("resolve_milestone_routing")

    ctrl.resolve_milestone_routing = as_the_earlier_version
    with pytest.raises(_Crash):
        run.run(FID)
    result = run.run(FID)
    assert result.outcome == "merge_decision", result.render()
    assert run.implementer.starts == ["M1", "M2", FIX] and len(ctrl.failure_attempts(FID)) == 1
    assert len([e for e in _events(ctrl, ROUTED) if "-cifix-" in e["idempotency_key"]]) == 2


# -- 3: two runs of one feature ------------------------------------------------------------------

#: A real `apipe run` (belt._run_supervised, real controller and process supervisor). Its worker port says
#: "started" on stdout and holds the run until the test writes a line.
_HELD_RUN = """
import argparse, sys
from pathlib import Path
from agentic_pipeline import agent_render, belt

class Worker:
    def start(self, task, role, context, ownership):
        print("started", flush=True)
        sys.stdin.readline()
        return {"run_id": task["run_id"], "milestone_id": task["milestone_id"]}

    def observe(self, run):
        return {"state": "running", "waiting_on": "the worker is held by the test"}

belt.check_gh = belt.check_claude = lambda: None
agent_render.validate = lambda *a, **k: {}
agent_render.accept_base_roles = lambda project, report, base: report
belt.ci_events.start_gh = None
factory = lambda project, **kw: belt.Ports(Worker(), None, None, None, None)
args = argparse.Namespace(harness="claude", project=None, db=Path(sys.argv[1]), feature=sys.argv[2], as_json=False)
supervisor = belt.make_supervisor()
print("ready", flush=True)
sys.stdin.readline()
sys.exit(belt._run_supervised(args, factory, supervisor))
"""


def _approved_feature(tmp_path):
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    shutil.copytree(ROOT / "skills", repo / "skills")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "skills"], cwd=repo, check=True)
    base = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    ctrl = _controller().Controller(tmp_path / "c.db")
    state = ctrl.create_feature(FID, repository=TEST_REPO, worktree_path=str(repo), branch="main", base_sha=base,
                                idempotency_key="create")
    ctrl.approve_contract(FID, contract=_contract(), approver="planner", expected_revision=state["revision"],
                          idempotency_key="approve")
    ctrl.record_spec_verification(FID, verifier="spec-verifier", planner="planner",
                                  contract_hash=ctrl.get_feature(FID)["contract_sha256"], verdict="ACCEPTED",
                                  findings=["ok"])
    return ctrl


def _held_run(tmp_path):
    script = tmp_path / "held_run.py"
    script.write_text(_HELD_RUN)
    proc = subprocess.Popen([sys.executable, str(script), str(tmp_path / "c.db"), FID], cwd=tmp_path,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    line = proc.stdout.readline()
    assert line == "ready\n", proc.communicate()
    return proc


def _say(proc, lines=1):
    proc.stdin.write("go\n" * lines)
    proc.stdin.flush()


@pytest.fixture
def runs():
    made: list[subprocess.Popen] = []
    yield made
    for proc in made:
        proc.kill()
        proc.communicate()


def _assert_refused(proc):
    out, err = proc.communicate(timeout=600)
    assert proc.returncode == 2 and "started" not in out, (proc.returncode, out, err)
    assert f"run_in_progress: another apipe run of feature {FID} is active" in err, err
    assert "wait for it to end" in err and "Traceback" not in err, err


linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the process supervisor is Linux only")


@linux_only
def test_a_second_run_of_a_feature_is_refused_while_the_first_works(tmp_path, runs):
    ctrl = _approved_feature(tmp_path)
    runs.append(_held_run(tmp_path))
    _say(runs[0])
    assert runs[0].stdout.readline() == "started\n"
    runs.append(_held_run(tmp_path))
    _say(runs[1])
    _assert_refused(runs[1])
    assert len(_events(ctrl, "MILESTONE_LEASE_ACQUIRED")) == 1  # g0:allow:secrets journal event name
    _say(runs[0])
    out, err = runs[0].communicate(timeout=600)
    assert runs[0].returncode == 3 and "WAITING" in out and "Traceback" not in err, (out, err)


@linux_only
def test_runs_started_together_have_one_winner(tmp_path, runs):
    ctrl = _approved_feature(tmp_path)
    runs += [_held_run(tmp_path), _held_run(tmp_path)]
    for proc in runs:
        _say(proc)
    lines = [proc.stdout.readline() for proc in runs]  # the loser ends (""), the winner starts its worker
    assert sorted(lines) == ["", "started\n"], lines
    _assert_refused(runs[lines.index("")])
    assert len(_events(ctrl, "MILESTONE_LEASE_ACQUIRED")) == 1  # g0:allow:secrets journal event name


@linux_only
def test_a_killed_run_does_not_keep_the_next_one_out(tmp_path, runs):
    _approved_feature(tmp_path)
    runs.append(_held_run(tmp_path))
    _say(runs[0])
    assert runs[0].stdout.readline() == "started\n"
    runs[0].kill()
    runs[0].communicate(timeout=600)
    runs.append(_held_run(tmp_path))
    _say(runs[1], lines=2)  # in one write: it may end before a second one; if its worker starts, it goes straight on
    _, err = runs[1].communicate(timeout=600)
    assert "run_in_progress" not in err and "Traceback" not in err, err


# -- 4: a verification refused for another one's reservation ---------------------------------------

def test_a_reserved_worktree_costs_no_attempt_and_the_run_verifies_once_it_is_free(tmp_path):
    ctrl, run, repo = _rig(tmp_path)
    real, held = ctrl.run_independent_milestone_verification, []

    def reserve_first(*args, **kw):
        if not held:
            held.append(ctrl._reserve_verification("feat-other", "M9", str(repo)))
        return real(*args, **kw)

    ctrl.run_independent_milestone_verification = reserve_first
    for _ in range(3):  # also with the reservation already there before the next lease
        result = run.run(FID)
        assert result.outcome == "waiting" and "worktree_verification_in_progress" in result.waiting_on, result.render()
        assert result.exit_code == 3
    assert not ctrl.failure_attempts(FID) and run.implementer.starts == ["M1"]
    ctrl._release_verification(held[0])
    assert run.run(FID).outcome == "merge_decision"
    assert not ctrl.failure_attempts(FID) and run.implementer.starts == ["M1", "M2"]


def test_a_reservation_left_by_a_killed_run_lapses_and_the_run_verifies(tmp_path, monkeypatch):
    ctrl, run, repo = _rig(tmp_path)
    real, held = ctrl.run_independent_milestone_verification, []

    def reserve_first(*args, **kw):
        if not held:
            held.append(ctrl._reserve_verification(FID, "M1", str(repo)))
        return real(*args, **kw)

    ctrl.run_independent_milestone_verification = reserve_first
    assert run.run(FID).outcome == "waiting"
    _time_passes(monkeypatch, 3600)
    assert run.run(FID).outcome == "merge_decision"
    assert not ctrl.failure_attempts(FID) and not _reservations(ctrl)


# -- 5: the verifier's identity cannot be written --------------------------------------------------

def _failing_identity_write(tmp_path):
    _, ctrl, repo, head = _setup(tmp_path)
    released = _ready_to_verify(None, ctrl, repo, head)
    with ctrl._connect() as conn:
        conn.execute("CREATE TRIGGER identity_write BEFORE UPDATE ON verification_runs "
                     "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END")
    argv = [sys.executable, "-c", "import time; time.sleep(600)"]
    with pytest.raises(sqlite3.DatabaseError, match="disk is full"):
        ctrl.run_independent_milestone_verification("feat-a", "M1", **_verify_kwargs(repo, argv, released["revision"]))
    with ctrl._connect() as conn:
        rows = conn.execute("SELECT * FROM verification_runs").fetchall()
        return ctrl, repo, rows


@linux_only
def test_a_dead_verifier_leaves_no_row_when_its_identity_cannot_be_written(tmp_path):
    ctrl, repo, rows = _failing_identity_write(tmp_path)
    assert not rows and not _reservations(ctrl)
    with ctrl._connect() as conn:
        ctrl._require_no_verification_reservation(conn, str(repo))  # writers are not refused


@linux_only
def test_a_verifier_not_proven_dead_keeps_its_row(tmp_path, monkeypatch):
    monkeypatch.setattr(_controller_verification, "prove_root_ended", lambda meta, **kw: None)
    ctrl, repo, rows = _failing_identity_write(tmp_path)
    assert len(rows) == 1
    with ctrl._connect() as conn, pytest.raises(ControllerError) as refused:
        ctrl._require_no_verification_reservation(conn, str(repo))
    assert refused.value.code == "worktree_verification_in_progress"
