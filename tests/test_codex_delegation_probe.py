import importlib.util
import json
import subprocess
from pathlib import Path


spec = importlib.util.spec_from_file_location("codex_probe", Path(__file__).resolve().parents[1] / "scripts" / "probe_codex_delegation.py")
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def events(*values):
    return "\n".join(json.dumps(value) for value in values)


def collab(tool, receivers, states):
    return {"type": "item.completed", "item": {"type": "collab_tool_call", "tool": tool,
            "status": "completed", "receiver_thread_ids": receivers, "agents_states": states}}


def test_final_message_and_empty_wait_are_not_delegation_evidence():
    output = events(collab("wait", [], {}), {"type": "item.completed", "item": {"type": "agent_message", "text": "child said SECRET"}}, {"type": "turn.completed"})
    result = probe.summarize(output, 0, "SECRET")
    assert result["status"] == "unverified"
    assert not result["spawn_event_with_child"]
    assert "SECRET" not in json.dumps(result)


def test_requires_spawn_and_completion_for_same_child():
    spawn = collab("spawn_agent", ["child-a"], {})
    wait = collab("wait", ["child-a"], {"child-a": {"status": "completed", "message": "MARKER"}})
    output = events(spawn, wait, {"type": "turn.completed"})
    assert probe.summarize(output, 0, "MARKER")["status"] == "observed"
    assert probe.summarize(output, 1, "MARKER")["status"] == "unverified"
    wrong_child = collab("wait", ["child-b"], {"child-b": {"status": "completed", "message": "MARKER"}})
    assert probe.summarize(events(spawn, wrong_child, {"type": "turn.completed"}), 0, "MARKER")["status"] == "unverified"
    assert probe.summarize(events(wait, spawn, {"type": "turn.completed"}), 0, "MARKER")["status"] == "unverified"
    assert probe.summarize(events({"type": "turn.completed"}, spawn, wait), 0, "MARKER")["status"] == "unverified"
    assert probe.summarize(events(spawn, wait, {"type": "turn.completed"}) + "\nnot json", 0, "MARKER")["status"] == "unverified"


def test_failed_or_malformed_event_never_claims_success():
    spawn = collab("spawn_agent", ["a"], {})
    wait = collab("wait", ["a"], {"a": {"status": "failed", "message": "MARKER"}})
    result = probe.summarize(events(spawn, wait, {"type": "turn.failed"}) + "\nnot json", 0, "MARKER")
    assert result["status"] == "unverified"
    assert result["turn_failed_or_error"]
    assert result["malformed_event_lines"] == 1


def test_malformed_event_types_fail_closed_without_crashing():
    spawn = collab("spawn_agent", ["a"], {})
    wait = collab("wait", ["a"], {"a": {"status": "completed", "message": "MARKER"}})
    for malformed in ({"type": []}, {"type": {}}, {}, {"type": None}):
        result = probe.summarize(events(spawn, malformed, wait, {"type": "turn.completed"}), 0, "MARKER")
        assert result["status"] == "unverified"
        assert result["malformed_event_lines"] == 1


def test_no_codex_does_not_invoke_subprocess(monkeypatch):
    monkeypatch.setattr(probe.shutil, "which", lambda _: None)
    assert probe.run_probe()["status"] == "unavailable"


def test_runner_uses_read_only_ephemeral_session_and_does_not_emit_raw_output(monkeypatch):
    calls = []
    monkeypatch.setattr(probe.shutil, "which", lambda _: "codex")

    def fake_run(command, **kwargs):
        calls.append(command)
        if "--version" in command:
            return subprocess.CompletedProcess(command, 0, "codex-cli 1.2.3\n", "")
        return subprocess.CompletedProcess(command, 0, events({"type": "turn.completed"}), "PRIVATE ERROR")

    monkeypatch.setattr(probe.subprocess, "run", fake_run)
    result = probe.run_probe()
    assert calls[1][1:5] == ["-s", "read-only", "-a", "never"]
    assert "--ephemeral" in calls[1]
    assert result["status"] == "unverified"
    assert "PRIVATE ERROR" not in json.dumps(result)
