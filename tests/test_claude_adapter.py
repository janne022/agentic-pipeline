"""Offline tests for the Claude Code adapter (issue #274). The real ``claude`` binary is never run."""
import json
import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "conformance"))

from claude_fake import FakeClaude  # noqa: E402
from agentic_pipeline import claude_adapter as ca  # noqa: E402
from agentic_pipeline import model_routing as mr  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]
HEAD = "a" * 40
OWN = {"run_id": "run-1", "lease_id": "lease-1", "head_sha": HEAD, "generation": 1}
TASK = {"feature_id": "feature-a", "milestone_id": "M1"}


def make(tmp_path, **kw):
    fake = FakeClaude()
    adapter = ca.ClaudeAdapter(project_dir=tmp_path, transport_factory=fake, executable="claude", **kw)
    return fake, adapter


def start(adapter, role="backend-worker", **own):
    return adapter.start(TASK, role, "do it", {**OWN, **own})


def flag(argv, name):
    return argv[argv.index(name) + 1]


def test_start_runs_in_worktree_with_role_flags(tmp_path):
    fake, adapter = make(tmp_path)
    record = start(adapter)
    argv = fake.last.argv
    assert fake.last.cwd == tmp_path.resolve()
    assert argv[:2] == ["claude", "-p"] and "stream-json" in argv
    assert flag(argv, "--session-id") == record["session_id"]
    assert flag(argv, "--permission-mode") == "acceptEdits"
    assert flag(argv, "--tools") == "Read,Grep,Glob,Edit,Write,Bash"
    allowed = flag(argv, "--allowedTools").split(",")
    assert "mcp__apipe-dev__wsl_pytest" in allowed  # g0:allow:secrets #274 tool name, not a secret
    assert flag(argv, "--disallowedTools") == "Task,Agent"
    assert flag(argv, "--max-turns") == "50"
    assert flag(argv, "--setting-sources") == "project,local"
    assert "--strict-mcp-config" in argv and "--mcp-config" not in argv and "--bare" not in argv
    assert "--model" in argv  # manifest claude_model "sonnet" for backend-worker


@pytest.mark.parametrize("role", ["backend-worker", "frontend-worker"])
def test_write_worker_argv_names_its_agent(tmp_path, role):
    _, adapter = make(tmp_path)
    argv = adapter.command(ca.role_configuration(role), "p", "s", resume=False, model=None)
    assert flag(argv, "--agent") == role
    assert argv.index("--agent") < argv.index("--") == len(argv) - 2


def test_read_only_argv_has_no_agent(tmp_path):
    _, adapter = make(tmp_path)
    argv = adapter.command(ca.role_configuration("qa-judge"), "p", "s", resume=False, model=None)
    assert "--agent" not in argv


def test_mcp_role_tools_are_not_builtin_tools():
    cfg = ca.role_configuration("frontend-worker")
    assert "mcp__Claude_Browser__navigate" in cfg["tools"]  # g0:allow:secrets #311 tool name, not a secret
    assert all(":" not in t and not t.startswith("mcp__") for t in cfg["builtin_tools"])
    assert "navigate" not in " ".join(cfg["builtin_tools"])
    designer = ca.role_configuration("designer")
    assert "mcp__penpot__execute_code" in designer["tools"]
    assert designer["builtin_tools"] == ["Read", "Grep", "Glob", "Write", "Edit"]


def test_reviewer_tools_are_restricted_not_just_preapproved(tmp_path):
    fake, adapter = make(tmp_path)
    start(adapter, "qa-judge")
    argv = fake.last.argv
    assert flag(argv, "--permission-mode") == "dontAsk"
    assert flag(argv, "--permission-prompts") == "none"
    assert flag(argv, "--tools") == "Read,Grep,Glob"
    assert flag(argv, "--allowedTools") == "Read,Grep,Glob"
    assert flag(argv, "--disallowedTools") == "Bash,Edit,Write,NotebookEdit,MultiEdit,Task,Agent"
    assert not any(a.startswith("mcp__") for a in argv)


def test_prompt_goes_after_separator_and_mcp_config_is_pinned(tmp_path):
    fake, adapter = make(tmp_path, mcp_config=tmp_path / "mcp.json", max_turns=7)
    adapter.start(TASK, "backend-worker", "--dangerously-skip-permissions", OWN)  # g0:allow:secrets #274 test string, not a secret
    argv = fake.last.argv
    assert argv[-2:] == ["--", "--dangerously-skip-permissions"]  # g0:allow:secrets #274 test string, not a secret
    assert argv.count("--dangerously-skip-permissions") == 1  # g0:allow:secrets #274 test string, not a secret
    assert flag(argv, "--mcp-config") == str(tmp_path / "mcp.json") and flag(argv, "--max-turns") == "7"


@pytest.mark.parametrize("mode", ["plan", "acceptEdits", "bypassPermissions", "auto"])
def test_loosened_reviewer_mode_refused(tmp_path, mode):
    fake, adapter = make(tmp_path, read_only_permission_mode=mode)
    with pytest.raises(ca.ClaudeAdapterError) as exc:
        start(adapter, "qa-judge")
    assert exc.value.code == "unsafe_reviewer_permissions" and fake.launches == 0


def test_wall_clock_timeout_terminates_group(tmp_path):
    now = [0.0]
    fake, adapter = make(tmp_path, timeout_seconds=10, clock=lambda: now[0])
    start(adapter)
    fake.last.init()
    assert adapter.observe("run-1")["state"] == "running"
    now[0] = 11.0
    obs = adapter.observe("run-1")
    assert obs["state"] == "failed" and obs["failure_reason"] == "wall_clock_timeout"
    assert fake.last.group_terminated == 1


def test_init_errors_fail_fast(tmp_path):
    fake, adapter = make(tmp_path)
    start(adapter)
    fake.last.queue.append({"type": "system", "subtype": "init", "session_id": fake.last.session_id,
                            "mcp_server_errors": ["boom"]})
    obs = adapter.observe("run-1")
    assert obs["state"] == "failed" and obs["failure_reason"] == "init_errors:mcp_server_errors"
    assert fake.last.group_terminated == 1


def test_error_result_reads_errors_not_result(tmp_path):
    fake, adapter = make(tmp_path)
    start(adapter)
    fake.last.queue += [{"type": "result", "subtype": "error_max_turns", "is_error": True,
                         "session_id": fake.last.session_id, "result": "SHOULD NOT BE READ",
                         "errors": ["turn limit"]}]
    fake.last.code = 1
    obs = adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="failed", observed=obs)
    assert obs["state"] == "failed" and receipt["output_excerpt"] == "turn limit"
    fake2, adapter2 = make(tmp_path)
    start(adapter2)
    fake2.last.queue.append({"type": "result", "subtype": "success", "is_error": True,
                             "session_id": fake2.last.session_id, "result": "x"})
    fake2.last.code = 0
    assert adapter2.observe("run-1")["state"] == "failed"


def test_refusals_start_no_process(tmp_path):
    fake, adapter = make(tmp_path)
    with pytest.raises(ca.ClaudeAdapterError) as exc:
        start(adapter, "no-such-role")
    assert exc.value.code == "unsupported_role"
    with pytest.raises(ca.ClaudeAdapterError) as exc:
        adapter.start(TASK, "backend-worker", "  ", OWN)
    assert exc.value.code == "empty_context"
    with pytest.raises(ca.ClaudeAdapterError) as exc:
        start(adapter, worktree=str(tmp_path / "elsewhere"))
    assert exc.value.code == "worktree_mismatch"
    missing = ca.ClaudeAdapter(project_dir=tmp_path / "gone", transport_factory=fake)
    with pytest.raises(ca.ClaudeAdapterError) as exc:
        start(missing)
    assert exc.value.code == "worktree_missing"
    with pytest.raises(ca.ClaudeAdapterError) as exc:
        start(adapter, head_sha="abc")
    assert exc.value.code == "invalid_head_sha"
    assert fake.launches == 0


MODEL = ("anthropic", "claude-test-model")


def _router(available):
    policy = json.loads((REPO_ROOT / ".apipe/model-policy.json").read_text("utf-8"))
    for tier in ("strong", "standard", "cheap"):
        policy["tiers"][tier] = {"provider": MODEL[0], "model": MODEL[1]}
    policy["allowlist"].update(provider=MODEL[0], allowed_providers=[MODEL[0]], allowed_models=[MODEL[1]])
    policy["allowlist"]["tier_defaults"] = {k: MODEL[1] for k in policy["allowlist"]["tier_defaults"]}
    return mr.DispatchRouter(mr.validate_model_policy(policy), mr.StaticAvailability(available), harness="claude")


def test_router_model_used_and_recorded(tmp_path):
    fake, adapter = make(tmp_path, router=_router({MODEL[0]: [MODEL[1]]}))
    record = start(adapter)
    argv = fake.last.argv
    assert argv[argv.index("--model") + 1] == MODEL[1]
    assert record["routing"]["resolved_model"] == MODEL[1]
    fake.last.complete()
    receipt = adapter.build_receipt("run-1", outcome="completed")
    assert receipt["routing"]["resolved_model"] == MODEL[1]


def test_router_exception_becomes_routing_failed_without_message(tmp_path):
    class Boom:
        def route(self, *args):
            raise RuntimeError("secret text")

    fake, adapter = make(tmp_path, router=Boom())
    with pytest.raises(ca.ClaudeAdapterError) as exc:
        start(adapter)
    assert (exc.value.code, exc.value.category) == ("routing_failed", "CONFIG_ERROR")
    assert "secret text" not in str(exc.value) and isinstance(exc.value.__cause__, RuntimeError)
    assert fake.launches == 0


def test_unavailable_model_refused_without_fallback(tmp_path):
    fake, adapter = make(tmp_path, router=_router({}))
    with pytest.raises(ca.ClaudeAdapterError) as exc:
        start(adapter)
    assert exc.value.code == "model_unavailable"
    assert fake.launches == 0


def test_completed_receipt_contents(tmp_path):
    fake, adapter = make(tmp_path)
    record = start(adapter)
    fake.last.complete("all done", edited="src/x.py")
    obs = adapter.observe("run-1")
    assert obs["state"] == "completed" and obs["terminal"] and obs["exit_status"] == 0
    receipt = adapter.build_receipt("run-1", outcome="completed", summary="ok")
    assert receipt["session_id"] == record["session_id"]
    assert receipt["exit_status"] == 0 and receipt["output_excerpt"] == "all done"
    assert receipt["files_touched_reported"] == ["src/x.py"]
    assert receipt["authenticated"] is False and receipt["controller_validation_required"] is True
    assert adapter.submit_result(receipt)["trusted"] is False


def test_tampered_receipt_and_claimed_completion_rejected(tmp_path):
    fake, adapter = make(tmp_path)
    start(adapter)
    fake.last.interrupt()
    adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="completed")
    with pytest.raises(ca.ClaudeAdapterError) as exc:
        adapter.submit_result(receipt)
    assert exc.value.code == "unverified_completion"
    fake.last.complete()
    adapter.observe("run-1")
    good = adapter.build_receipt("run-1", outcome="completed")
    with pytest.raises(ca.ClaudeAdapterError) as exc:
        adapter.submit_result({**good, "summary": "tampered"})
    assert exc.value.code == "receipt_digest_mismatch"


def test_error_result_and_mismatched_session_fail_closed(tmp_path):
    fake, adapter = make(tmp_path)
    start(adapter)
    fake.last.fail("error_max_turns")
    obs = adapter.observe("run-1")
    assert obs["state"] == "failed" and obs["native_status"] == "error_max_turns"

    fake2, adapter2 = make(tmp_path)
    start(adapter2)
    fake2.last.queue.append({"type": "system", "subtype": "init", "session_id": "someone-else"})
    fake2.last.complete()
    assert adapter2.observe("run-1")["state"] == "unknown"

    fake3, adapter3 = make(tmp_path)
    start(adapter3)
    fake3.last.code = 0  # exited cleanly with no result event
    assert adapter3.observe("run-1")["state"] == "unknown"


def test_running_until_exit(tmp_path):
    fake, adapter = make(tmp_path)
    start(adapter)
    fake.last.init()
    assert adapter.observe("run-1")["state"] == "running"


def test_output_and_events_are_bounded(tmp_path):
    fake, adapter = make(tmp_path)
    start(adapter)
    t = fake.last
    for i in range(ca.MAX_TOOL_CALLS + 50):
        t.queue.append({"type": "assistant", "message": {"content": [
            {"type": "tool_use", "id": f"t{i}", "name": "Edit", "input": {"file_path": f"f{i}.py"}}]}})
    t.queue.append({"type": "_malformed"})
    t.complete("x" * 100000)
    first = adapter.observe("run-1")
    assert len(first["tool_calls"]) == ca.MAX_TOOL_CALLS
    obs = adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="completed", observed=obs)
    assert len(receipt["output_excerpt"]) == ca.MAX_EXCERPT_CHARS
    assert len(receipt["files_touched_reported"]) <= ca.MAX_FILES_TOUCHED
    assert obs["malformed_events"] == 1


def test_cancel_terminates_group(tmp_path):
    fake, adapter = make(tmp_path)
    start(adapter)
    result = adapter.cancel("run-1")
    assert fake.last.group_terminated == 1
    assert result["group_terminated"] and result["cancelled"] and result["automatic_replay"] is False


def test_cancel_after_completion_is_not_cancelled(tmp_path):
    fake, adapter = make(tmp_path)
    start(adapter)
    fake.last.complete()
    result = adapter.cancel("run-1")
    assert result["already_terminal"] is True and result["cancelled"] is False


def test_recover_semantics(tmp_path):
    fake, adapter = make(tmp_path)
    record = start(adapter)
    assert adapter.recover("run-1")["reason"] == "run_still_active"
    fake.last.interrupt()
    rec = adapter.recover("run-1")
    assert rec["recovered"] is False and rec["automatic_replay"] is False and fake.launches == 1
    resumed = adapter.recover("run-1", resume_prompt="continue")
    assert resumed["resumed"] is True and resumed["recovered"] is False
    assert resumed["automatic_replay"] is False and resumed["work_preserved_claimed"] is False
    argv = fake.last.argv
    assert argv[argv.index("--resume") + 1] == record["session_id"] and "--session-id" not in argv
    assert fake.launches == 2
    fake.last.complete()
    assert adapter.recover("run-1")["recovered"] is True


def test_reviewer_receipts_refused_and_worker_role_gate(tmp_path):
    fake, adapter = make(tmp_path)
    start(adapter, "qa-judge")
    fake.last.complete()
    adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="completed")
    for call in (adapter.submit_review_receipt, adapter.submit_result):
        with pytest.raises(ca.ClaudeAdapterError) as exc:
            call(receipt)
        assert exc.value.code == "unsupported_reviewer_provenance"
    fake2, adapter2 = make(tmp_path)
    start(adapter2, "planner")
    fake2.last.complete()
    adapter2.observe("run-1")
    with pytest.raises(ca.ClaudeAdapterError) as exc:
        adapter2.submit_worker_receipt(object(), adapter2.build_receipt("run-1", outcome="completed"),
                                       expected_revision=1, idempotency_key="k")
    assert exc.value.code == "unsupported_receipt_role"


def test_capabilities_claim_nothing_verified(tmp_path):
    _, adapter = make(tmp_path)
    caps = adapter.capabilities()
    assert caps["verified"] == [] and "stream_json_event_shapes" in caps["unverified_protocol"]
    with pytest.raises(ca.ClaudeAdapterError):
        adapter.capabilities(verified=["start"])


def test_tests_never_resolve_a_real_claude_binary():
    # Every adapter in this file gets a fake factory; the real transport is only
    # reachable through SubprocessTransport, exercised below with a stub script.
    assert ca.SubprocessTransport().returncode() is None


@pytest.mark.skipif(os.name != "posix", reason="process groups")
def test_subprocess_transport_kills_whole_group(tmp_path):
    pidfile = tmp_path / "child.pid"
    stub = tmp_path / "stub.sh"
    stub.write_text(textwrap.dedent(f"""\
        #!/bin/sh
        sleep 300 &
        echo $! > {pidfile}
        echo '{{"type":"system","subtype":"init","session_id":"s"}}'
        echo 'not json'
        wait
        """), encoding="utf-8")
    stub.chmod(0o755)
    transport = ca.SubprocessTransport()
    transport.launch([str(stub)], tmp_path)
    deadline = time.monotonic() + 10
    events: list = []
    while time.monotonic() < deadline and len(events) < 2:
        events += transport.drain(10)
        time.sleep(0.05)
    assert [e["type"] for e in events] == ["system", "_malformed"]
    child = int(pidfile.read_text())
    os.kill(child, 0)  # alive
    assert transport.returncode() is None
    assert transport.terminate_group() is True
    assert transport.returncode() is not None
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("grandchild survived group termination")
    assert subprocess.run(["true"]).returncode == 0


def test_live_probe_is_inert_without_run():
    proc = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "probe_claude_adapter_live.py")],
                          capture_output=True, text=True, check=False)
    assert proc.returncode == 0 and "pass --run" in proc.stdout
