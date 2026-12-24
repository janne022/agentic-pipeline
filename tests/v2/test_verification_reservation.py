"""Verification reservation of a worktree against worker claims (#168)."""
from __future__ import annotations

import hashlib
import sys
import threading
import time

import pytest

from test_controller import ATTESTING, M1_CASE_IDS, TEST_REPO, _controller, _init_git_repo, _sample_contract


def _feature(ctrl_mod, ctrl, repo, head, fid):
    state = ctrl.create_feature(fid, repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=head, idempotency_key=f"create-{fid}")
    return ctrl.approve_contract(fid, contract=_sample_contract(), approver="planner",
                                 expected_revision=state["revision"], idempotency_key=f"approve-{fid}")


def _ready_to_verify(ctrl_mod, ctrl, repo, head, fid="feat-a"):
    state = _feature(ctrl_mod, ctrl, repo, head, fid)
    leased = ctrl.acquire_lease(fid, "M1", worker_id="w", run_id="r", expected_revision=state["revision"],
                                idempotency_key=f"lease-{fid}")
    return ctrl.request_milestone_verification(
        fid, "M1", lease_id=leased["lease"]["lease_id"], head_sha=head, summary="ready",
        expected_revision=leased["state"]["revision"], idempotency_key=f"req-{fid}")


def _verify_kwargs(repo, argv, rev, key="verify"):
    artifact = [{"path": "app.txt", "sha256": hashlib.sha256((repo / "app.txt").read_bytes()).hexdigest()}]
    return dict(command_argv=argv, case_ids=M1_CASE_IDS, layer="unit", environment="python-unit",
                artifacts=artifact, expected_revision=rev, idempotency_key=key)


def _reservations(ctrl):
    with ctrl._connect() as conn:
        return conn.execute("SELECT * FROM verification_reservations").fetchall()


def _setup(tmp_path):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    return ctrl_mod, ctrl, repo, head


def test_claim_during_verification_refused(tmp_path):
    ctrl_mod, ctrl, repo, head = _setup(tmp_path)
    released = _ready_to_verify(ctrl_mod, ctrl, repo, head)
    other = _feature(ctrl_mod, ctrl_mod.Controller(tmp_path / "c.db", supervisor=ATTESTING), repo, head, "feat-b")
    flag, go = tmp_path / "running", tmp_path / "go"
    script = ("import pathlib, time; pathlib.Path(%r).write_text('x')\n"
              "end = time.time() + 30\n"
              "while not pathlib.Path(%r).exists() and time.time() < end: time.sleep(.05)") % (str(flag), str(go))
    result: dict = {}

    def run():
        try:
            result["v"] = ctrl.run_independent_milestone_verification(
                "feat-a", "M1", **_verify_kwargs(repo, [sys.executable, "-c", script], released["revision"]))
        except Exception as exc:  # surfaced by the assertion below
            result["err"] = exc

    thread = threading.Thread(target=run)
    thread.start()
    try:
        deadline = time.time() + 30
        while not flag.exists() and time.time() < deadline:
            time.sleep(.05)
        assert flag.exists()
        assert len(_reservations(ctrl)) == 1
        with pytest.raises(ctrl_mod.ControllerError) as refused:
            ctrl.acquire_lease("feat-b", "M1", worker_id="w2", run_id="r2",
                               expected_revision=other["revision"], idempotency_key="lease-b")
        assert refused.value.code == "worktree_verification_in_progress"
        assert refused.value.retryable is True
    finally:
        go.write_text("x")
        thread.join(60)
    assert "err" not in result, result.get("err")
    assert _reservations(ctrl) == []
    ctrl.acquire_lease("feat-b", "M1", worker_id="w2", run_id="r2",
                       expected_revision=ctrl.get_feature("feat-b")["revision"], idempotency_key="lease-b2")


def test_verification_refused_while_writer_active(tmp_path):
    ctrl_mod, ctrl, repo, head = _setup(tmp_path)
    released = _ready_to_verify(ctrl_mod, ctrl, repo, head)
    other = _feature(ctrl_mod, ctrl, repo, head, "feat-b")
    ctrl.acquire_lease("feat-b", "M1", worker_id="w2", run_id="r2", expected_revision=other["revision"],
                       idempotency_key="lease-b")
    with pytest.raises(ctrl_mod.ControllerError) as refused:
        ctrl.run_independent_milestone_verification(
            "feat-a", "M1", **_verify_kwargs(repo, [sys.executable, "-c", "raise SystemExit('must not run')"],
                                             released["revision"]))
    assert refused.value.code == "verification_writer_active"
    assert _reservations(ctrl) == []


def test_reservation_released_on_failure(tmp_path):
    ctrl_mod, ctrl, repo, head = _setup(tmp_path)
    released = _ready_to_verify(ctrl_mod, ctrl, repo, head)
    with pytest.raises(ctrl_mod.ControllerError) as failed:
        ctrl.run_independent_milestone_verification(
            "feat-a", "M1", **_verify_kwargs(repo, [sys.executable, "-c", "raise SystemExit(3)"], released["revision"]))
    assert failed.value.code == "verification_command_failed"
    assert _reservations(ctrl) == []


@pytest.mark.parametrize("round_", range(5))
def test_concurrent_claim_and_verification_one_winner(tmp_path, round_):
    ctrl_mod, ctrl, repo, head = _setup(tmp_path)
    state = _feature(ctrl_mod, ctrl, repo, head, "feat-a")
    claimer = ctrl_mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    verifier = ctrl_mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    barrier = threading.Barrier(2)
    outcome: dict[str, object] = {}

    def claim():
        barrier.wait()
        try:
            outcome["claim"] = claimer.acquire_lease("feat-a", "M1", worker_id="w", run_id="r",
                                                     expected_revision=state["revision"], idempotency_key="lease")
        except ctrl_mod.ControllerError as exc:
            outcome["claim"] = exc.code

    def reserve():
        barrier.wait()
        try:
            outcome["verify"] = verifier._reserve_verification("feat-a", "M1", str(repo))
        except ctrl_mod.ControllerError as exc:
            outcome["verify"] = exc.code

    threads = [threading.Thread(target=claim), threading.Thread(target=reserve)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    claim_won = isinstance(outcome["claim"], dict)
    verify_won = str(outcome["verify"]).startswith("vres-")
    assert claim_won != verify_won, outcome
    if claim_won:
        assert outcome["verify"] == "verification_writer_active"
        assert _reservations(ctrl) == []
    else:
        assert outcome["claim"] == "worktree_verification_in_progress"


@pytest.mark.parametrize("jump", [0.0, 3600.0, -3600.0])
def test_stale_reservation_recovered_on_claim(tmp_path, monkeypatch, jump):
    ctrl_mod, ctrl, repo, head = _setup(tmp_path)
    state = _feature(ctrl_mod, ctrl, repo, head, "feat-a")
    with ctrl._connect() as conn:
        # No boot deadline, so ``expires_at`` decides. Its values are fixed and long past: the machine's
        # clock at the insert plays no part (#860).
        conn.execute("INSERT INTO verification_reservations VALUES ('vres-dead', 'feat-a', 'M1', ?, ?, ?)",
                     (str(repo), 0.0, 600.0))
        assert conn.execute("SELECT COUNT(*) FROM boot_deadlines").fetchone()[0] == 0
    real = time.time
    monkeypatch.setattr(time, "time", lambda: real() + jump)
    leased = ctrl.acquire_lease("feat-a", "M1", worker_id="w", run_id="r", expected_revision=state["revision"],
                                idempotency_key="lease")
    assert leased["lease"]["status"] == "ACTIVE"
    assert _reservations(ctrl) == []


def test_live_reservation_blocks_second_verification_and_survives_restart(tmp_path):
    ctrl_mod, ctrl, repo, head = _setup(tmp_path)
    _feature(ctrl_mod, ctrl, repo, head, "feat-a")
    held = ctrl._reserve_verification("feat-a", "M1", str(repo))
    restarted = ctrl_mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    with pytest.raises(ctrl_mod.ControllerError) as busy:
        restarted._reserve_verification("feat-a", "M1", str(repo))
    assert busy.value.code == "worktree_verification_in_progress"
    ctrl._release_verification(held)
    restarted._release_verification(restarted._reserve_verification("feat-a", "M1", str(repo)))


@pytest.mark.parametrize("timeout", [1.0, 300.0, 900.0, 5000.0])
def test_reservation_ttl_exceeds_verify_timeout(tmp_path, timeout):
    ctrl_mod, ctrl, repo, head = _setup(tmp_path)
    ctrl._verification_timeout = timeout
    ctrl._reserve_verification("feat-a", "M1", str(repo))
    (row,) = _reservations(ctrl)
    assert row["expires_at"] - row["reserved_at"] > timeout
    assert row["expires_at"] - row["reserved_at"] >= ctrl_mod.VERIFICATION_RESERVATION_TTL


def test_verification_ttl_helper_keeps_floor_and_adds_margin():
    from agentic_pipeline import _controller_base as base
    assert base.verification_reservation_ttl(1.0) == base.VERIFICATION_RESERVATION_TTL
    assert base.verification_reservation_ttl(900.0) == 900.0 + base.VERIFICATION_RESERVATION_MARGIN


def _is_dead(pid: int) -> bool:
    """Gone or a zombie: ``os.kill(pid, 0)`` succeeds for a zombie that nobody has reaped yet."""
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            raw = fh.read().decode()
    except OSError:
        return True
    return raw[raw.rfind(")") + 2] in "ZX"


@pytest.fixture
def subreaper_state(request):
    """Make this process a child subreaper for the test when asked, as an earlier supervisor test can (#384)."""
    if not request.param:
        yield False
        return
    import ctypes
    libc = ctypes.CDLL(None, use_errno=True)
    previous = ctypes.c_int(0)
    libc.prctl(37, ctypes.byref(previous), 0, 0, 0)  # PR_GET_CHILD_SUBREAPER
    assert libc.prctl(36, 1, 0, 0, 0) == 0  # PR_SET_CHILD_SUBREAPER
    try:
        yield True
    finally:
        libc.prctl(36, previous.value, 0, 0, 0)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="process groups are POSIX only")
@pytest.mark.parametrize("subreaper_state", [False, True], indirect=True, ids=["init-reaps", "subreaper"])
def test_timed_out_verify_reaps_process_group_before_release(tmp_path, monkeypatch, subreaper_state):
    """The killed grandchild is dead (zombie counts) once the reservation is released.

    Two causes made this flaky: with this process a subreaper (an earlier supervisor test) the killed
    grandchild stays a zombie and ``os.kill(pid, 0)`` succeeds for it; and the 2 s timeout could fire
    before the child wrote its pid file on a loaded machine. The timeout is now triggered by the test
    once the pid file exists, so it does not depend on speed.
    """
    import os
    import subprocess

    from agentic_pipeline.process_supervisor import ProcessSupervisor

    ctrl_mod, ctrl, repo, head = _setup(tmp_path)
    released = _ready_to_verify(ctrl_mod, ctrl, repo, head)
    pidfile = tmp_path / "grandchild.pid"
    script = ("import os, subprocess, sys, time\n"
              "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
              f"open({str(pidfile)!r} + '.tmp', 'w').write(str(p.pid))\n"
              f"os.rename({str(pidfile)!r} + '.tmp', {str(pidfile)!r})\n"
              "time.sleep(60)\n")
    real_wait = ProcessSupervisor._wait_exit

    def wait_after_pidfile(pid, timeout):
        end = time.monotonic() + 120
        while not pidfile.exists() and time.monotonic() < end:
            time.sleep(0.02)
        return real_wait(pid, 0.2)  # the script never exits by itself: this times out

    monkeypatch.setattr(ProcessSupervisor, "_wait_exit", staticmethod(wait_after_pidfile))
    with pytest.raises(subprocess.TimeoutExpired):
        ctrl.run_independent_milestone_verification(
            "feat-a", "M1", **_verify_kwargs(repo, [sys.executable, "-c", script], released["revision"]))
    assert _reservations(ctrl) == []
    pid = int(pidfile.read_text())
    try:
        deadline = time.monotonic() + 10.0  # SIGKILL is delivered asynchronously
        while not _is_dead(pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert _is_dead(pid)
    finally:
        if subreaper_state:
            try:
                os.waitpid(pid, os.WNOHANG)  # our own orphaned grandchild; reap it so no zombie is left
            except ChildProcessError:
                pass
