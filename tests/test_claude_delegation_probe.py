import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location(
    "claude_probe", Path(__file__).resolve().parents[1] / "scripts" / "probe_claude_delegation.py"
)
probe = importlib.util.module_from_spec(spec)
spec.loader.exec_module(probe)


def message(kind, parent, *content):
    return {"type": kind, "parent_tool_use_id": parent, "message": {"content": list(content)}}


def stream(*events):
    return "\n".join(json.dumps(event) for event in events)


def events():
    return [message("assistant", None, {"type": "tool_use", "name": "Agent", "id": "child"}),
            message("assistant", "child", {"type": "text", "text": "MARKER"}),
            message("user", None, {"type": "tool_result", "tool_use_id": "child", "is_error": False,
                                   "content": [{"type": "text", "text": "MARKER"}]}),
            {"type": "result", "subtype": "success", "is_error": False, "result": "MARKER"}]


def test_completed_child_and_matching_root_result_required():
    rows = events()
    assert probe.summarize(stream(*rows), 0, "MARKER")["status"] == "observed"
    child_prompt = {"type": "user", "parent_tool_use_id": "child", "message": {"content": "prompt"}}
    assert probe.summarize(stream(rows[0], child_prompt, *rows[1:]), 0, "MARKER")["status"] == "observed"
    assert probe.summarize(stream(*rows), 1, "MARKER")["status"] == "unverified"
    assert probe.summarize(stream(*rows[1:]), 0, "MARKER")["status"] == "unverified"
    rows[2]["message"]["content"][0]["tool_use_id"] = "other"
    assert probe.summarize(stream(*rows), 0, "MARKER")["status"] == "unverified"


def test_invented_root_result_failed_child_and_wrong_order_are_not_evidence():
    rows = events()
    assert probe.summarize(stream(rows[3]), 0, "MARKER")["status"] == "unverified"
    rows[2]["message"]["content"][0]["is_error"] = True
    assert probe.summarize(stream(*rows), 0, "MARKER")["status"] == "unverified"
    rows = events()
    assert probe.summarize(stream(rows[0], rows[2], rows[1], rows[3]), 0, "MARKER")["status"] == "unverified"
    assert probe.summarize(stream(rows[0], rows[1], rows[3], rows[2]), 0, "MARKER")["status"] == "unverified"


def test_malformed_stream_fails_closed_without_leaking_text():
    rows = events()
    rows[2]["message"]["content"][0]["tool_use_id"] = ["child"]
    result = probe.summarize(stream(*rows) + "\nnot-json", 0, "MARKER")
    assert result["status"] == "unverified"
    assert "MARKER" not in json.dumps(result)
    assert probe.summarize(stream(*events()) + "\nnot-json", 0, "MARKER")["status"] == "unverified"


def test_tool_result_needs_marker_and_a_boolean_non_error():
    for content in (None, "other", [], [{"type": "image", "text": "MARKER"}],
                    [{"type": "text", "text": 4}]):
        rows = events()
        rows[2]["message"]["content"][0]["content"] = content
        assert probe.summarize(stream(*rows), 0, "MARKER")["status"] == "unverified"
    for error in (True, None, "false", 0):
        rows = events()
        rows[2]["message"]["content"][0]["is_error"] = error
        assert probe.summarize(stream(*rows), 0, "MARKER")["status"] == "unverified"
    rows = events()
    block = rows[2]["message"]["content"][0]
    del block["is_error"]
    block["content"] = "result: MARKER"
    assert probe.summarize(stream(*rows), 0, "MARKER")["status"] == "observed"


def test_missing_executable_and_timeout_are_safe(monkeypatch):
    monkeypatch.setattr(probe.shutil, "which", lambda _: None)
    assert probe.run_probe()["status"] == "unavailable"
    monkeypatch.setattr(probe.shutil, "which", lambda _: "claude")
    monkeypatch.setattr(probe.tempfile, "TemporaryDirectory", lambda **_: __import__("contextlib").nullcontext("."))
    def run(argv, **kwargs):
        if "--version" in argv:
            return SimpleNamespace(returncode=0, stdout="2.1.315 (Claude Code)")
        assert "--restricted" in argv and "--no-session-persistence" in argv
        assert "--disallowedTools" in argv and kwargs["stdin"] == subprocess.DEVNULL
        raise subprocess.TimeoutExpired(argv, 1)
    monkeypatch.setattr(probe.subprocess, "run", run)
    assert probe.run_probe(timeout=1)["status"] == "unverified"
