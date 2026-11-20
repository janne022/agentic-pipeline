"""Slot limit, wait bound, clamp and run timeout of the hpipe-dev tools."""

from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

from hermes_pipeline import dev_mcp, dev_slots


def test_second_acquire_waits_then_gets_the_slot(tmp_path: Path) -> None:
    first = dev_slots.try_acquire("wt-a", tmp_path, 1)
    assert first is not None
    threading.Timer(0.6, first.release).start()
    slot, waited, holders = dev_slots.acquire("wt-b", wait_s=10, directory=tmp_path, slots=1,
                                              poll_s=0.1)
    assert slot is not None and holders == []
    assert 0.3 < waited < 8
    slot.release()


def test_wait_timeout_returns_busy_with_holder_info(tmp_path: Path) -> None:
    first = dev_slots.try_acquire("wt-a", tmp_path, 1)
    assert first is not None
    slot, waited, holders = dev_slots.acquire("wt-b", wait_s=0.5, directory=tmp_path, slots=1,
                                              poll_s=0.1)
    assert slot is None and waited >= 0.5
    assert holders and holders[0]["worktree"] == "wt-a"
    assert isinstance(holders[0]["pid"], int) and holders[0]["started"]
    first.release()


def test_two_slots_allow_two_holders(tmp_path: Path) -> None:
    a = dev_slots.try_acquire("a", tmp_path, 2)
    b = dev_slots.try_acquire("b", tmp_path, 2)
    assert a is not None and b is not None
    assert dev_slots.try_acquire("c", tmp_path, 2) is None
    a.release()
    b.release()


def test_lock_of_a_dead_process_is_acquirable(tmp_path: Path) -> None:
    code = (
        "import sys, time; from pathlib import Path; from hermes_pipeline import dev_slots\n"
        "s = dev_slots.try_acquire('dead', Path(sys.argv[1]), 1)\n"
        "print('held' if s else 'none', flush=True); time.sleep(60)\n"
    )
    proc = subprocess.Popen([sys.executable, "-c", code, str(tmp_path)],
                            stdout=subprocess.PIPE, text=True)
    try:
        assert proc.stdout.readline().strip() == "held"
        assert dev_slots.try_acquire("me", tmp_path, 1) is None
        assert dev_slots.holders(tmp_path, 1)[0]["worktree"] == "dead"
    finally:
        dev_mcp._kill_tree(proc)  # a venv launcher on Windows has a child python
        proc.wait()
    slot = None
    for _ in range(50):  # the OS releases the lock as the process goes away
        slot = dev_slots.try_acquire("me", tmp_path, 1)
        if slot is not None:
            break
        time.sleep(0.1)
    assert slot is not None
    slot.release()


def test_clamp_math() -> None:
    cap = dev_slots.TOTAL_CAP_S
    assert dev_slots.clamp_run(1500, 0) == 1500
    assert dev_slots.clamp_run(1500, 1200) == cap - 1200
    assert dev_slots.clamp_run(1500, 5000) == 1
    assert dev_slots.clamp_wait(1200) == 1200
    assert dev_slots.clamp_wait(5000) == cap - dev_slots.MIN_RUN_S
    assert dev_slots.DEFAULT_WAIT_S + dev_slots.DEFAULT_RUN_S > cap  # default needs clamping
    assert 1200 + dev_slots.clamp_run(dev_slots.DEFAULT_RUN_S, 1200) <= cap


def test_env_overrides(monkeypatch) -> None:
    monkeypatch.setenv("HPIPE_DEV_TEST_SLOTS", "3")
    monkeypatch.setenv("HPIPE_DEV_SLOT_WAIT_S", "99999")
    monkeypatch.setenv("HPIPE_DEV_TEST_TIMEOUT_S", "bogus")
    assert dev_slots.slot_count() == 3
    assert dev_slots.wait_limit_s() == dev_slots.TOTAL_CAP_S - dev_slots.MIN_RUN_S
    assert dev_slots.run_limit_s() == dev_slots.DEFAULT_RUN_S


def test_run_timeout_kills_the_process_and_flags_timed_out() -> None:
    info: dict = {}
    code_src = "import time; print('partial', flush=True); time.sleep(60)"
    start = time.monotonic()
    code, out, _err = dev_mcp._run([sys.executable, "-c", code_src], timeout=2, info=info)
    assert time.monotonic() - start < 30
    assert code == -1 and info["timed_out"] is True
    assert "partial" in out


def test_wsl_pytest_reports_busy_when_the_slot_is_held(tmp_path: Path, monkeypatch) -> None:
    locks = tmp_path / "locks"
    monkeypatch.setenv("HPIPE_DEV_LOCK_DIR", str(locks))
    monkeypatch.setenv("HPIPE_DEV_TEST_SLOTS", "1")
    monkeypatch.setenv("HPIPE_DEV_SLOT_WAIT_S", "0")
    wt = tmp_path / "wt-1"
    wt.mkdir()
    held = dev_slots.try_acquire("other-wt", locks, 1)
    assert held is not None
    try:
        payload = dev_mcp.call_tool("wsl_pytest", {"worktree": str(wt)})
    finally:
        held.release()
    assert payload["busy"] is True
    assert payload["message"] == "busy: another test run holds the slot"
    assert payload["holders"][0]["worktree"] == "other-wt"


def test_progress_notification_is_sent_when_a_token_is_given(monkeypatch) -> None:
    sent: list = []
    monkeypatch.setattr(dev_mcp, "_send", sent.append)
    monkeypatch.setattr(dev_mcp, "PROGRESS_EVERY_S", 0.0)
    monkeypatch.setattr(dev_mcp, "call_tool",
                        lambda *a, **k: (dev_mcp.report_progress("x"), {"ok": 1})[1])
    dev_mcp._tools_call({"name": "t", "arguments": {}, "_meta": {"progressToken": "tok"}},
                        lambda: False)
    assert sent and sent[0]["method"] == "notifications/progress"
    assert sent[0]["params"]["progressToken"] == "tok"
    sent.clear()
    dev_mcp.report_progress("after")  # token cleared after the call
    assert sent == []
