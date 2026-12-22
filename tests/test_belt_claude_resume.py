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

        def launch(argv, cwd, env=None):
            FakeClaudeTransport.launch(transport, argv, cwd, env)
            if outer.finish:
                transport.complete(outer.finish)

        transport.launch = launch
        return transport


def _ports(rig: Rig, claude: PidClaude, state_dir: Path, alive, boot: str | None = "A") -> belt.Ports:
    ports = belt_claude.claude_ports(rig.tmp_path, transport_factory=claude, run=rig.run_cmd,
                                     ci_observe=rig.ci_observe, merge_decide=rig.merge_decide, repo="owner/repo",
                                     sleep=rig.sleeps.append, exit_wait=2.0, state_dir=state_dir)
    ports.implementer.alive = alive
    ports.implementer.boot_id = lambda: boot  # injected: the tests never read /proc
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
    assert sorted(p.name for p in state.iterdir()) == ["claude-runs.d", "claude-runs.json"]  # no *.tmp left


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


def test_launching_only_record_is_an_orphan_wait_and_launches_nothing(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    belt_claude.RunStore(state).put("r1", {"run_id": "r1", "launching": True})
    claude = PidClaude()
    run = _start(_ports(rig, claude, state, lambda pid: False))
    assert claude.launches == 0 and "orphan claude process" in run["orphan_wait"]


def test_post_launch_put_failure_is_not_relaunched_by_a_fresh_implementer(tmp_path, monkeypatch):
    rig, state = Rig(tmp_path), tmp_path / "state"
    first = PidClaude()
    p1 = _ports(rig, first, state, lambda pid: False)
    real_put, calls = p1.implementer.store.put, []

    def put(run_id, record):
        calls.append(record)
        if len(calls) == 2:
            raise OSError("disk full")
        real_put(run_id, record)

    monkeypatch.setattr(p1.implementer.store, "put", put)
    run1 = _start(p1)
    assert first.launches == 1 and "orphan claude process" in run1["orphan_wait"]
    second = PidClaude()
    run2 = _start(_ports(rig, second, state, lambda pid: False))
    assert second.launches == 0 and "orphan_wait" in run2


def test_pre_launch_put_failure_launches_nothing_and_is_a_typed_wait(tmp_path, monkeypatch):
    rig, state = Rig(tmp_path), tmp_path / "state"
    claude = PidClaude()
    p1 = _ports(rig, claude, state, lambda pid: False)

    def put(run_id, record):
        raise KeyError("boom")

    monkeypatch.setattr(p1.implementer.store, "put", put)
    run = _start(p1)
    assert claude.launches == 0 and "not launched" in run["orphan_wait"]
    assert p1.implementer.observe(run)["state"] == "running"


def test_adapter_start_error_clears_the_entry_so_a_retry_may_launch(tmp_path, monkeypatch):
    rig, state = Rig(tmp_path), tmp_path / "state"
    claude = PidClaude()
    p1 = _ports(rig, claude, state, lambda pid: False)
    real_start = p1.implementer.adapter.start

    def boom(*a, **k):
        raise belt_claude.ClaudeAdapterError("no_claude", "cannot start")

    monkeypatch.setattr(p1.implementer.adapter, "start", boom)
    run = _start(p1)
    assert "start_error" in run and claude.launches == 0
    assert belt_claude.RunStore(state).get("r1") is None
    monkeypatch.setattr(p1.implementer.adapter, "start", real_start)
    retry = _start(p1)
    assert claude.launches == 1 and "orphan_wait" not in retry


def test_pid_recorded_on_another_host_is_liveness_unknown_so_it_waits(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    _start(_ports(rig, PidClaude(), state, lambda pid: False))
    store = belt_claude.RunStore(state)
    store.put("r1", {**store.get("r1"), "host": "some-other-host"})
    second = PidClaude()
    run = _start(_ports(rig, second, state, lambda pid: False))
    assert second.launches == 0 and "liveness unknown" in run["orphan_wait"]


def test_stored_run_from_another_boot_is_resumed_even_if_the_pid_reads_alive(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    _start(_ports(rig, PidClaude(), state, lambda pid: True, boot="A"))
    assert belt_claude.RunStore(state).get("r1")["boot_id"] == "A"
    second = PidClaude(pid=777, finish="resumed work")
    run = _start(_ports(rig, second, state, lambda pid: True, boot="B"))
    assert second.launches == 1 and "orphan_wait" not in run
    assert "--resume" in second.last.argv


def test_resume_after_a_reboot_records_the_new_boot_so_a_later_process_does_not_resume_twice(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    _start(_ports(rig, PidClaude(), state, lambda pid: True, boot="A"))
    second = PidClaude(pid=777)  # keeps running
    _start(_ports(rig, second, state, lambda pid: True, boot="B"))
    assert second.launches == 1
    assert belt_claude.RunStore(state).get("r1")["boot_id"] == "B"
    third = PidClaude(pid=888)  # a new belt process on the same boot; the resumed worker is alive
    run = _start(_ports(rig, third, state, lambda pid: True, boot="B"))
    assert third.launches == 0 and "still alive" in run["orphan_wait"]


def test_reevaluate_adapter_error_text_is_in_the_wait(tmp_path, monkeypatch):
    rig, state = Rig(tmp_path), tmp_path / "state"
    _start(_ports(rig, PidClaude(), state, lambda pid: True))
    p2 = _ports(rig, PidClaude(pid=777), state, lambda pid: True)
    run = _start(p2)
    p2.implementer.alive = lambda pid: False

    def boom(*a, **k):
        raise belt_claude.ClaudeAdapterError("resume_refused", "no session on disk")

    monkeypatch.setattr(p2.implementer.adapter, "recover", boom)
    obs = p2.implementer.observe(run)
    assert obs["state"] == "running" and "no session on disk" in obs["waiting_on"]


def test_orphan_wait_is_re_evaluated_and_resumed_once_the_pid_is_dead(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    _start(_ports(rig, PidClaude(), state, lambda pid: True))
    second = PidClaude(pid=777, finish="resumed work")
    p2 = _ports(rig, second, state, lambda pid: True)
    run = _start(p2)
    assert "orphan_wait" in run and p2.implementer.observe(run)["state"] == "running"
    assert second.launches == 0
    p2.implementer.alive = lambda pid: False
    assert p2.implementer.observe(run)["state"] == "completed"
    assert second.launches == 1 and "--resume" in second.last.argv
    assert "do it" in second.last.argv[-1]  # the resume context is passed through


def test_orphan_wait_after_a_reboot_is_resumed_by_observe(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    _start(_ports(rig, PidClaude(), state, lambda pid: True, boot="A"))
    second = PidClaude(pid=777, finish="resumed work")
    p2 = _ports(rig, second, state, lambda pid: True, boot="A")
    run = _start(p2)
    assert "orphan_wait" in run
    p2.implementer.boot_id = lambda: "B"
    assert p2.implementer.observe(run)["state"] == "completed" and second.launches == 1


def test_same_boot_alive_pid_other_host_and_missing_boot_id_still_wait(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    _start(_ports(rig, PidClaude(), state, lambda pid: True, boot="A"))
    same = PidClaude()
    assert "still alive" in _start(_ports(rig, same, state, lambda pid: True, boot="A"))["orphan_wait"]
    store = belt_claude.RunStore(state)
    rec = store.get("r1")
    store.put("r1", {**rec, "host": "elsewhere"})
    other = PidClaude()
    assert "liveness unknown" in _start(_ports(rig, other, state, lambda pid: False, boot="B"))["orphan_wait"]
    store.put("r1", {k: v for k, v in rec.items() if k != "boot_id"})
    old = PidClaude()
    assert "still alive" in _start(_ports(rig, old, state, lambda pid: True, boot="B"))["orphan_wait"]
    unknown = PidClaude()
    store.put("r1", rec)
    assert "still alive" in _start(_ports(rig, unknown, state, lambda pid: True, boot=None))["orphan_wait"]
    assert same.launches == other.launches == old.launches == unknown.launches == 0
