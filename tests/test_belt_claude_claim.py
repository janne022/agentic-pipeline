"""#652: an atomic per-run claim, a store safe against concurrent writers, a clear stale-entry wait."""
from __future__ import annotations

import socket
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "conformance"))

from test_belt_claude import Rig  # noqa: E402
from test_belt_claude_resume import PidClaude, _ports, _start  # noqa: E402

from agentic_pipeline import belt_claude  # noqa: E402


def test_two_belts_racing_on_one_run_id_launch_exactly_once(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    claudes = [PidClaude(), PidClaude()]
    ports = [_ports(rig, c, state, lambda pid: True) for c in claudes]
    barrier, results = threading.Barrier(2), [None, None]

    def go(i: int) -> None:
        barrier.wait()
        results[i] = _start(ports[i])

    threads = [threading.Thread(target=go, args=(i,)) for i in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(c.launches for c in claudes) == 1
    assert sum(1 for r in results if r.get("orphan_wait")) == 1


def test_stale_launching_wait_names_store_claim_and_run_id(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    store = belt_claude.RunStore(state)
    store.put("r1", {"run_id": "r1", "launching": True})
    claude = PidClaude()
    run = _start(_ports(rig, claude, state, lambda pid: False))
    wait = run["orphan_wait"]
    assert claude.launches == 0
    assert str(store.path) in wait and str(store.claim_path("r1")) in wait and "r1" in wait
    assert "remove the entry r1" in wait


def test_claim_without_record_waits_and_names_the_claim(tmp_path):
    rig, state = Rig(tmp_path), tmp_path / "state"
    assert belt_claude.RunStore(state).claim("r1")
    claude = PidClaude()
    run = _start(_ports(rig, claude, state, lambda pid: False))
    assert claude.launches == 0 and str(belt_claude.RunStore(state).claim_path("r1")) in run["orphan_wait"]


def test_hostname_failure_launches_nothing_and_is_a_wait(tmp_path, monkeypatch):
    rig, state = Rig(tmp_path), tmp_path / "state"

    def boom():
        raise OSError("no hostname")

    monkeypatch.setattr(socket, "gethostname", boom)
    claude = PidClaude()
    run = _start(_ports(rig, claude, state, lambda pid: False))
    assert claude.launches == 0 and "host name" in run["orphan_wait"]
    assert belt_claude.RunStore(state).get("r1") is None


def test_write_ahead_failure_wait_names_the_lock_path(tmp_path, monkeypatch):
    rig, state = Rig(tmp_path), tmp_path / "state"
    monkeypatch.setattr(belt_claude, "LOCK_WAIT_SECONDS", 0.05)
    store = belt_claude.RunStore(state)
    store.path.parent.mkdir(parents=True, exist_ok=True)
    lock = Path(f"{store.path}.lock")
    monkeypatch.setattr(belt_claude.RunStore, "get", lambda self, run_id: None)
    monkeypatch.setattr(belt_claude.RunStore, "put", lambda self, run_id, rec: (_ for _ in ()).throw(
        belt_claude.ClaudeAdapterError("run_store_locked", f"{lock}: held; remove it if no belt is running")))
    claude = PidClaude()
    run = _start(_ports(rig, claude, state, lambda pid: False))
    assert claude.launches == 0
    assert str(lock) in run["orphan_wait"] and "remove it if no belt is running" in run["orphan_wait"]


def test_concurrent_puts_of_different_run_ids_lose_no_record(tmp_path):
    n = 8
    barrier = threading.Barrier(n)
    stores = [belt_claude.RunStore(tmp_path / "state") for _ in range(n)]

    def go(i: int) -> None:
        barrier.wait()
        for j in range(5):
            stores[i].put(f"r{i}-{j}", {"run_id": f"r{i}-{j}"})

    threads = [threading.Thread(target=go, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(stores[0].load()) == n * 5
