"""Offline tests for the Codex adapter against a fake app-server (issue #134, PR 1).

No provider is contacted. The fake replays shapes recorded by the probes; anything
the probes never recorded must resolve to ``unknown``, never to completion.
"""
import sys
import textwrap
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "conformance"))

from codex_fake import THREAD, TURN, FakeAppServer  # noqa: E402
from agentic_pipeline import codex_adapter as cx  # noqa: E402

HEAD = "a" * 40
OWNERSHIP = {"run_id": "run-1", "lease_id": "lease-1", "head_sha": HEAD, "generation": 1}
TASK = {"feature_id": "feature-a", "milestone_id": "M1"}
APPROVAL = "item/commandExecution/requestApproval"  # g0:allow:secrets #134 protocol method name


def make(role=cx.ROLE_IMPLEMENTER, *, clock=None, **kw):
    server = FakeAppServer()
    adapter = cx.CodexAdapter(project_dir=Path.cwd(), transport=server, version=cx.TESTED_VERSION,
                              clock=clock or (lambda: 1000.0), **kw)
    return server, adapter


def start(adapter, role=cx.ROLE_IMPLEMENTER, **own):
    return adapter.start(TASK, role, "do it", {**OWNERSHIP, **own})


def test_version_parsing_and_support():
    assert cx.parse_version("codex-cli 0.166.0-alpha.5.1\n") == cx.TESTED_VERSION
    assert cx.parse_version("codex-cli 0.166.0-alpha.5.1; rm") is None
    assert cx.parse_version(None) is None
    assert not cx.version_supported("9.9.9")


def test_unsupported_version_refused_before_any_request():
    server = FakeAppServer()
    adapter = cx.CodexAdapter(project_dir=Path.cwd(), transport=server, version="9.9.9")
    with pytest.raises(cx.CodexAdapterError, match="unsupported_version"):
        start(adapter)
    assert server.log == []


def test_start_sends_recorded_shapes_and_binds_thread():
    server, adapter = make()
    run = start(adapter)
    assert server.methods() == ["initialize", "initialized", "thread/start", "turn/start"]
    thread_params = dict(server.log)["thread/start"]
    assert thread_params["approvalPolicy"] == "never" and thread_params["ephemeral"] is False
    assert thread_params["sandbox"] == "workspace-write"
    assert dict(server.log)["turn/start"]["input"] == [{"type": "text", "text": "do it"}]
    assert run["session_id"] == THREAD and run["authenticated"] is False


def test_reviewer_requests_read_only_sandbox():
    server, adapter = make()
    start(adapter, cx.ROLE_REVIEWER)
    assert dict(server.log)["thread/start"]["sandbox"] == "read-only"
    assert dict(server.log)["turn/start"]["sandboxPolicy"] == {"type": "readOnly"}


def test_permissive_reviewer_sandbox_refused_without_a_session():
    server, adapter = make(reviewer_sandbox="workspace-write")
    with pytest.raises(cx.CodexAdapterError, match="unsafe_reviewer_permissions"):
        start(adapter, cx.ROLE_REVIEWER)
    assert server.threads_started == 0


@pytest.mark.parametrize("bad", [{"thread": {"id": THREAD, "ephemeral": True}}, {"thread": {"id": ""}}, {}, None])
def test_invalid_thread_start_fails_closed(bad):
    server, adapter = make()
    server.request = lambda method, params, _orig=server.request: (
        bad if method == "thread/start" else _orig(method, params))
    with pytest.raises(cx.CodexAdapterError, match="invalid_native_session"):
        start(adapter)
    assert adapter._runs == {}


def test_missing_turn_id_fails_closed():
    server, adapter = make()
    server.request = lambda method, params, _orig=server.request: (
        {"turn": {}} if method == "turn/start" else _orig(method, params))
    with pytest.raises(cx.CodexAdapterError, match="invalid_native_session"):
        start(adapter)


def test_duplicate_run_refused():
    server, adapter = make()
    start(adapter)
    with pytest.raises(cx.CodexAdapterError, match="duplicate_run"):
        start(adapter)
    assert server.threads_started == 1


@pytest.mark.parametrize("own, code", [
    ({"run_id": ""}, "invalid_ownership"), ({"lease_id": None}, "invalid_ownership"),
    ({"head_sha": "ABC"}, "invalid_head_sha")])
def test_ownership_validation(own, code):
    _, adapter = make()
    with pytest.raises(cx.CodexAdapterError, match=code):
        start(adapter, **own)


def test_dead_transport_is_not_owned():
    server, adapter = make()
    server.close()
    with pytest.raises(cx.CodexAdapterError, match="server_not_owned"):
        start(adapter)


def test_observe_in_progress_within_grace_is_running_then_unknown():
    now = [1000.0]
    server, adapter = make(clock=lambda: now[0])
    start(adapter)
    assert adapter.observe("run-1")["state"] == "running"
    now[0] += 60
    # The in-progress status string was never recorded: after the grace window it is unknown.
    assert adapter.observe("run-1")["state"] == "unknown"


def test_observe_completed_requires_final_agent_message():
    server, adapter = make()
    start(adapter)
    server.turn_status = "completed"
    server.items = [{"type": "commandExecution", "id": "c", "status": "completed"}]
    adapter._clock = lambda: 5000.0
    assert adapter.observe("run-1")["state"] == "unknown"
    server.complete()
    observed = adapter.observe("run-1")
    assert observed["state"] == "completed" and observed["terminal"] is True
    assert observed["tool_calls"][0]["tool"] == "commandExecution"


@pytest.mark.parametrize("rows", [
    {"data": [], "nextCursor": None},
    {"data": [{"status": "completed", "items": []}, {"status": "completed", "items": []}], "nextCursor": None},
    {"data": [{"status": "completed", "items": [{"type": "agentMessage", "text": "x"}]}], "nextCursor": "more"},
    {"data": "nope"}, [], None])
def test_malformed_turn_listing_is_never_completion(rows):
    server, adapter = make()
    start(adapter)
    adapter._clock = lambda: 5000.0
    server.rows_override = rows
    assert adapter.observe("run-1")["state"] == "unknown"


def test_native_error_on_listing_is_unknown_not_completed():
    server, adapter = make()
    start(adapter)
    server.fail_methods.add("thread/turns/list")
    assert adapter.observe("run-1")["state"] == "unknown"


def test_failed_turn_notification_overrides_completed_history():
    server, adapter = make()
    start(adapter)
    server.complete()
    server.events[0]["params"]["turn"]["status"] = "failed"
    assert adapter.observe("run-1")["state"] == "unknown"


def test_events_for_other_threads_are_ignored():
    server, adapter = make()
    start(adapter)
    server.complete()
    server.events[0]["params"]["threadId"] = "other"
    assert adapter.observe("run-1")["state"] == "completed"


def test_server_requests_are_rejected_and_recorded_never_approved():
    server, adapter = make()
    start(adapter)
    server.events.append({"id": 77, "method": APPROVAL,
                          "params": {"threadId": THREAD}})
    observed = adapter.observe("run-1")
    assert server.rejected == [(77, "adapter does not authorize actions")]
    assert observed["denied_requests"] == [{"method": APPROVAL}]


def test_child_sessions_come_from_subagent_activity():
    server, adapter = make()
    start(adapter)
    server.events.append({"method": "item/completed", "params": {
        "threadId": THREAD, "turnId": TURN,
        "item": {"type": "subAgentActivity", "agentThreadId": "child1", "agentPath": "/root/a",
                 "kind": "completed"}}})
    server.complete()
    assert adapter.observe("run-1")["child_sessions"] == [
        {"parent_session_id": THREAD, "child_session_id": "child1", "status": "completed"}]


def test_cancel_requires_readback_before_claiming_cancelled():
    server, adapter = make()
    start(adapter)
    result = adapter.cancel("run-1")
    assert dict(server.log)["turn/interrupt"] == {"threadId": THREAD, "turnId": TURN}
    assert result["cancelled"] is True and result["state"] == "interrupted"
    assert result["automatic_replay"] is False


def test_cancel_after_completion_is_not_a_cancellation():
    server, adapter = make()
    start(adapter)
    server.complete()
    server.request = lambda method, params, _orig=server.request: (
        {} if method == "turn/interrupt" else _orig(method, params))
    result = adapter.cancel("run-1")
    assert result["cancelled"] is False and result["already_terminal"] is True


def test_recover_never_replays():
    server, adapter = make()
    start(adapter)
    server.interrupt()
    recovered = adapter.recover("run-1")
    assert recovered["recovered"] is False and recovered["automatic_replay"] is False
    assert recovered["action"] == "manual_resume_required"
    server.complete()
    done = adapter.recover("run-1")
    assert done["recovered"] is True and done["automatic_replay"] is False


def test_unknown_run_refused():
    _, adapter = make()
    with pytest.raises(cx.CodexAdapterError, match="unknown_run"):
        adapter.observe("nope")


# --- receipts ---

def completed_receipt(adapter, server, **kw):
    start(adapter)
    server.complete()
    adapter.observe("run-1")
    return adapter.build_receipt("run-1", outcome="completed", summary="ok", **kw)


def test_receipt_roundtrip_is_an_untrusted_claim():
    server, adapter = make()
    receipt = completed_receipt(adapter, server)
    assert receipt["kind"] == "codex_thread_receipt" and receipt["authenticated"] is False
    accepted = adapter.submit_result(receipt)
    assert accepted["trusted"] is False and accepted["claim"] is True


def test_missing_observation_never_completes():
    server, adapter = make()
    start(adapter)
    receipt = adapter.build_receipt("run-1", outcome="completed", observed={"state": "completed"})
    adapter._observed.clear()
    with pytest.raises(cx.CodexAdapterError, match="unverified_completion"):
        adapter.submit_result(receipt)


def test_completed_receipt_over_non_completed_observation_refused():
    server, adapter = make()
    start(adapter)
    server.interrupt()
    adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="completed")
    with pytest.raises(cx.CodexAdapterError, match="unverified_completion"):
        adapter.submit_result(receipt)


@pytest.mark.parametrize("field, value", [
    ("lease_id", "other"), ("session_id", "thr_other"), ("run_id", "run-2"),
    ("milestone_id", "M9"), ("head_sha", "b" * 40)])
def test_receipt_binding_mismatch(field, value):
    server, adapter = make()
    receipt = completed_receipt(adapter, server)
    forged = {**receipt, field: value}
    forged.pop("receipt_sha256")
    with pytest.raises(cx.CodexAdapterError, match="unknown_run|receipt_binding_mismatch"):
        adapter.submit_result(forged)


def test_receipt_digest_tamper_detected():
    server, adapter = make()
    receipt = completed_receipt(adapter, server)
    with pytest.raises(cx.CodexAdapterError, match="receipt_digest_mismatch"):
        adapter.submit_result({**receipt, "summary": "tampered"})


def test_receipt_observation_tamper_detected():
    server, adapter = make()
    receipt = completed_receipt(adapter, server)
    forged = {**receipt, "tool_calls": []}
    forged.pop("receipt_sha256")
    with pytest.raises(cx.CodexAdapterError, match="receipt_observation_mismatch"):
        adapter.submit_result(forged)


def test_authentication_claim_refused():
    server, adapter = make()
    receipt = completed_receipt(adapter, server)
    with pytest.raises(cx.CodexAdapterError, match="unsupported_authentication_claim"):
        adapter.submit_result({**receipt, "authenticated": True})


def test_reviewer_receipts_always_refused():
    server, adapter = make()
    start(adapter, cx.ROLE_REVIEWER)
    server.complete()
    adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="completed", summary="APPROVED")
    for submit in (adapter.submit_result, adapter.submit_review_receipt):
        with pytest.raises(cx.CodexAdapterError, match="unsupported_reviewer_provenance"):
            submit(receipt)


def test_worker_receipt_requests_verification_only_when_completed():
    server, adapter = make()
    calls = []

    class Controller:
        def request_milestone_verification(self, *args, **kwargs):
            calls.append((args, kwargs))
            return {"ok": True}

    receipt = completed_receipt(adapter, server)
    out = adapter.submit_worker_receipt(Controller(), receipt, expected_revision=3, idempotency_key="k")
    assert out["worker_claim_trusted"] is False and len(calls) == 1
    assert calls[0][1]["head_sha"] == HEAD and calls[0][1]["lease_id"] == "lease-1"


def test_worker_receipt_for_blocked_run_never_reaches_controller():
    server, adapter = make()
    start(adapter)
    server.interrupt()
    adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="blocked")

    class Controller:
        def request_milestone_verification(self, *a, **k):
            raise AssertionError("must not be called")

    with pytest.raises(cx.CodexAdapterError, match="incomplete_run"):
        adapter.submit_worker_receipt(Controller(), receipt, expected_revision=1, idempotency_key="k")


def test_self_review_by_name_or_thread_refused():
    with pytest.raises(cx.CodexAdapterError, match="self_review_rejected"):
        cx.assert_distinct_reviewer(author_id="A", reviewer_id="a")
    with pytest.raises(cx.CodexAdapterError, match="self_review_rejected"):
        cx.assert_distinct_reviewer(author_id=None, reviewer_id=None, author_session_id="t", reviewer_session_id="t")
    cx.assert_distinct_reviewer(author_id="a", reviewer_id="b", author_session_id="t1", reviewer_session_id="t2")


def test_capabilities_claim_nothing_verified():
    _, adapter = make()
    caps = adapter.capabilities()
    assert caps["verified"] == []
    assert "submit_review_receipt" not in caps["unverified"]
    assert {"start", "observe", "cancel", "recover"} <= set(caps["unverified"])
    assert "turn_interrupt_parameters" in caps["unverified_protocol"]
    with pytest.raises(cx.CodexAdapterError, match="unverified_capability_claim"):
        adapter.capabilities(verified=["start"])


# --- real stdio transport against a scripted local process (no codex, no provider) ---

SCRIPT = textwrap.dedent("""
    import json, sys
    for line in sys.stdin:
        msg = json.loads(line)
        if msg.get("method") == "initialize":
            print(json.dumps({"method": "note", "params": {"threadId": "t"}}), flush=True)
            print(json.dumps({"id": 9, "method": "@APPROVAL@", "params": {}}), flush=True)
            print(json.dumps({"id": msg["id"], "result": {}}), flush=True)
        elif msg.get("method") == "boom":
            print(json.dumps({"id": msg["id"], "error": {"code": -1, "message": "x"}}), flush=True)
        elif msg.get("method") == "hang":
            pass
        elif msg.get("method") == "garbage":
            print("not json", flush=True)
""")


def scripted_transport(tmp_path, **kw):
    script = tmp_path / "server.py"
    script.write_text(SCRIPT.replace("@APPROVAL@", APPROVAL), encoding="utf-8")
    transport = cx.StdioTransport(tmp_path, executable=sys.executable, **kw)
    transport.command = lambda: [sys.executable, str(script)]
    return transport.start()


def test_stdio_transport_correlates_replies_and_keeps_server_messages(tmp_path):
    transport = scripted_transport(tmp_path)
    try:
        assert transport.request("initialize", {}) == {}
        events = transport.drain()
        assert [e.get("method") for e in events] == ["note", APPROVAL]
        with pytest.raises(cx.CodexAdapterError, match="native_error"):
            transport.request("boom", {})
        with pytest.raises(cx.CodexAdapterError, match="malformed_server_response"):
            transport.request("garbage", {})
    finally:
        transport.close()
    assert not transport.alive()


def test_stdio_transport_times_out(tmp_path):
    transport = scripted_transport(tmp_path, request_timeout=0.3)
    try:
        with pytest.raises(cx.CodexAdapterError, match="server_timeout"):
            transport.request("hang", {})
    finally:
        transport.close()


def test_stdio_command_has_no_listener_and_requires_codex():
    transport = cx.StdioTransport(Path.cwd(), executable="codex")
    assert transport.command() == ["codex", "app-server", "--enable", "multi_agent"]
    missing = cx.StdioTransport(Path.cwd(), executable=None)
    missing.executable = None
    with pytest.raises(cx.CodexAdapterError, match="codex_not_found"):
        missing.command()


def test_live_probe_is_inert_without_run_flag(monkeypatch, capsys):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import probe_codex_adapter_live as probe
    monkeypatch.setattr(sys, "argv", ["probe"])
    assert probe.main() == 0
    assert "--run" in capsys.readouterr().out
