import importlib.util
import io
import json
import threading
from pathlib import Path
from types import SimpleNamespace
spec = importlib.util.spec_from_file_location(
    "app_server_probe", Path(__file__).resolve().parents[1] / "scripts" / "probe_codex_app_server.py"
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def activity(kind, child="child", root="root", turn="turn"):
    return {"method": "item/completed", "params": {"threadId": root, "turnId": turn, "item": {
        "type": "subAgentActivity", "agentThreadId": child, "agentPath": "/root/worker", "kind": kind}}}


def completion(status="completed", root="root", turn="turn"):
    return {"method": "turn/completed", "params": {"threadId": root, "turn": {"id": turn, "status": status}}}


def history(text="NONCE", status="completed"):
    return {"data": [{"status": status, "items": [{"type": "agentMessage", "text": text}]}],
            "nextCursor": None}


def ready():
    ev = probe.Evidence("root", "NONCE")
    ev.turn_id = "turn"
    for row in (activity("started"), activity("completed"), completion()):
        ev.accept(row)
    return ev


def test_observed_child_requires_matching_native_lifecycle_and_history():
    ev = ready()
    assert ev.child() == "child"
    assert ev.verify_history("child", history())
    assert not ev.verify_history("other", history())
    assert not ev.verify_history("child", history("invented"))
    assert not ev.verify_history("child", history(status="failed"))
    assert not ev.verify_history("child", {**history(), "nextCursor": "more"})
    earlier_only = history()
    earlier_only["data"][0]["items"].append({"type": "agentMessage", "text": "different final"})
    assert not ev.verify_history("child", earlier_only)


def test_forged_or_unfinished_children_and_wrong_order_fail_closed():
    for rows in ((activity("completed"), completion()),
                 (activity("started"), activity("completed", "other"), completion()),
                 (activity("started"), activity("completed"), completion("failed")),
                 (activity("started"), activity("completed"), activity("interrupted"), completion()),
                 (activity("started", "root"), activity("completed", "root"), completion())):
        ev = probe.Evidence("root", "NONCE")
        ev.turn_id = "turn"
        for row in rows:
            ev.accept(row)
        assert ev.child() is None


def test_foreign_root_or_ambiguous_child_cannot_supply_evidence():
    ev = probe.Evidence("root", "NONCE")
    ev.turn_id = "turn"
    for row in (activity("started", root="another"), activity("completed", root="another"), completion()):
        ev.accept(row)
    assert ev.child() is None
    ev = probe.Evidence("root", "NONCE")
    ev.turn_id = "turn"
    for row in (activity("started", "one"), activity("completed", "one"),
                activity("started", "two"), activity("completed", "two"), completion()):
        ev.accept(row)
    assert ev.child() is None


def test_nested_child_cannot_be_mistaken_for_a_direct_delegation():
    ev = probe.Evidence("root", "NONCE")
    ev.turn_id = "turn"
    nested_start, nested_end = activity("started"), activity("completed")
    for event in (nested_start, nested_end):
        event["params"]["item"]["agentPath"] = "/root/worker/nested"
        ev.accept(event)
    ev.accept(completion())
    assert ev.child() is None


def test_unreadable_version_cannot_start_a_probe(monkeypatch, tmp_path):
    monkeypatch.setattr(probe.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(probe, "safe_scratch", lambda _: True)
    monkeypatch.setattr(probe.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=1, stdout=""))
    monkeypatch.setattr(probe.subprocess, "Popen", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError()))
    assert probe.run_probe(tmp_path)["reason"] == "codex_version_unavailable"


def test_missing_executable_and_unsafe_scratch_never_start_a_session(monkeypatch, tmp_path):
    monkeypatch.setattr(probe.shutil, "which", lambda _: None)
    assert probe.run_probe(tmp_path)["status"] == "unavailable"
    monkeypatch.setattr(probe.shutil, "which", lambda _: "codex")
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(probe.subprocess, "run", lambda *args, **kwargs: (_ for _ in ()).throw(AssertionError()))
    assert probe.run_probe(tmp_path)["reason"] == "scratch_not_isolated"


def test_malformed_activity_fails_closed():
    ev = ready()
    ev.accept({"method": "item/completed", "params": {"threadId": "root", "item": {
        "type": "subAgentActivity", "agentThreadId": [], "agentPath": "/root/worker", "kind": "started"}}})
    assert ev.child() is None


def test_wrong_turn_and_conflicting_path_fail_closed():
    ev = probe.Evidence("root", "NONCE")
    ev.turn_id = "turn"
    for row in (activity("started"), activity("completed"), completion(turn="other")):
        ev.accept(row)
    assert ev.child() is None
    ev = probe.Evidence("root", "NONCE")
    ev.turn_id = "turn"
    changed = activity("completed")
    changed["params"]["item"]["agentPath"] = "/root/different"
    for row in (activity("started"), changed, completion()):
        ev.accept(row)
    assert ev.child() is None
    ev = probe.Evidence("root", "NONCE")
    ev.turn_id = "turn"
    for row in (activity("started"), activity("completed", turn="other"), completion()):
        ev.accept(row)
    assert ev.child() is None


def test_unhashable_method_and_kind_fail_closed():
    ev = ready()
    ev.accept({"method": []})
    assert ev.child() is None
    ev = probe.Evidence("root", "NONCE")
    malformed = activity("started")
    malformed["params"]["item"]["kind"] = []
    ev.accept(malformed)
    assert ev.invalid


def test_child_activity_after_root_completion_fails_closed():
    ev = ready()
    ev.accept(activity("started", "late"))
    assert ev.child() is None


def test_probe_uses_persisted_read_only_session_and_verified_child(monkeypatch, tmp_path):
    monkeypatch.setattr(probe.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(probe, "safe_scratch", lambda _: True)
    monkeypatch.setattr(probe.secrets, "token_hex", lambda _: "fixed")
    monkeypatch.setattr(probe.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout="codex-cli 1.2.3\n"))
    responses = [
        {"id": 1, "result": {}},
        {"id": 2, "result": {"thread": {"id": "root", "ephemeral": False}}},
        {"id": 3, "result": {"turn": {"id": "turn", "status": "inProgress"}}},
        activity("started"), activity("completed"), completion(),
        {"id": 4, "result": history("APP_SERVER_PROBE_fixed")},  # g0:allow:secrets #130 synthetic marker
    ]

    class FakeProcess:
        def __init__(self, *args, **kwargs):
            self.stdin = io.StringIO()
            self.stdout = io.StringIO("\n".join(json.dumps(event) for event in responses) + "\n")
            self.args = args
            self.stopped = False

        def poll(self):
            return 0 if self.stopped else None

        def terminate(self):
            self.stopped = True

        def wait(self, timeout):
            return 0

    processes = []
    def popen(*args, **kwargs):
        process = FakeProcess(*args, **kwargs)
        processes.append(process)
        return process

    monkeypatch.setattr(probe.subprocess, "Popen", popen)
    result = probe.run_probe(tmp_path, timeout=5)
    assert result["status"] == "observed"
    assert result["persisted_session"] and result["child_history_verified"]
    assert result["workdir_cleanup_ok"] and processes[0].stopped
    assert "APP_SERVER_PROBE_fixed" not in json.dumps(result)  # g0:allow:secrets #130 synthetic marker


def test_blocked_reader_cannot_report_success_or_block_cleanup(monkeypatch, tmp_path):
    monkeypatch.setattr(probe.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(probe, "safe_scratch", lambda _: True)
    monkeypatch.setattr(probe.secrets, "token_hex", lambda _: "fixed")
    monkeypatch.setattr(probe.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout="codex-cli 1.2.3\n"))
    rows = [{"id": 1, "result": {}}, {"id": 2, "result": {"thread": {"id": "root", "ephemeral": False}}},
            {"id": 3, "result": {"turn": {"id": "turn"}}}, activity("started"), activity("completed"),
            completion(), {"id": 4, "result": history("APP_SERVER_PROBE_fixed")}]  # g0:allow:secrets #130 synthetic marker
    unblock = threading.Event()

    class HeldPipe:
        def __iter__(self):
            for row in rows:
                yield json.dumps(row) + "\n"
            unblock.wait(5)

        def close(self):
            raise AssertionError("must not close a pipe held by a reader")

    class Process:
        stdin = io.StringIO()
        stdout = HeldPipe()
        def poll(self): return None
        def terminate(self): pass
        def wait(self, timeout): return 0

    monkeypatch.setattr(probe.subprocess, "Popen", lambda *args, **kwargs: Process())
    try:
        result = probe.run_probe(tmp_path, timeout=5)
        assert result["status"] == "unverified"
        assert result["reason"] == "reader_not_stopped"
    finally:
        unblock.set()


def test_cleanup_exception_cannot_report_observed(monkeypatch, tmp_path):
    monkeypatch.setattr(probe.shutil, "which", lambda _: "codex")
    monkeypatch.setattr(probe, "safe_scratch", lambda _: True)
    monkeypatch.setattr(probe.secrets, "token_hex", lambda _: "fixed")
    monkeypatch.setattr(probe.subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
        returncode=0, stdout="codex-cli 1.2.3\n"))
    rows = [{"id": 1, "result": {}}, {"id": 2, "result": {"thread": {"id": "root", "ephemeral": False}}},
            {"id": 3, "result": {"turn": {"id": "turn"}}}, activity("started"), activity("completed"),
            completion(), {"id": 4, "result": history("APP_SERVER_PROBE_fixed")}]  # g0:allow:secrets #130 synthetic marker

    class FailingInput(io.StringIO):
        fail = True
        def close(self):
            if self.fail:
                self.fail = False
                raise OSError("cannot close pipe")
            return super().close()

    class Process:
        def __init__(self):
            self.stdin = FailingInput()
            self.stdout = io.StringIO("\n".join(json.dumps(row) for row in rows) + "\n")
        def poll(self): return None
        def terminate(self): pass
        def wait(self, timeout): return 0

    monkeypatch.setattr(probe.subprocess, "Popen", lambda *args, **kwargs: Process())
    result = probe.run_probe(tmp_path, timeout=5)
    assert result["status"] == "unverified"
    assert not result["workdir_cleanup_ok"]
