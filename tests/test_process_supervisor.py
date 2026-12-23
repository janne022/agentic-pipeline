"""Trusted worker process supervision (#168).

Linux is authoritative: the supervisor relies on PR_SET_CHILD_SUBREAPER and /proc.
Elsewhere it must be unavailable and every attestation must fail closed.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

import pytest

from agentic_pipeline import process_supervisor as ps
from agentic_pipeline.controller import Controller, ControllerError
from agentic_pipeline.native_adapter import _DETACHING_WORKER, _wait_for_pid_file, _wait_past_start_tick

linux_only = pytest.mark.skipif(sys.platform != "linux", reason="process supervision is Linux-only")
TEST_REPO = "janne022/agentic-pipeline"  # g0:allow:secrets docs/pipeline-v2/program.md public repository identifier

SLEEPER = [sys.executable, "-c", "import time; time.sleep(60)"]
IGNORE_TERM = """
import pathlib, signal, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
pathlib.Path(sys.argv[1]).write_text("ready")
time.sleep(60)
"""
# Middle process waits for a go-file before exiting; its grandchild scrubs its environment.
SCRUBBED_GRANDCHILD = r"""
import os, sys, time
pid_file, go_file = sys.argv[1], sys.argv[2]
child = os.fork()
if child == 0:
    os.setsid()
    grandchild = os.fork()
    if grandchild == 0:
        os.execve(sys.executable, [sys.executable, "-c", "import time; time.sleep(60)"], {})
    with open(pid_file + ".tmp", "w") as fh:
        fh.write(str(grandchild))
    os.replace(pid_file + ".tmp", pid_file)
    while go_file != "-" and not os.path.exists(go_file):
        time.sleep(0.01)
    os._exit(0)
os.waitpid(child, 0)
open(pid_file + ".middle-gone", "w").close()
time.sleep(60)
"""


def _contract() -> dict:
    return {
        "id": "supervised", "version": 1, "schema_version": 2, "contract_sha256": "0" * 64,
        "requirements": [{"id": "REQ-1", "description": "one", "assurance": [{"kind": "scenario", "reference": "s;one"}]}],
        "coverage": [{"requirement_id": "REQ-1", "case_ids": ["s;one", "s;fails"], "layer": "unit"}],
        "milestones": [{"id": "M1", "depends_on": [], "requirements": ["REQ-1"], "case_ids": ["s;one", "s;fails"], "failure_case_ids": ["s;fails"],
                        "surfaces": ["controller"], "risk": "low", "architecture": "controller-sqlite",
                        "visible_behavior": False}],
    }


def _leased(ctrl: Controller, path: Path, fid: str = "sup") -> dict:
    st = ctrl.create_feature(fid, repository=TEST_REPO, worktree_path=str(path), branch="main",
                             base_sha="a" * 40, idempotency_key="create-" + fid)
    st = ctrl.approve_contract(fid, contract=_contract(), expected_revision=st["revision"], approver="planner",
                               idempotency_key="approve-" + fid)
    return ctrl.acquire_lease(fid, "M1", worker_id="w", run_id="r", expected_revision=st["revision"],
                              idempotency_key="lease-" + fid)


def _alive(identity: tuple[int, int] | None) -> bool:
    if identity is None:
        return False
    info = ps.read_proc(identity[0])
    return info is not None and info.start_time == identity[1] and info.state != "Z"


def _identity(pid: int | None) -> tuple[int, int] | None:
    info = ps.read_proc(pid) if pid is not None else None
    return (info.pid, info.start_time) if info is not None else None


def _kill(identity: tuple[int, int] | None) -> None:
    if identity is not None and _alive(identity):
        os.kill(identity[0], signal.SIGKILL)
        try:
            os.waitpid(identity[0], 0)
        except ChildProcessError:
            return


def _wait_file(path: Path, timeout_s: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if path.exists():
            return True
        time.sleep(0.01)
    return False


def _forbid_signals(patch: pytest.MonkeyPatch, *, allowed_pids: set[int] | None = None) -> list:
    """Spy on every signalling primitive the supervisor uses; fail on a disallowed target."""
    calls: list = []
    real_kill, real_killpg = os.kill, os.killpg
    allowed = allowed_pids

    def kill(pid, sig):
        calls.append(("kill", pid, sig))
        if allowed is None or pid not in allowed:
            pytest.fail(f"unexpected os.kill({pid}, {sig})")
        return real_kill(pid, sig)

    def killpg(pgid, sig):
        calls.append(("killpg", pgid, sig))
        if allowed is None or pgid not in allowed:
            pytest.fail(f"unexpected os.killpg({pgid}, {sig})")
        return real_killpg(pgid, sig)

    def pidfd_send_signal(fd, sig, *args):
        calls.append(("pidfd", fd, sig))
        if allowed is None:
            pytest.fail("unexpected pidfd signal")
        return real_pidfd(fd, sig, *args)

    real_pidfd = getattr(signal, "pidfd_send_signal", None)
    patch.setattr(os, "kill", kill)
    patch.setattr(os, "killpg", killpg)
    if real_pidfd is not None:
        patch.setattr(signal, "pidfd_send_signal", pidfd_send_signal)
    return calls


@pytest.fixture
def supervisor():
    sup = ps.ProcessSupervisor(deadline_s=5.0)
    yield sup
    for roots in list(sup._roots.values()):
        for root in roots:
            if root.popen.returncode is None:
                root.popen.kill()
                root.popen.wait(timeout=5)
    sup.close()


# -- fail closed ---------------------------------------------------------------

def test_unavailable_supervisor_fails_closed_everywhere(tmp_path, monkeypatch):
    monkeypatch.setattr(ps, "_set_subreaper", lambda value: "denied by test")
    sup = ps.ProcessSupervisor()
    caps = sup.capabilities()
    assert caps["available"] is False and caps["reason"]
    assert caps["attests_across_restart"] is False and caps["hostile_process_containment"] is False
    with pytest.raises(RuntimeError, match="unavailable"):
        sup.spawn("lease-x", SLEEPER, cwd=str(tmp_path))
    assert sup.terminate_lease("lease-x") == []
    assert sup.attests_writers_terminated("lease-x") is False

    for process_supervisor in (sup, None):
        ctrl = Controller(tmp_path / f"c-{process_supervisor is None}.db", process_supervisor=process_supervisor)
        lease = _leased(ctrl, tmp_path)
        with pytest.raises(ControllerError) as exc:
            ctrl.spawn_supervised_process("sup", "M1", lease_id=lease["lease"]["lease_id"], argv=SLEEPER)
        assert exc.value.code == "process_supervision_unavailable"
        rec = ctrl.recover_interrupted_worker("sup", "M1", lease_id=lease["lease"]["lease_id"], outcome="no_receipt",
                                              expected_revision=lease["state"]["revision"], idempotency_key="rec")
        assert rec["worker_termination_verified"] is False and rec["cleaned_resources"] == []
        assert rec["termination_requested"] is False
    sup.close()


def test_non_linux_platform_is_unavailable(monkeypatch):
    monkeypatch.setattr(ps.sys, "platform", "darwin")
    sup = ps.ProcessSupervisor()
    assert sup.capabilities()["available"] is False
    assert "not Linux" in sup.capabilities()["reason"]
    assert sup.attests_writers_terminated("any") is False


# -- supervisor ------------------------------------------------------------------

@linux_only
def test_spawn_records_controller_observed_identity(supervisor, tmp_path):
    proc = supervisor.spawn("lease-a", SLEEPER, cwd=str(tmp_path))
    info = ps.read_proc(proc.pid)
    assert info is not None and info.start_time == proc.start_time
    assert proc.pgid == proc.pid == proc.sid  # new session and process group
    assert proc.metadata()["supervisor_instance"] == supervisor.instance_id
    assert supervisor.capabilities()["child_subreaper"] is True


@linux_only
def test_terminate_verifies_process_that_ignores_sigterm(supervisor, tmp_path, monkeypatch):
    ready = tmp_path / "ready"
    proc = supervisor.spawn("lease-a", [sys.executable, "-c", IGNORE_TERM, str(ready)], cwd=str(tmp_path))
    assert _wait_file(ready)
    calls = _forbid_signals(monkeypatch, allowed_pids={proc.pid})
    (result,) = supervisor.terminate_lease("lease-a", grace_s=0.3)
    assert result["outcome"] == "terminated_verified", result
    assert result["exit_code"] == -signal.SIGKILL
    assert any(sig == signal.SIGKILL for _, _, sig in calls)
    assert supervisor.attests_writers_terminated("lease-a") is True
    assert ps.read_proc(proc.pid) is None  # reaped


@linux_only
def test_double_forked_setsid_grandchild_is_found_and_killed(supervisor, tmp_path):
    pid_file = tmp_path / "g.pid"
    proc = supervisor.spawn("lease-a", [sys.executable, "-c", _DETACHING_WORKER, str(pid_file)], cwd=str(tmp_path))
    grandchild = _identity(_wait_for_pid_file(pid_file))
    try:
        assert grandchild is not None
        # The pid file is written before the intermediate exits; wait (bounded, on the
        # condition) for the kernel to reparent the grandchild to this subreaper.
        deadline = time.monotonic() + 5.0
        info = ps.read_proc(grandchild[0])
        while info is not None and info.ppid != os.getpid() and time.monotonic() < deadline:
            time.sleep(0.01)
            info = ps.read_proc(grandchild[0])
        assert info is not None
        assert info.ppid == os.getpid(), "detached grandchild must be reparented to the subreaper"
        assert info.sid != proc.sid
        (result,) = supervisor.terminate_lease("lease-a", grace_s=1.0)
        assert result["outcome"] == "terminated_verified", result
        assert grandchild[0] in result["descendants_signalled"]
        assert not _alive(grandchild) and ps.read_proc(grandchild[0]) is None  # killed and reaped
        assert supervisor.attests_writers_terminated("lease-a") is True
    finally:
        _kill(grandchild)


@linux_only
def test_unattributable_reparented_grandchild_is_unverified_and_never_signalled(supervisor, tmp_path, monkeypatch):
    pid_file = tmp_path / "g.pid"
    supervisor.spawn("lease-a", [sys.executable, "-c", SCRUBBED_GRANDCHILD, str(pid_file), "-"], cwd=str(tmp_path))
    grandchild = _identity(_wait_for_pid_file(pid_file))
    try:
        assert grandchild is not None and _wait_file(Path(str(pid_file) + ".middle-gone"))
        real_signal_identity = supervisor._signal_identity
        signalled = []
        monkeypatch.setattr(supervisor, "_signal_identity",
                            lambda ident, sig: signalled.append(ident) or real_signal_identity(ident, sig))
        (result,) = supervisor.terminate_lease("lease-a", grace_s=0.2)
        assert result["outcome"] == "termination_unverified"
        assert result["reason"] == "unattributed_reparented_processes"
        assert grandchild[0] in result["unattributed_pids"]
        assert grandchild not in signalled and _alive(grandchild)
        assert supervisor.attests_writers_terminated("lease-a") is False
    finally:
        _kill(grandchild)


@linux_only
def test_refresh_keeps_reparented_descendant_attributable(supervisor, tmp_path):
    pid_file, go = tmp_path / "g.pid", tmp_path / "go"
    supervisor.spawn("lease-a", [sys.executable, "-c", SCRUBBED_GRANDCHILD, str(pid_file), str(go)], cwd=str(tmp_path))
    grandchild = _identity(_wait_for_pid_file(pid_file))
    try:
        assert grandchild is not None
        supervisor.refresh()  # grandchild is still linked to the root through its parent
        go.write_text("go")
        assert _wait_file(Path(str(pid_file) + ".middle-gone"))
        assert ps.read_proc(grandchild[0]).ppid == os.getpid()
        (result,) = supervisor.terminate_lease("lease-a", grace_s=1.0)
        assert result["outcome"] == "terminated_verified", result
        assert not _alive(grandchild)
    finally:
        _kill(grandchild)


@linux_only
def test_identity_mismatch_is_never_signalled(supervisor, tmp_path, monkeypatch):
    proc = supervisor.spawn("lease-a", SLEEPER, cwd=str(tmp_path))
    true_start = proc.start_time
    proc.start_time = true_start + 1  # simulate a reused pid: stored identity no longer matches
    with monkeypatch.context() as patch:
        _forbid_signals(patch)
        (result,) = supervisor.terminate_lease("lease-a", grace_s=0.1)
    assert result["outcome"] == "termination_unverified" and result["reason"] == "identity_mismatch"
    assert result["root_status"] == "identity_mismatch" and result["signals_sent"] is False
    assert proc.popen.poll() is None
    assert supervisor.attests_writers_terminated("lease-a") is False
    proc.start_time = true_start


@linux_only
def test_signal_identity_refuses_stale_start_time(supervisor, monkeypatch):
    unrelated = subprocess.Popen(SLEEPER)
    try:
        ident = _identity(unrelated.pid)
        with monkeypatch.context() as patch:
            _forbid_signals(patch)
            assert supervisor._signal_identity((ident[0], ident[1] - 1), signal.SIGKILL) is False
        assert unrelated.poll() is None
    finally:
        unrelated.kill()
        unrelated.wait()


@linux_only
def test_new_supervisor_instance_refuses_to_attest(supervisor, tmp_path):
    proc = supervisor.spawn("lease-a", SLEEPER, cwd=str(tmp_path))
    with ps.ProcessSupervisor() as restarted:
        assert restarted.instance_id != supervisor.instance_id
        assert restarted.terminate_lease("lease-a") == []
        assert restarted.attests_writers_terminated("lease-a") is False
        assert restarted.owns("lease-a", proc.handle_id) is False
    assert proc.popen.poll() is None


@linux_only
def test_terminate_is_idempotent_after_verification(supervisor, tmp_path, monkeypatch):
    supervisor.spawn("lease-a", SLEEPER, cwd=str(tmp_path))
    first = supervisor.terminate_lease("lease-a", grace_s=1.0)
    with monkeypatch.context() as patch:
        _forbid_signals(patch)
        assert supervisor.terminate_lease("lease-a") == first


# -- controller integration --------------------------------------------------------

@linux_only
def test_recovery_cleans_supervised_tree_and_leaves_caller_pids_unresolved(supervisor, tmp_path, monkeypatch):
    ctrl = Controller(tmp_path / "c.db", process_supervisor=supervisor)
    lease = _leased(ctrl, tmp_path)
    lid = lease["lease"]["lease_id"]
    caller = subprocess.Popen(SLEEPER)
    unrelated = subprocess.Popen(SLEEPER)
    pid_file = tmp_path / "g.pid"
    grandchild = None
    try:
        ctrl.register_owned_resource("sup", "M1", lease_id=lid, resource_type="process", resource_id=str(caller.pid))
        ctrl.register_owned_resource("sup", "M1", lease_id=lid, resource_type="container", resource_id="container-1")
        owned = ctrl.spawn_supervised_process("sup", "M1", lease_id=lid,
                                              argv=[sys.executable, "-c", _DETACHING_WORKER, str(pid_file)])
        assert owned["metadata"]["supervised"] is True
        assert owned["metadata"]["supervisor_instance"] == supervisor.instance_id
        grandchild = _identity(_wait_for_pid_file(pid_file))
        assert grandchild is not None
        real_kill = os.kill
        args = dict(lease_id=lid, outcome="runtime_deadline", expected_revision=lease["state"]["revision"],
                    idempotency_key="recover")
        with monkeypatch.context() as patch:
            patch.setattr(os, "kill", lambda pid, sig: pytest.fail("caller pid signalled") if pid in (
                caller.pid, unrelated.pid) else real_kill(pid, sig))
            rec = ctrl.recover_interrupted_worker("sup", "M1", **args)

        assert rec["termination_requested"] is True
        assert rec["worker_termination_verified"] is True
        assert rec["candidate_quiescence_verified"] is False
        (cleaned,) = rec["cleaned_resources"]
        assert cleaned["resource_id"] == owned["resource_id"] and cleaned["outcome"] == "terminated_verified"
        assert cleaned["termination_requested"] is True and cleaned["supervised"] is True
        assert {(r["resource_type"], r["resource_id"], r["outcome"]) for r in rec["unresolved_resources"]} == {
            ("process", str(caller.pid), "unverified_no_supervisor"),
            ("container", "container-1", "unverified_no_supervisor")}
        ckpt = rec["state"]["milestones"]["M1"]["checkpoint"]
        assert ckpt["cleaned_resources"] == rec["cleaned_resources"]
        assert ckpt["unresolved_resources"] == rec["unresolved_resources"]
        assert ckpt["termination_requested"] is True and ckpt["worker_termination_verified"] is True
        assert not _alive(grandchild) and not _alive((owned["metadata"]["pid"], owned["metadata"]["start_time"]))
        assert caller.poll() is None and unrelated.poll() is None
        with ctrl._connect() as conn:
            rows = {r["resource_id"]: (r["status"], r["cleaned_at"] is not None, json.loads(r["metadata_json"]))
                    for r in conn.execute("SELECT * FROM owned_resources WHERE lease_id = ?", (lid,))}
        assert rows[owned["resource_id"]][:2] == ("CLEANED", True)
        assert rows[owned["resource_id"]][2]["termination"]["outcome"] == "terminated_verified"
        assert rows[str(caller.pid)][:2] == ("ACTIVE", False)

        # Duplicate recovery with the same idempotency key returns the receipt and sends no signal.
        with monkeypatch.context() as patch:
            _forbid_signals(patch)
            patch.setattr(supervisor, "terminate_lease", lambda *a, **k: pytest.fail("re-terminated"))
            assert ctrl.recover_interrupted_worker("sup", "M1", **args) == rec
        assert ctrl.verify_journal_replay("sup")

        # A tampered receipt that claims cleanup of the caller-registered pid is rejected.
        forged = dict(rec, cleaned_resources=rec["cleaned_resources"] + [
            {"resource_type": "process", "resource_id": str(caller.pid), "supervised": True,
             "outcome": "terminated_verified"}])
        with ctrl._connect() as conn:
            conn.execute("UPDATE journal_events SET result_snapshot_json = ? WHERE idempotency_key = 'recover'",
                         (json.dumps(forged),))
        with pytest.raises(ControllerError) as stale:
            ctrl.recover_interrupted_worker("sup", "M1", **args)
        assert stale.value.code == "stale_recovery_receipt"
    finally:
        for p in (caller, unrelated):
            p.kill()
            p.wait()
        _kill(grandchild)


@linux_only
def test_restarted_controller_cannot_verify_or_signal_foreign_supervised_process(supervisor, tmp_path, monkeypatch):
    ctrl = Controller(tmp_path / "c.db", process_supervisor=supervisor)
    lease = _leased(ctrl, tmp_path)
    lid = lease["lease"]["lease_id"]
    owned = ctrl.spawn_supervised_process("sup", "M1", lease_id=lid, argv=SLEEPER)
    with ps.ProcessSupervisor() as restarted:
        after_restart = Controller(tmp_path / "c.db", process_supervisor=restarted)
        with monkeypatch.context() as patch:
            _forbid_signals(patch)
            rec = after_restart.recover_interrupted_worker("sup", "M1", lease_id=lid, outcome="no_receipt",
                                                           expected_revision=lease["state"]["revision"],
                                                           idempotency_key="recover")
    assert rec["worker_termination_verified"] is False and rec["cleaned_resources"] == []
    assert rec["termination_requested"] is False
    (entry,) = rec["unresolved_resources"]
    assert entry["resource_id"] == owned["resource_id"]
    assert entry["outcome"] == "unverified_foreign_supervisor_instance"
    assert ps.read_proc(owned["metadata"]["pid"]).state != "Z"


@linux_only
def test_caller_cannot_forge_or_overwrite_supervised_records(supervisor, tmp_path):
    ctrl = Controller(tmp_path / "c.db", process_supervisor=supervisor)
    lease = _leased(ctrl, tmp_path)
    lid = lease["lease"]["lease_id"]
    owned = ctrl.spawn_supervised_process("sup", "M1", lease_id=lid, argv=SLEEPER)
    with pytest.raises(ControllerError) as forged:
        ctrl.register_owned_resource("sup", "M1", lease_id=lid, resource_type="process", resource_id="4242",
                                     metadata={"supervised": True, "supervisor_instance": supervisor.instance_id})
    assert forged.value.code == "supervised_metadata_reserved"
    with pytest.raises(ControllerError) as clobber:
        ctrl.register_owned_resource("sup", "M1", lease_id=lid, resource_type="process",
                                     resource_id=owned["resource_id"])
    assert clobber.value.code == "supervised_resource_conflict"


def _release(ctrl: Controller, path: str, lease: dict) -> dict:
    lid, rev = lease["lease"]["lease_id"], lease["state"]["revision"]
    if path == "checkpoint":
        return ctrl.record_checkpoint("sup", "M1", lease_id=lid, head_sha="a" * 40, changed_paths=[], tests_run=[],
                                      open_criteria=[], owned_resources=[], next_command=[], expected_revision=rev,
                                      idempotency_key="release")
    if path == "verification":
        return ctrl.request_milestone_verification("sup", "M1", lease_id=lid, head_sha="a" * 40, summary="done",
                                                   expected_revision=rev, idempotency_key="release")
    return ctrl.handle_native_compatibility_request("sup", "M1", native_action="kanban_block", lease_id=lid,
                                                    head_sha="a" * 40, reason="wait",
                                                    external_prerequisite="tenant", expected_revision=rev,
                                                    idempotency_key="release")


@linux_only
@pytest.mark.parametrize("path", ["checkpoint", "verification", "block"])
def test_release_paths_terminate_and_verify_or_refuse(supervisor, tmp_path, monkeypatch, path):
    ctrl = Controller(tmp_path / "c.db", process_supervisor=supervisor)
    lease = _leased(ctrl, tmp_path)
    lid = lease["lease"]["lease_id"]
    owned = ctrl.spawn_supervised_process("sup", "M1", lease_id=lid, argv=SLEEPER)
    identity = (owned["metadata"]["pid"], owned["metadata"]["start_time"])

    # A controller without this supervisor cannot prove the writer stopped: release is refused.
    without = Controller(tmp_path / "c.db")
    with monkeypatch.context() as patch:
        _forbid_signals(patch)
        with pytest.raises(ControllerError) as refused:
            _release(without, path, lease)
    assert refused.value.code == "worker_termination_unverified"
    assert _alive(identity)
    with ctrl._connect() as conn:
        assert conn.execute("SELECT status FROM leases WHERE lease_id = ?", (lid,)).fetchone()[0] == "ACTIVE"

    _release(ctrl, path, lease)
    assert not _alive(identity)
    with ctrl._connect() as conn:
        assert conn.execute("SELECT status FROM leases WHERE lease_id = ?", (lid,)).fetchone()[0] == "RELEASED"
        assert conn.execute("SELECT status FROM owned_resources WHERE lease_id = ?", (lid,)).fetchone()[0] == "CLEANED"


@linux_only
def test_expiry_holds_lease_until_supervised_writer_is_verified_stopped(supervisor, tmp_path, monkeypatch):
    ctrl = Controller(tmp_path / "c.db", process_supervisor=supervisor)
    lease = _leased(ctrl, tmp_path)
    lid = lease["lease"]["lease_id"]
    owned = ctrl.spawn_supervised_process("sup", "M1", lease_id=lid, argv=SLEEPER)
    identity = (owned["metadata"]["pid"], owned["metadata"]["start_time"])
    later = time.time() + 7200

    without = Controller(tmp_path / "c.db")
    with monkeypatch.context() as patch:
        _forbid_signals(patch)
        assert without.expire_leases(now_epoch=later) == []
    assert _alive(identity)
    with ctrl._connect() as conn:
        assert conn.execute("SELECT status FROM leases WHERE lease_id = ?", (lid,)).fetchone()[0] == "ACTIVE"

    assert ctrl.expire_leases(now_epoch=later) == [lid]
    assert not _alive(identity)
    expired = ctrl.get_feature("sup")
    rec = ctrl.recover_interrupted_worker("sup", "M1", lease_id=lid, outcome="no_receipt",
                                          expected_revision=expired["revision"], idempotency_key="recover")
    assert rec["worker_termination_verified"] is True
    assert [r["outcome"] for r in rec["cleaned_resources"]] == ["terminated_verified"]


# -- review regressions ------------------------------------------------------------

# Reviewer probe (BLOCKING 1): the root double-forks; the grandchild calls setsid, then execve.
# The grandchild starts a non-daemon writer thread; its main thread then calls the raw exit
# syscall. The leader reads "Z" in /proc/<pid>/stat while the writer keeps appending.
THREAD_ZOMBIE = r'''
import os, sys, time
pid_file, out_file, go_file, keep_env = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4] == "1"
GRAND = """
import ctypes, os, platform, sys, threading, time
path, go = sys.argv[1], sys.argv[2]
def writer():
    while True:
        with open(path, "a") as fh:
            fh.write("x")
        time.sleep(0.01)
threading.Thread(target=writer).start()
while not os.path.exists(go):
    time.sleep(0.01)
ctypes.CDLL(None).syscall({"x86_64": 60, "aarch64": 93}[platform.machine()], 0)
"""
child = os.fork()
if child == 0:
    os.setsid()
    g = os.fork()
    if g == 0:
        os.execve(sys.executable, [sys.executable, "-c", GRAND, out_file, go_file],
                  dict(os.environ) if keep_env else {})
    with open(pid_file + ".tmp", "w") as fh:
        fh.write(str(g))
    os.replace(pid_file + ".tmp", pid_file)
    os._exit(0)
os.waitpid(child, 0)
open(pid_file + ".middle-gone", "w").close()
time.sleep(60)
'''
thread_probe = pytest.mark.skipif(
    sys.platform != "linux" or os.uname().machine not in ("x86_64", "aarch64"),
    reason="raw SYS_exit probe needs Linux on x86_64 or aarch64")


def _size(path: Path) -> int:
    try:
        return path.stat().st_size
    except FileNotFoundError:
        return 0


def _grows(path: Path, window_s: float = 10.0) -> bool:
    """True as soon as ``path`` grows. Pass a short window only to assert that it no longer does."""
    before = _size(path)
    deadline = time.monotonic() + window_s
    while time.monotonic() < deadline:
        if _size(path) > before:
            return True
        time.sleep(0.01)
    return False


def _start_thread_zombie(supervisor, tmp_path: Path, *, keep_env: bool, refresh: bool):
    pid_file, out, go = tmp_path / "g.pid", tmp_path / "out.txt", tmp_path / "go"
    supervisor.spawn("lease-a", [sys.executable, "-c", THREAD_ZOMBIE, str(pid_file), str(out), str(go),
                                 "1" if keep_env else "0"], cwd=str(tmp_path))
    grandchild = _identity(_wait_for_pid_file(pid_file))
    assert grandchild is not None and _wait_file(Path(str(pid_file) + ".middle-gone"))
    assert _wait_file(out)
    if refresh:
        supervisor.refresh()  # token readable while the leader thread is still live
    go.write_text("go")
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and ps.read_proc(grandchild[0]).state != "Z":
        time.sleep(0.01)
    info = ps.read_proc(grandchild[0])
    assert info.state == "Z" and info.defunct is False, "leader is a zombie but its writer thread lives"
    assert _grows(out), "writer thread must still be appending"
    return grandchild, out


@thread_probe
def test_zombie_leader_with_live_thread_is_never_verified(supervisor, tmp_path, monkeypatch):
    grandchild, out = _start_thread_zombie(supervisor, tmp_path, keep_env=False, refresh=False)
    try:
        real_signal_identity = supervisor._signal_identity
        signalled = []
        monkeypatch.setattr(supervisor, "_signal_identity",
                            lambda ident, sig: signalled.append(ident) or real_signal_identity(ident, sig))
        (result,) = supervisor.terminate_lease("lease-a", grace_s=0.2)
        assert result["outcome"] == "termination_unverified", result
        assert result["reason"] == "unattributed_reparented_processes"
        assert grandchild[0] in result["unattributed_pids"]
        assert grandchild not in signalled
        assert supervisor.attests_writers_terminated("lease-a") is False
        assert _grows(out), "the probe's writer is still running, so verification would have been false"
    finally:
        _kill(grandchild)


@thread_probe
def test_attributed_zombie_leader_with_live_thread_is_signalled_until_every_thread_is_gone(supervisor, tmp_path):
    grandchild, out = _start_thread_zombie(supervisor, tmp_path, keep_env=True, refresh=True)
    try:
        (result,) = supervisor.terminate_lease("lease-a", grace_s=0.5)
        assert result["outcome"] == "terminated_verified", result
        assert grandchild[0] in result["descendants_signalled"]
        assert ps.read_proc(grandchild[0]) is None  # every thread gone and the group reaped
        assert not _grows(out, window_s=0.3)
        assert supervisor.attests_writers_terminated("lease-a") is True
    finally:
        _kill(grandchild)


@linux_only
def test_reused_session_id_of_dead_member_is_never_signalled_or_reaped(supervisor, tmp_path, monkeypatch):
    """BLOCKING 2: a session id is not proof once its recorded leader is gone.

    Recreates the reuse deterministically: an unrelated process in its own session
    (pid X, sid X) runs, and the supervisor holds a record of an earlier session-leading
    member with the same pid X but an older start time. That is exactly the state after
    the member died and X was reused.
    """
    proc = supervisor.spawn("lease-a", SLEEPER, cwd=str(tmp_path))
    unrelated = subprocess.Popen(SLEEPER, start_new_session=True)  # started after the root's spawn
    try:
        info = ps.read_proc(unrelated.pid)
        assert info.sid == unrelated.pid and info.ppid == os.getpid()
        dead_member = (unrelated.pid, info.start_time - 1)
        supervisor._members["lease-a"][dead_member] = unrelated.pid  # the old member led session X
        assert info.start_time >= dead_member[1]

        real_signal_identity, real_waitpid, real_kill, real_killpg = (
            supervisor._signal_identity, os.waitpid, os.kill, os.killpg)
        touched = []

        def record_unrelated_touch(pid):
            if pid == unrelated.pid:
                touched.append(pid)

        monkeypatch.setattr(supervisor, "_signal_identity",
                            lambda ident, sig: record_unrelated_touch(ident[0]) or real_signal_identity(ident, sig))
        monkeypatch.setattr(os, "waitpid", lambda pid, opts: record_unrelated_touch(pid) or real_waitpid(pid, opts))
        monkeypatch.setattr(os, "kill", lambda pid, sig: record_unrelated_touch(pid) or real_kill(pid, sig))
        monkeypatch.setattr(os, "killpg", lambda pgid, sig: record_unrelated_touch(pgid) or real_killpg(pgid, sig))
        (result,) = supervisor.terminate_lease("lease-a", grace_s=0.2)
        monkeypatch.undo()
        assert touched == [], "unrelated own-session process was signalled or reaped"
        assert unrelated.poll() is None
        assert result["outcome"] == "termination_unverified"
        assert result["reason"] == "unattributed_reparented_processes"
        assert unrelated.pid in result["unattributed_pids"]
        assert proc.popen.returncode is not None  # the real root was still terminated
    finally:
        unrelated.kill()
        unrelated.wait()


@linux_only
def test_own_session_process_started_before_spawn_is_untouched_and_does_not_block(supervisor, tmp_path):
    unrelated = subprocess.Popen(SLEEPER, start_new_session=True)
    try:
        assert _wait_past_start_tick(unrelated.pid)  # tick resolution: the root must start strictly later
        supervisor.spawn("lease-a", SLEEPER, cwd=str(tmp_path))
        (result,) = supervisor.terminate_lease("lease-a", grace_s=0.5)
        assert result["outcome"] == "terminated_verified", result
        assert unrelated.poll() is None
    finally:
        unrelated.kill()
        unrelated.wait()


@linux_only
@pytest.mark.parametrize("path", ["recovery", "checkpoint", "expiry"])
def test_termination_runs_without_holding_the_write_lock(supervisor, tmp_path, monkeypatch, path):
    import sqlite3

    ctrl = Controller(tmp_path / "c.db", process_supervisor=supervisor)
    lease = _leased(ctrl, tmp_path)
    lid = lease["lease"]["lease_id"]
    ready = tmp_path / "ready"
    ctrl.spawn_supervised_process("sup", "M1", lease_id=lid, argv=[sys.executable, "-c", IGNORE_TERM, str(ready)])
    assert _wait_file(ready)
    real_terminate = supervisor.terminate_lease
    probes = []

    def terminate(lease_id, **kw):
        other = sqlite3.connect(str(tmp_path / "c.db"), timeout=0, isolation_level=None)
        try:
            other.execute("BEGIN IMMEDIATE")  # fails with "database is locked" if the lock is held
            other.execute("ROLLBACK")
            probes.append(True)
        finally:
            other.close()
        return real_terminate(lease_id, grace_s=0.2)

    monkeypatch.setattr(supervisor, "terminate_lease", terminate)
    if path == "recovery":
        rec = ctrl.recover_interrupted_worker("sup", "M1", lease_id=lid, outcome="no_receipt",
                                              expected_revision=lease["state"]["revision"], idempotency_key="rec")
        assert rec["worker_termination_verified"] is True
    elif path == "checkpoint":
        _release(ctrl, "checkpoint", lease)
    else:
        assert ctrl.expire_leases(now_epoch=time.time() + 7200) == [lid]
    assert probes == [True]


@linux_only
def test_release_fails_closed_when_no_termination_outcome_is_stored(supervisor, tmp_path, monkeypatch):
    """A supervised root without a stored outcome (e.g. spawned after the pre-step) blocks release."""
    ctrl = Controller(tmp_path / "c.db", process_supervisor=supervisor)
    lease = _leased(ctrl, tmp_path)
    owned = ctrl.spawn_supervised_process("sup", "M1", lease_id=lease["lease"]["lease_id"], argv=SLEEPER)
    monkeypatch.setattr(ctrl, "_terminate_supervised_before_txn", lambda *a, **k: None)  # g0:allow:secrets #168 private method name, not a credential
    with pytest.raises(ControllerError) as refused:
        _release(ctrl, "verification", lease)
    assert refused.value.code == "worker_termination_unverified"
    assert _alive((owned["metadata"]["pid"], owned["metadata"]["start_time"]))


# -- worker output goes to a file, exit is read without reaping (#666) -----------------

@linux_only
def test_a_supervised_worker_writes_to_its_file_and_its_exit_is_read_before_it_is_reaped(supervisor, tmp_path):
    ctrl = Controller(tmp_path / "c.db", process_supervisor=supervisor)
    lease = _leased(ctrl, tmp_path)
    lid = lease["lease"]["lease_id"]
    out = tmp_path / "streams" / "w.jsonl"
    owned = ctrl.spawn_supervised_process(
        "sup", "M1", lease_id=lid, stdout_path=out,
        argv=[sys.executable, "-c", "import sys; print('x' * 300000); sys.exit(7)"])  # more than a pipe holds
    rid = owned["resource_id"]
    deadline = time.monotonic() + 20
    while ctrl.supervised_process_exit_status(lid, rid) is None and time.monotonic() < deadline:
        time.sleep(0.02)
    assert ctrl.supervised_process_exit_status(lid, rid) == 7  # a worker nobody reads from still exits
    assert out.stat().st_size > 300000 and (out.stat().st_mode & 0o777) == 0o600
    root = supervisor.roots(lid)[0]
    assert root.popen.returncode is None and ps.read_proc(root.pid) is not None  # still a zombie: not reaped
    assert supervisor.attests_writers_terminated(lid) is False  # exiting is not attestation
    _release(ctrl, "checkpoint", lease)  # the controller's release reaps it and verifies the tree
    assert supervisor.attests_writers_terminated(lid) is True


@linux_only
def test_exit_status_is_none_while_running_and_for_unknown_ids(supervisor, tmp_path):
    ctrl = Controller(tmp_path / "c.db", process_supervisor=supervisor)
    lease = _leased(ctrl, tmp_path)
    lid = lease["lease"]["lease_id"]
    owned = ctrl.spawn_supervised_process("sup", "M1", lease_id=lid, argv=SLEEPER)
    assert ctrl.supervised_process_exit_status(lid, owned["resource_id"]) is None
    assert ctrl.supervised_process_exit_status(lid, "1@1") is None
    assert ctrl.supervised_process_exit_status("lease-other", owned["resource_id"]) is None
    assert Controller(tmp_path / "c.db").supervised_process_exit_status(lid, owned["resource_id"]) is None  # no supervisor
    _release(ctrl, "checkpoint", lease)


@linux_only
def test_a_symlinked_stdout_path_is_refused_and_nothing_is_started(supervisor, tmp_path):
    ctrl = Controller(tmp_path / "c.db", process_supervisor=supervisor)
    lease = _leased(ctrl, tmp_path)
    target = tmp_path / "elsewhere"
    target.write_text("keep")
    link = tmp_path / "link.jsonl"
    link.symlink_to(target)
    with pytest.raises(OSError):
        ctrl.spawn_supervised_process("sup", "M1", lease_id=lease["lease"]["lease_id"], argv=SLEEPER, stdout_path=link)
    assert target.read_text() == "keep" and supervisor.roots(lease["lease"]["lease_id"]) == []
