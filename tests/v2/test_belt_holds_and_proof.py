"""#826 part 1 with the real ``apipe run``: supervisor, controller and claude adapter, killed for real.

No second worker while an earlier one may live, and a run killed before its worker started does not hold the
worktree for good.
"""
from __future__ import annotations

import os
import signal
import sqlite3
import subprocess
import sys
import time
from contextlib import closing
from pathlib import Path

import pytest

from agentic_pipeline import belt_claude
from agentic_pipeline import process_supervisor as ps
from test_belt_supervised_run import FID, FIRST, REPAIR, Rig, _one_milestone, _wait_for
from test_controller import _controller

pytestmark = [pytest.mark.real_spec_verification,
              pytest.mark.skipif(not sys.platform.startswith("linux"), reason="the process supervisor is Linux only")]
PUSHED = {**FIRST, "push": True}
FIXED = {**REPAIR, "push": True}


@pytest.fixture
def rig(tmp_path):
    made: list[Rig] = []

    def make(contract, calls, **kw):
        made.append(Rig(tmp_path, contract, calls, **kw))
        return made[-1]

    yield make
    for r in made:
        r.kill_leftovers()


def _process_recorded(db: Path, pid_file: Path) -> bool:
    """Whether the controller committed the process row of the worker that wrote ``pid_file``. The worker runs
    before that commit: a run killed in between leaves a start without a process, whose hold is never released."""
    if not (pid_file.exists() and pid_file.read_text(encoding="utf-8")):
        return False
    with closing(sqlite3.connect(db)) as conn:
        return conn.execute("SELECT 1 FROM owned_resources WHERE resource_type = 'process' AND resource_id LIKE ?",
                            (f"{int(pid_file.read_text(encoding='utf-8'))}@%",)).fetchone() is not None


def _kill_run_while_the_worker_hangs(r, **driver) -> int:
    """Run until the hanging worker is up and recorded, then SIGKILL the belt; returns the worker's pid."""
    argv, env = r.command(**driver)
    pid_file = r.scratch / "worker.pid"
    with open(r.tmp / "killed.log", "wb") as log:
        run = subprocess.Popen(argv, cwd=r.tmp, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            _wait_for(lambda: _process_recorded(r.db, pid_file) or run.poll() is not None,
                      "the hanging worker never started, or its process was never recorded")
        finally:
            run.kill()
            run.wait(timeout=60)
    assert pid_file.exists(), (r.tmp / "killed.log").read_text()
    return int(pid_file.read_text())


def _end(pid: int) -> None:
    os.killpg(os.getpgid(pid), signal.SIGKILL)
    deadline = time.monotonic() + 30
    while (info := ps.read_proc(pid)) is not None and not info.defunct:
        assert time.monotonic() < deadline
        time.sleep(0.05)


def _alive(pid: int) -> bool:
    info = ps.read_proc(pid)
    return info is not None and not info.defunct


def _leases(db: Path) -> list[tuple[str, str]]:
    with sqlite3.connect(db) as conn:
        return conn.execute("SELECT lease_id, status FROM leases ORDER BY lease_seq").fetchall()


@pytest.mark.parametrize("stage", ["milestone", "ci_fix"])
def test_a_lost_state_file_starts_no_second_worker_while_the_first_lives(rig, stage):
    fix = stage == "ci_fix"
    hang = {"mode": "hang"}
    r = rig(_one_milestone(), [PUSHED, hang, FIXED] if fix else [hang, PUSHED])
    driver = {"ci_fails_once": True} if fix else {}
    pid = _kill_run_while_the_worker_hangs(r, **driver)
    before = r.worker_calls
    (r.tmp / "belt" / f"{FID}.json").unlink()
    lease = _leases(r.db)[-1][0]

    second = r.run(**driver)
    assert r.worker_calls == before and _alive(pid), second.stdout + second.stderr
    assert second.returncode == 3, second.stdout + second.stderr
    assert "Traceback" not in second.stderr
    assert "WAITING" in second.stdout and lease in second.stdout and "Operating worktree holds" in second.stdout

    _end(pid)
    third = r.run(**driver)
    assert "Traceback" not in third.stderr, third.stderr
    assert third.returncode == 0, third.stdout + third.stderr
    assert f"released the worktree hold of lease {lease}" in third.stderr
    assert r.worker_calls == before + 1


CALLS = {"work": [PUSHED], "repair": [PUSHED, FIXED], "ci_fix": [PUSHED, FIXED]}


def _drivers(kind: str) -> dict:
    return {"ci_fails_once": True} if kind == "ci_fix" else {}


def _rig_for(rig, kind: str):
    reviews = ["REQUEST_CHANGES", "APPROVE"] if kind == "repair" else None
    return rig(_one_milestone(), CALLS[kind], reviews=reviews)


@pytest.mark.parametrize("expired", [False, True], ids=["active", "expired"])
@pytest.mark.parametrize("point", ["lease-unsaved", "lease-saved"])
@pytest.mark.parametrize("kind", ["work", "repair", "ci_fix"])
def test_a_run_killed_after_taking_the_lease_does_not_hold_the_worktree(rig, kind, point, expired):
    r = _rig_for(rig, kind)
    killed = r.run(kill_at={"kind": kind, "point": point}, **_drivers(kind))
    assert killed.returncode == -signal.SIGKILL, killed.stdout + killed.stderr
    assert r.worker_calls == (0 if kind == "work" else 1)
    if expired:
        assert _controller().Controller(r.db).expire_leases(now_epoch=time.time() + 10**6)

    done = r.run(**_drivers(kind))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "merge decision: mergeable" in done.stdout
    assert r.worker_calls == (1 if kind == "work" else 2)
    assert "ACTIVE" not in [status for _, status in _leases(r.db)]


@pytest.mark.parametrize("kind", ["work", "ci_fix"])
def test_a_run_killed_between_the_launch_record_and_the_start_intent_goes_on(rig, kind):
    r = _rig_for(rig, kind)
    killed = r.run(kill_at={"kind": kind, "point": "launching"}, **_drivers(kind))
    assert killed.returncode == -signal.SIGKILL, killed.stdout + killed.stderr
    if kind == "ci_fix":  # the take-over lease reuses the run id of the launch record
        assert _controller().Controller(r.db).expire_leases(now_epoch=time.time() + 10**6)
    done = r.run(**_drivers(kind))
    assert done.returncode == 0, done.stdout + done.stderr
    assert r.worker_calls == (1 if kind == "work" else 2)


def test_a_run_killed_after_the_start_intent_stays_held(rig):
    r = _rig_for(rig, "work")
    killed = r.run(kill_at={"kind": "work", "point": "intent"})
    assert killed.returncode == -signal.SIGKILL, killed.stdout + killed.stderr
    done = r.run()
    assert done.returncode == 3, done.stdout + done.stderr
    assert "hold is kept" in done.stderr and r.worker_calls == 0 and "Traceback" not in done.stderr


def test_claude_ports_claims_no_supervision_for_an_adapter_the_caller_passes_in(tmp_path):
    """Nothing shows that such an adapter starts its write roles through the supervisor's transport."""
    spawn = lambda *a, **kw: None  # noqa: E731
    adapter = belt_claude.ClaudeAdapter(project_dir=tmp_path, transport_factory=lambda: None)
    assert belt_claude.claude_ports(tmp_path, spawn=spawn).implementer.supervised is True
    assert belt_claude.claude_ports(tmp_path, spawn=spawn, adapter=adapter).implementer.supervised is False
