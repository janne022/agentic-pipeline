"""#647: a run id the claude implementer launched is never launched again by a later process.

Two implementers over one ``state_dir`` stand for two processes; each has its own adapter and
fake ``claude`` factory, so ``launches`` counts the processes that would really start.
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "conformance"))

from claude_fake import FakeClaude, FakeClaudeTransport  # noqa: E402
from belt_fakes import HEAD_2  # noqa: E402
from test_belt_claude import Rig  # noqa: E402

from agentic_pipeline import belt, belt_claude  # noqa: E402

TASK = {"run_id": "r1", "milestone_id": "M1", "feature_id": "feat", "lease_id": "lease-1"}


class PidClaude(FakeClaude):
    """Fake ``claude`` whose process has a pid and, unless told otherwise, keeps running."""

    def __init__(self, pid: int | None = 4242, finish: str | None = None) -> None:
        super().__init__()
        self.pid, self.finish = pid, finish

    def __call__(self) -> FakeClaudeTransport:
        transport = super().__call__()
        transport.pid = self.pid
        outer = self

        def launch(argv, cwd):
            FakeClaudeTransport.launch(transport, argv, cwd)
            if outer.finish:
                transport.complete(outer.finish)

        transport.launch = launch
        return transport


def _ports(rig: Rig, claude: PidClaude, state_dir: Path, alive) -> belt.Ports:
    ports = belt_claude.claude_ports(rig.tmp_path, transport_factory=claude, run=rig.run_cmd,
                                     ci_observe=rig.ci_observe, merge_decide=rig.merge_decide, repo="owner/repo",
                                     sleep=rig.sleeps.append, exit_wait=2.0, state_dir=state_dir)
    ports.implementer.alive = alive
    return ports


def _start(ports: belt.Ports) -> dict:
    return ports.implementer.start(dict(TASK), "backend-worker", "do it", {})


def test_second_process_does_not_relaunch_a_recorded_run_that_may_be_alive(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    first, second = PidClaude(), PidClaude()
    run1 = _start(_ports(rig, first, state, lambda pid: True))
    assert first.launches == 1 and "orphan_wait" not in run1
    p2 = _ports(rig, second, state, lambda pid: True)
    run2 = _start(p2)
    assert second.launches == 0 and run2["session_id"] == run1["session_id"]
    obs = p2.implementer.observe(run2)
    assert obs["state"] == "running" and "orphan claude process" in obs["waiting_on"]
    assert second.launches == 0


def test_unknown_pid_fails_closed_to_the_wait(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    _start(_ports(rig, PidClaude(pid=None), state, lambda pid: False))
    second = PidClaude()
    run = _start(_ports(rig, second, state, lambda pid: False))
    assert second.launches == 0 and "pid unknown" in run["orphan_wait"]


def test_dead_process_without_terminal_evidence_is_resumed_not_restarted(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    run1 = _start(_ports(rig, PidClaude(), state, lambda pid: True))
    second = PidClaude(pid=777, finish="resumed work")
    p2 = _ports(rig, second, state, lambda pid: False)
    run2 = _start(p2)
    assert second.launches == 1 and "orphan_wait" not in run2
    argv = second.last.argv
    assert argv[argv.index("--resume") + 1] == run1["session_id"] and "--session-id" not in argv
    assert json.loads((state / "claude-runs.json").read_text("utf-8"))["r1"]["pid"] == 777
    assert p2.implementer.observe(run2)["state"] == "completed"


def test_terminal_run_is_observed_not_relaunched(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    first, second = PidClaude(finish="done"), PidClaude()
    p1 = _ports(rig, first, state, lambda pid: True)
    done = p1.implementer.observe(_start(p1))
    assert done["state"] == "completed" and done["head_sha"] == HEAD_2
    rig.git_calls.clear()
    p2 = _ports(rig, second, state, lambda pid: True)
    run2 = _start(p2)
    obs = p2.implementer.observe(run2)
    assert second.launches == 0 and obs == done and rig.git_calls == []


def test_failed_run_is_observed_as_failed_not_relaunched(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    first, second = PidClaude(), PidClaude()
    p1 = _ports(rig, first, state, lambda pid: True)
    run = _start(p1)
    first.last.fail()
    failed = p1.implementer.observe(run)
    assert failed["state"] == "failed"
    p2 = _ports(rig, second, state, lambda pid: False)
    obs = p2.implementer.observe(_start(p2))
    assert second.launches == 0 and obs == failed


def test_unreadable_store_is_a_wait_not_a_launch(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    state.mkdir()
    (state / "claude-runs.json").write_text("{not json", encoding="utf-8")
    claude = PidClaude()
    run = _start(_ports(rig, claude, state, lambda pid: False))
    assert claude.launches == 0 and "run store" in run["orphan_wait"]


def test_store_write_is_atomic_replace_and_leaves_no_temp_files(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    _start(_ports(rig, PidClaude(), state, lambda pid: True))
    assert sorted(p.name for p in state.iterdir()) == ["claude-runs.json"]


def test_pid_alive_sees_this_process_and_a_dead_one():
    assert belt_claude.pid_alive(os.getpid()) is True
    import subprocess
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    assert belt_claude.pid_alive(proc.pid) is False


def test_belt_resumed_in_a_new_process_waits_for_the_owner_instead_of_launching(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "belt-state"
    first, second = PidClaude(), PidClaude()
    res1 = rig.belt(_ports(rig, first, state, lambda pid: True)).run("feat")
    assert res1.outcome == "waiting" and first.launches == 1
    res2 = rig.belt(_ports(rig, second, state, lambda pid: True)).run("feat")
    assert res2.outcome == "waiting" and res2.exit_code == 3 and second.launches == 0
    assert "orphan claude process" in res2.waiting_on
