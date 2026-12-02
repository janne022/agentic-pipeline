import base64
import io
import json
from pathlib import Path
import urllib.error

import pytest

from agentic_pipeline import opencode_adapter as oc
from agentic_pipeline.controller import Controller, ControllerError


SESSION = "ses_testabc123"
CHILD = "ses_childabc123"


@pytest.fixture(autouse=True)
def installed_test_version(monkeypatch):
    monkeypatch.setattr(oc, "probe_version", lambda *a, **kw: {
        "available": True, "version": oc.TESTED_VERSION, "supported": True,
        "path": "opencode", "diagnostic": None,
    })


class FakeClient:
    def __init__(self):
        self.calls = []
        self.agent_names = [oc.ROLE_IMPLEMENTER, oc.ROLE_REVIEWER]
        self.status = {}
        self.messages = []
        self.abort_result = True
        self.error_paths = set()
        self.missing_paths = set()
        self.created_sessions = 0
        self.session_response = {"id": SESSION}
        self.health = {"healthy": True, "version": oc.TESTED_VERSION}

    def get(self, path):
        self.calls.append(("GET", path, None))
        if path in self.missing_paths:
            raise oc.OpenCodeAdapterError("server_http_error", "gone", category="INFRA_WAIT", http_status=404)
        if path in self.error_paths:
            raise oc.OpenCodeAdapterError("server_http_error", "failed", category="INFRA_WAIT")
        if path == "/global/health":
            return self.health
        if path == "/agent":
            return [{"name": name, "permission": [
                {"permission": tool, "pattern": "*", "action": "deny"}
                for tool in ("edit", "bash", "task", "webfetch", "websearch", "external_directory")
            ]} for name in self.agent_names]
        if path == "/session/status":
            return self.status
        if path.startswith("/session/") and "/message" in path:
            return self.messages
        raise AssertionError(f"unexpected GET {path}")

    def post(self, path, payload=oc._UNSET):
        self.calls.append(("POST", path, payload))
        if path in self.error_paths:
            raise oc.OpenCodeAdapterError("server_http_error", "failed", category="INFRA_WAIT")
        if path == "/session":
            self.created_sessions += 1
            return dict(self.session_response)
        if path.endswith("/prompt_async"):
            return None
        if path.endswith("/abort"):
            return self.abort_result
        raise AssertionError(f"unexpected POST {path}")


def completed_message():
    return [{
        "info": {"role": "assistant", "sessionID": SESSION, "time": {"completed": 1}, "finish": "stop"},
        "parts": [{
            "type": "tool", "tool": "write", "callID": "call-1",
            "state": {"status": "completed", "metadata": {}},
        }],
    }]


def interrupted_message():
    return [{"info": {"role": "assistant", "sessionID": SESSION}, "parts": []}]


def aborted_message():
    return [{
        "info": {"role": "assistant", "sessionID": SESSION,
                 "error": {"name": "MessageAbortedError"}},
        "parts": [],
    }]


def make_adapter(version=oc.TESTED_VERSION, *, model=None, clock=None):
    client = FakeClient()
    server = oc.OpenCodeServer(Path.cwd(), executable="opencode")
    server._process = type("Process", (), {"poll": lambda self: None})()
    server.client = client
    return oc.OpenCodeAdapter(project_dir=Path.cwd(), version=version, server=server, model=model,
                              **({"clock": clock} if clock else {})), client


def start_run(adapter, *, role=oc.ROLE_IMPLEMENTER, run_id="run-1", lease_id="lease-1"):
    return adapter.start(
        {"feature_id": "feature-a", "milestone_id": "M1"},
        role,
        "Do the bounded task and stop.",
        {"run_id": run_id, "lease_id": lease_id, "head_sha": "a" * 40, "generation": 1},
    )


def test_role_configuration_makes_reviewer_read_only_and_disables_delegation():
    reviewer = oc.role_configuration(oc.ROLE_REVIEWER)
    assert reviewer["permission"]["edit"] == "deny"
    assert reviewer["permission"]["bash"] == "deny"
    assert reviewer["permission"]["task"] == {"*": "deny"}
    implementer = oc.role_configuration(oc.ROLE_IMPLEMENTER)
    assert implementer["permission"]["edit"] == "allow"
    assert implementer["permission"]["bash"] == "allow"
    with pytest.raises(oc.OpenCodeAdapterError, match="unsupported_role"):
        oc.role_configuration("reviewer")


@pytest.mark.parametrize("url", ["http://localhost:1234", "http://0.0.0.0:1234",
                                  "http://127.0.0.1:1234/path", "http://user@127.0.0.1:1234",
                                  "https://127.0.0.1:1234", "http://127.0.0.1:0"])
def test_client_rejects_non_loopback_or_ambiguous_addresses(url):
    with pytest.raises(oc.OpenCodeAdapterError, match="invalid_server_address"):
        oc.OpenCodeClient(url, password="fixture-password")  # g0:allow:secrets #135 synthetic test password


def test_client_sends_basic_auth_only_to_its_loopback_server():
    requests = []
    class Response:
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def read(self): return b'{"healthy":true}'
    def opener(request, **kwargs):
        requests.append(request)
        return Response()
    client = oc.OpenCodeClient("http://127.0.0.1:1234", password="fixture-password", opener=opener)  # g0:allow:secrets #135 synthetic test password
    assert client.get("/global/health") == {"healthy": True}
    assert requests[0].full_url == "http://127.0.0.1:1234/global/health"
    assert requests[0].get_header("Authorization") == "Basic " + base64.b64encode(b"opencode:fixture-password").decode()
    assert oc._NoRedirect().redirect_request(None, None, 302, "Found", {}, "http://example.org/") is None


def test_server_refuses_external_address_and_preselected_port(tmp_path):
    for host, port in [("0.0.0.0", 0), ("localhost", 0), ("127.0.0.1", 1234)]:
        server = oc.OpenCodeServer(tmp_path, executable="opencode", host=host, port=port)
        with pytest.raises(oc.OpenCodeAdapterError, match="invalid_server_address"):
            server.start()


def test_server_uses_native_port_and_new_private_password_per_launch(tmp_path, monkeypatch):
    processes, received, killed = [], [], []
    class Process:
        pid = 12345
        returncode = None
        def __init__(self):
            self.stdout = io.StringIO("opencode server listening on http://127.0.0.1:43210\n")
        def poll(self): return self.returncode
        def terminate(self): self.returncode = 0
        def wait(self, timeout=None): self.returncode = 0; return 0
    def popen(args, **kwargs):
        process = Process()
        processes.append((process, args, kwargs))
        return process
    class Client:
        def __init__(self, url, *, password): received.append((url, password))
        def get(self, path): return {"healthy": True, "version": oc.TESTED_VERSION}
    def kill(args, **kwargs):
        killed.append(args)
        processes[-1][0].returncode = 0
        return type("Result", (), {"returncode": 0})()
    monkeypatch.setattr(oc.subprocess, "Popen", popen)
    monkeypatch.setattr(oc.subprocess, "run", kill)
    monkeypatch.setattr(oc, "OpenCodeClient", Client)
    server = oc.OpenCodeServer(tmp_path, executable="opencode")
    for _ in range(2):
        server.start()
        assert server.port == 43210
        server.stop()
    assert received[0][0] == "http://127.0.0.1:43210"
    assert received[0][1] != received[1][1]
    assert all(p[1][1:] == ["serve", "--hostname", "127.0.0.1", "--port", "0", "--pure"] for p in processes)
    assert all(p[2]["env"]["OPENCODE_SERVER_PASSWORD"] == received[i][1] for i, p in enumerate(processes))
    if oc.os.name == "nt":
        assert all(args[1:3] == ["/PID", "12345"] for args in killed)


@pytest.mark.parametrize("tree_exits", [True, False])
def test_windows_stop_kills_the_process_tree_and_falls_back(tmp_path, monkeypatch, tree_exits):
    calls = []

    class Process:
        pid = 777
        returncode = None

        def poll(self):
            return self.returncode

        def terminate(self):
            calls.append("terminate")
            self.returncode = 1

        def kill(self):
            calls.append("kill")
            self.returncode = 1

        def wait(self, timeout=None):
            if self.returncode is None and not tree_exits:
                raise oc.subprocess.TimeoutExpired("opencode", timeout)
            if self.returncode is None:
                self.returncode = 0
            return self.returncode

    def run(args, **kwargs):
        calls.append(tuple(args))
        return type("Result", (), {"returncode": 0})()
    monkeypatch.setattr(oc, "os", type("FakeOs", (), {"name": "nt", "environ": oc.os.environ})())
    monkeypatch.setattr(oc.subprocess, "run", run)
    server = oc.OpenCodeServer(tmp_path, executable="opencode")
    server._process = Process()
    result = server.stop()
    assert calls[0] == ("taskkill", "/PID", "777", "/T", "/F")
    if tree_exits:
        assert result["outcome"] == "terminated_tree"
        assert result["taskkill_exit_code"] == 0
        assert calls == [("taskkill", "/PID", "777", "/T", "/F")]
    else:
        assert result["outcome"] == "terminated"
        assert calls[1:] == ["terminate"]
    assert server.client is None and server.port == 0


def test_server_does_not_connect_to_an_untrusted_startup_address(tmp_path, monkeypatch):
    class Process:
        returncode = None
        stdout = io.StringIO("opencode server listening on http://example.org:43210\n")
        def poll(self): return None
    monkeypatch.setattr(oc.subprocess, "Popen", lambda *a, **kw: Process())
    connected, stopped = [], []
    monkeypatch.setattr(oc, "OpenCodeClient", lambda *a, **kw: connected.append(a))
    server = oc.OpenCodeServer(tmp_path, executable="opencode", startup_timeout=0.01)
    monkeypatch.setattr(server, "stop", lambda: stopped.append(True))
    with pytest.raises(oc.OpenCodeAdapterError, match="server_start_timeout"):
        server.start()
    assert not connected and stopped


def test_project_configuration_is_written_once_unless_overwrite(tmp_path):
    result = oc.write_project_configuration(tmp_path, model="opencode/big-pickle")
    path = Path(result["path"])
    assert path.is_file() and len(result["sha256"]) == 64
    payload = json.loads(path.read_text(encoding="utf-8"))
    assert set(payload["agent"]) == set(oc.ROLES)
    assert payload["model"] == "opencode/big-pickle"
    with pytest.raises(oc.OpenCodeAdapterError, match="config_exists"):
        oc.write_project_configuration(tmp_path)
    oc.write_project_configuration(tmp_path, overwrite=True)


def test_capabilities_do_not_claim_unverified_operations():
    adapter, _ = make_adapter()
    caps = adapter.capabilities()
    assert caps["version"] == oc.TESTED_VERSION
    assert caps["version_supported"] is True
    assert caps["verified"] == []
    assert "authenticated_reviewer_provenance" in caps["unsupported"]
    assert caps["operations"]["submit_review_receipt"] == "unsupported"
    with pytest.raises(oc.OpenCodeAdapterError, match="unverified_capability_claim"):
        adapter.capabilities(verified=["start", "cancel"])


@pytest.mark.parametrize("extra", [
    {"permission": "edit", "pattern": "*.py", "action": "allow"},
    {"permission": "b*", "pattern": "*", "action": "ask"},
    {"permission": "*", "pattern": "*", "action": "allow"},
])
def test_reviewer_rejects_later_permission_exceptions(extra):
    adapter, client = make_adapter()
    original = client.get
    def get(path):
        rows = original(path)
        if path == "/agent":
            next(row for row in rows if row["name"] == oc.ROLE_REVIEWER)["permission"].append(extra)
        return rows
    client.get = get
    with pytest.raises(oc.OpenCodeAdapterError, match="unsafe_reviewer_permissions"):
        start_run(adapter, role=oc.ROLE_REVIEWER)
    assert client.created_sessions == 0


@pytest.mark.parametrize("extra", [
    {"permission": "external_directory", "pattern": "*", "action": "allow"},
    {"permission": "task", "pattern": "*", "action": "ask"},
    {"permission": "web*", "pattern": "*", "action": "allow"},
])
def test_implementer_rejects_external_directory_task_and_web_exceptions(extra):
    adapter, client = make_adapter()
    original = client.get

    def get(path):
        rows = original(path)
        if path == "/agent":
            next(row for row in rows if row["name"] == oc.ROLE_IMPLEMENTER)["permission"].append(extra)
        return rows
    client.get = get
    with pytest.raises(oc.OpenCodeAdapterError, match="unsafe_implementer_permissions"):
        start_run(adapter)
    assert client.created_sessions == 0


def test_implementer_rejects_missing_or_malformed_permission_evidence():
    for rows in ([{"name": oc.ROLE_IMPLEMENTER}],
                 [{"name": oc.ROLE_IMPLEMENTER, "permission": [{"permission": "edit"}]}]):
        adapter, client = make_adapter()
        original = client.get
        client.get = lambda path, rows=rows, original=original: rows if path == "/agent" else original(path)
        with pytest.raises(oc.OpenCodeAdapterError, match="unsafe_implementer_permissions"):
            start_run(adapter)
        assert client.created_sessions == 0


def test_implementer_may_keep_edit_and_bash_allowed():
    adapter, client = make_adapter()
    original = client.get

    def get(path):
        rows = original(path)
        if path == "/agent":
            rows[0]["permission"] += [
                {"permission": "edit", "pattern": "*", "action": "allow"},
                {"permission": "bash", "pattern": "*", "action": "allow"},
            ]
        return rows
    client.get = get
    assert start_run(adapter)["session_id"] == SESSION


def test_reviewer_rejects_missing_permission_evidence():
    adapter, client = make_adapter()
    original = client.get
    client.get = lambda path: [{"name": oc.ROLE_REVIEWER}] if path == "/agent" else original(path)
    with pytest.raises(oc.OpenCodeAdapterError, match="unsafe_reviewer_permissions"):
        start_run(adapter, role=oc.ROLE_REVIEWER)
    assert client.created_sessions == 0


def test_unsupported_version_fails_closed_before_creating_a_session():
    adapter, client = make_adapter(version="1.19.0")
    with pytest.raises(oc.OpenCodeAdapterError, match="unsupported_version"):
        start_run(adapter)
    assert client.created_sessions == 0


@pytest.mark.parametrize("raw", ["1.18.10-beta.1", "OpenCode 1.18.10", "1.18.10 unexpected"])
def test_version_parser_rejects_prerelease_and_extra_text(raw):
    assert oc.parse_version(raw) is None


def test_supplied_version_cannot_override_failed_or_mismatched_probe(monkeypatch):
    adapter, client = make_adapter()
    monkeypatch.setattr(oc, "probe_version", lambda *a, **kw: {
        "available": False, "version": oc.TESTED_VERSION, "diagnostic": "failed"})
    for _ in range(2):
        with pytest.raises(oc.OpenCodeAdapterError, match="opencode_unavailable"):
            start_run(adapter)
    assert client.created_sessions == 0
    monkeypatch.setattr(oc, "probe_version", lambda *a, **kw: {
        "available": True, "version": "1.19.0", "diagnostic": None})
    with pytest.raises(oc.OpenCodeAdapterError, match="unsupported_version"):
        start_run(adapter)
    assert client.created_sessions == 0


def test_server_version_must_match_executable_before_session_creation():
    adapter, client = make_adapter()
    client.health = {"healthy": True, "version": "1.19.0"}
    with pytest.raises(oc.OpenCodeAdapterError, match="unsupported_version"):
        start_run(adapter)
    assert client.created_sessions == 0


def test_start_uses_configured_role_and_refuses_a_duplicate_run():
    adapter, client = make_adapter()
    record = start_run(adapter)
    assert record["session_id"] == SESSION
    assert record["role"] == oc.ROLE_IMPLEMENTER
    assert record["authenticated"] is False
    prompt = [call for call in client.calls if call[1].endswith("/prompt_async")][0][2]
    assert prompt["agent"] == oc.ROLE_IMPLEMENTER
    assert prompt["parts"][0]["type"] == "text"
    with pytest.raises(oc.OpenCodeAdapterError, match="duplicate_run"):
        start_run(adapter)


def test_start_sends_model_as_provider_and_model_ids():
    adapter, client = make_adapter(model="opencode/big-pickle")
    start_run(adapter)
    prompt = [call for call in client.calls if call[1].endswith("/prompt_async")][0][2]
    assert prompt["model"] == {"providerID": "opencode", "modelID": "big-pickle"}

    invalid, _ = make_adapter(model="not-a-model")
    with pytest.raises(oc.OpenCodeAdapterError, match="invalid_model"):
        start_run(invalid)


def _oc_router(available):
    from agentic_pipeline import model_routing as mr
    root = Path(__file__).resolve().parents[1]
    policy = json.loads((root / ".apipe/model-policy.json").read_text("utf-8"))
    for tier in ("strong", "standard", "cheap"):
        policy["tiers"][tier] = {"provider": "anthropic", "model": "oc-routed"}
    policy["allowlist"].update(provider="anthropic", allowed_providers=["anthropic"], allowed_models=["oc-routed"])
    policy["allowlist"]["tier_defaults"] = {k: "oc-routed" for k in policy["allowlist"]["tier_defaults"]}
    return mr.DispatchRouter(mr.validate_model_policy(policy), mr.StaticAvailability(available), harness="opencode")


def _prompts(client):
    return [call[2] for call in client.calls if call[1].endswith("/prompt_async")]


def test_routed_model_is_sent_and_recorded_in_receipt():
    adapter, client = make_adapter(model="opencode/ignored")
    adapter.router = _oc_router({"anthropic": ["oc-routed"]})
    record = start_run(adapter)
    assert _prompts(client)[0]["model"] == {"providerID": "anthropic", "modelID": "oc-routed"}
    assert record["routing"]["resolved_model"] == "oc-routed"
    receipt = adapter.build_receipt(record, outcome="blocked")
    assert receipt["routing"]["resolved_model"] == "oc-routed"
    assert adapter.submit_result(receipt)["accepted"] is True


def test_unavailable_routed_model_is_refused_before_any_request():
    adapter, client = make_adapter()
    adapter.router = _oc_router({})
    with pytest.raises(oc.OpenCodeAdapterError) as exc:
        start_run(adapter)
    assert exc.value.code == "model_unavailable"
    assert client.calls == []


def test_router_exception_becomes_routing_failed_without_message():
    class Boom:
        def route(self, *args):
            raise RuntimeError("secret text")

    adapter, client = make_adapter()
    adapter.router = Boom()
    with pytest.raises(oc.OpenCodeAdapterError) as exc:
        start_run(adapter)
    assert (exc.value.code, exc.value.category) == ("routing_failed", "CONFIG_ERROR")
    assert "secret text" not in exc.value.diagnostic and "secret text" not in str(exc.value)
    assert isinstance(exc.value.__cause__, RuntimeError)
    assert client.calls == []


def test_start_without_router_sends_no_model_and_no_routing():
    adapter, client = make_adapter()
    record = start_run(adapter)
    assert "model" not in _prompts(client)[0]
    assert "routing" not in record
    assert "routing" not in adapter.build_receipt(record, outcome="blocked")


def test_start_refuses_unowned_or_mismatched_injected_client():
    client = FakeClient()
    adapter = oc.OpenCodeAdapter(project_dir=Path.cwd(), version=oc.TESTED_VERSION, client=client)
    with pytest.raises(oc.OpenCodeAdapterError, match="server_not_configured"):
        start_run(adapter)
    adapter, client = make_adapter()
    adapter.client = FakeClient()
    with pytest.raises(oc.OpenCodeAdapterError, match="server_not_owned"):
        start_run(adapter)
    assert client.created_sessions == 0
    adapter, client = make_adapter()
    adapter.server.project_dir = Path.cwd().parent
    with pytest.raises(oc.OpenCodeAdapterError, match="server_not_owned"):
        start_run(adapter)
    assert client.created_sessions == 0
    adapter, client = make_adapter()
    adapter.executable = "different-opencode"
    with pytest.raises(oc.OpenCodeAdapterError, match="unsupported_version"):
        start_run(adapter)
    assert client.created_sessions == 0


def test_start_refuses_a_native_session_in_another_directory():
    adapter, client = make_adapter()
    client.session_response = {"id": SESSION, "directory": str(Path.cwd().parent)}
    with pytest.raises(oc.OpenCodeAdapterError, match="invalid_native_session"):
        start_run(adapter)
    assert not adapter._runs


def test_start_refuses_a_role_missing_from_the_project_configuration():
    adapter, client = make_adapter()
    client.agent_names = [oc.ROLE_IMPLEMENTER]
    with pytest.raises(oc.OpenCodeAdapterError, match="agent_not_configured"):
        start_run(adapter, role=oc.ROLE_REVIEWER)
    assert client.created_sessions == 0


def test_observe_normalizes_completed_busy_aborted_and_failed_states():
    adapter, client = make_adapter()
    start_run(adapter)
    client.messages = completed_message()
    assert adapter.observe("run-1")["state"] == "completed"
    assert adapter.observe("run-1")["tool_calls"][0]["tool"] == "write"

    client.status = {SESSION: {"type": "busy"}}
    assert adapter.observe("run-1")["state"] == "running"

    client.messages = aborted_message()
    assert adapter.observe("run-1")["state"] == "aborted"

    client.messages = [{"info": {"role": "assistant", "sessionID": SESSION,
                                 "error": {"name": "ProviderError"}}, "parts": []}]
    assert adapter.observe("run-1")["state"] == "failed"


def test_completion_requires_latest_final_stop_on_owned_session():
    adapter, client = make_adapter()
    start_run(adapter)
    client.messages = completed_message() + [{"info": {"role": "assistant", "sessionID": SESSION}, "parts": []}]
    assert adapter.observe("run-1")["state"] != "completed"
    client.messages = completed_message() + [{"info": {"role": "user", "sessionID": SESSION}, "parts": []}]
    assert adapter.observe("run-1")["state"] != "completed"
    client.messages = completed_message()
    client.messages[0]["info"]["finish"] = "tool-calls"
    assert adapter.observe("run-1")["state"] != "completed"
    client.messages[0]["info"].update(finish="stop", sessionID=CHILD)
    assert adapter.observe("run-1")["state"] != "completed"
    client.messages[0]["info"].update(sessionID=SESSION, time={"completed": False})
    assert adapter.observe("run-1")["state"] != "completed"


def test_status_error_invalidates_previous_completion():
    adapter, client = make_adapter()
    start_run(adapter)
    client.messages = completed_message()
    assert adapter.observe("run-1")["state"] == "completed"
    receipt = adapter.build_receipt("run-1", outcome="completed", observed={"state": "completed"})
    client.error_paths.add("/session/status")
    with pytest.raises(oc.OpenCodeAdapterError, match="server_http_error"):
        adapter.observe("run-1")
    with pytest.raises(oc.OpenCodeAdapterError, match="unverified_completion"):
        adapter.submit_result(receipt)


def test_observe_raises_on_unreadable_native_messages_instead_of_inventing_completion():
    adapter, client = make_adapter()
    start_run(adapter)
    client.error_paths = {f"/session/{SESSION}/message?limit=200"}
    with pytest.raises(oc.OpenCodeAdapterError, match="server_http_error"):
        adapter.observe("run-1")


def test_observe_maps_a_deleted_session_to_missing_and_recover_holds():
    adapter, client = make_adapter()
    start_run(adapter)
    client.missing_paths = {f"/session/{SESSION}/message?limit=200"}
    observation = adapter.observe("run-1")
    assert observation["state"] == "missing"
    assert observation["terminal"] is True
    recovered = adapter.recover("run-1")
    assert recovered["recovered"] is False
    assert recovered["supported"] is False
    assert recovered["reason"] == "native_session_missing"
    assert recovered["automatic_replay"] is False
    # A missing run can never back a completed claim.
    receipt = adapter.build_receipt("run-1", outcome="completed")
    with pytest.raises(oc.OpenCodeAdapterError, match="unverified_completion"):
        adapter.submit_result(receipt)


def test_observe_right_after_start_is_running_until_the_grace_period_ends():
    now = [1000.0]
    adapter, client = make_adapter(clock=lambda: now[0])
    start_run(adapter)
    client.messages = []
    assert adapter.observe("run-1")["state"] == "running"
    client.messages = [{"info": {"role": "user", "sessionID": SESSION}, "parts": []}]
    assert adapter.observe("run-1")["state"] == "running"
    now[0] += oc._START_GRACE_SECONDS + 1
    assert adapter.observe("run-1")["state"] == "interrupted"
    # An assistant message without completion is interrupted even inside the grace period.
    now[0] = 1000.0
    client.messages = interrupted_message()
    assert adapter.observe("run-1")["state"] == "interrupted"


def test_observe_maps_a_404_on_the_status_read_to_missing():
    adapter, client = make_adapter()
    start_run(adapter)
    client.missing_paths = {"/session/status"}
    observation = adapter.observe("run-1")
    assert observation["state"] == "missing"
    assert observation["terminal"] is True
    receipt = adapter.build_receipt("run-1", outcome="completed")
    with pytest.raises(oc.OpenCodeAdapterError, match="unverified_completion"):
        adapter.submit_result(receipt)


def test_observe_status_read_non_404_error_still_raises():
    adapter, client = make_adapter()
    start_run(adapter)
    client.error_paths = {"/session/status"}
    with pytest.raises(oc.OpenCodeAdapterError, match="server_http_error"):
        adapter.observe("run-1")


def test_submit_result_rejects_a_summary_changed_after_the_digest():
    adapter, client = make_adapter()
    start_run(adapter)
    client.messages = completed_message()
    adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="completed", summary="did the task")
    assert adapter.submit_result(receipt)["accepted"] is True
    with pytest.raises(oc.OpenCodeAdapterError, match="receipt_digest_mismatch"):
        adapter.submit_result({**receipt, "summary": "something else"})


def test_cancel_of_an_interrupted_run_is_not_reported_as_cancelled():
    adapter, client = make_adapter()
    start_run(adapter)
    client.messages = interrupted_message()
    result = adapter.cancel("run-1")
    assert result["state"] == "interrupted"
    assert result["cancelled"] is False
    assert result["already_terminal"] is False


def test_cancel_reports_the_native_result_and_missing_session():
    adapter, client = make_adapter()
    start_run(adapter)
    client.messages = aborted_message()
    result = adapter.cancel("run-1")
    assert result["accepted"] is True
    assert result["cancelled"] is True
    assert result["state"] == "aborted"
    assert result["automatic_replay"] is False

    client.error_paths = {f"/session/{SESSION}/abort"}
    with pytest.raises(oc.OpenCodeAdapterError, match="server_http_error"):
        adapter.cancel("run-1")


def test_cancel_of_an_already_completed_run_is_not_reported_as_cancelled():
    adapter, client = make_adapter()
    start_run(adapter)
    client.messages = completed_message()
    result = adapter.cancel("run-1")
    assert result["accepted"] is True
    assert result["state"] == "completed"
    assert result["cancelled"] is False
    assert result["already_terminal"] is True


def test_recover_reports_completed_interrupted_and_missing_without_replay():
    adapter, client = make_adapter()
    start_run(adapter)
    client.messages = completed_message()
    assert adapter.recover("run-1")["recovered"] is True

    client.messages = interrupted_message()
    interrupted = adapter.recover("run-1")
    assert interrupted["recovered"] is False
    assert interrupted["reason"] == "session_persisted_without_terminal_evidence"
    assert interrupted["automatic_replay"] is False

    client.error_paths = {f"/session/{SESSION}/message?limit=200"}
    with pytest.raises(oc.OpenCodeAdapterError, match="server_http_error"):
        adapter.recover("run-1")


def test_receipt_is_a_bound_launcher_observation_not_trusted_completion():
    adapter, client = make_adapter()
    start_run(adapter)
    client.messages = completed_message()
    adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="completed", summary="done")
    assert receipt["launcher_observed"] is True
    assert receipt["authenticated"] is False
    assert receipt["controller_validation_required"] is True
    submitted = adapter.submit_result(receipt)
    assert submitted["accepted"] is True
    assert submitted["trusted"] is False
    assert submitted["claim"] is True


def test_receipt_binding_and_observation_mismatches_are_refused():
    adapter, client = make_adapter()
    start_run(adapter)
    client.messages = completed_message()
    adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="completed")

    forged = dict(receipt, session_id="ses_foreign999")
    with pytest.raises(oc.OpenCodeAdapterError, match="receipt_binding_mismatch"):
        adapter.submit_result(forged)

    changed = dict(receipt, feature_id="feature-b")
    with pytest.raises(oc.OpenCodeAdapterError, match="receipt_binding_mismatch"):
        adapter.submit_result(changed)

    claimed_auth = dict(receipt, authenticated=True)
    with pytest.raises(oc.OpenCodeAdapterError, match="unsupported_authentication_claim"):
        adapter.submit_result(claimed_auth)

    tampered = dict(receipt, summary="a different claim")
    with pytest.raises(oc.OpenCodeAdapterError, match="receipt_digest_mismatch"):
        adapter.submit_result(tampered)


def test_receipt_tool_calls_and_child_sessions_must_match_the_observation():
    adapter, client = make_adapter()
    start_run(adapter)
    client.messages = completed_message()
    adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="completed")
    for key, value in (("tool_calls", []), ("child_sessions", [{"child_session_id": "ses_x"}])):
        forged = dict(receipt, **{key: value})
        forged["receipt_sha256"] = oc._sha256({k: v for k, v in forged.items() if k != "receipt_sha256"})
        with pytest.raises(oc.OpenCodeAdapterError, match="receipt_observation_mismatch"):
            adapter.submit_result(forged)


def test_completion_cannot_be_claimed_from_an_interrupted_run():
    adapter, client = make_adapter()
    start_run(adapter)
    client.messages = interrupted_message()
    adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="completed")
    with pytest.raises(oc.OpenCodeAdapterError, match="unverified_completion"):
        adapter.submit_result(receipt)


def test_completed_receipt_requires_a_launcher_observation():
    adapter, _ = make_adapter()
    start_run(adapter)
    receipt = adapter.build_receipt("run-1", outcome="completed", observed={"state": "completed"})
    with pytest.raises(oc.OpenCodeAdapterError, match="unverified_completion"):
        adapter.submit_result(receipt)


def test_reviewer_receipts_are_refused_even_when_native_run_completed():
    adapter, client = make_adapter()
    start_run(adapter, role=oc.ROLE_REVIEWER)
    client.messages = completed_message()
    adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="completed", summary="APPROVED")
    with pytest.raises(oc.OpenCodeAdapterError, match="unsupported_reviewer_provenance"):
        adapter.submit_result(receipt)
    with pytest.raises(oc.OpenCodeAdapterError, match="unsupported_reviewer_provenance"):
        adapter.submit_review_receipt(receipt)


def test_self_review_and_same_session_are_refused():
    with pytest.raises(oc.OpenCodeAdapterError, match="self_review_rejected"):
        oc.assert_distinct_reviewer(author_id="Implementer", reviewer_id="implementer")
    with pytest.raises(oc.OpenCodeAdapterError, match="self_review_rejected"):
        oc.assert_distinct_reviewer(author_id="a", reviewer_id="b",
                                    author_session_id=SESSION, reviewer_session_id=SESSION)
    oc.assert_distinct_reviewer(author_id="a", reviewer_id="b",
                                author_session_id=SESSION, reviewer_session_id=CHILD)


def test_bind_head_sets_the_launcher_observed_revision(tmp_path):
    adapter, client = make_adapter()
    record = adapter.start(
        {"feature_id": "feature-a", "milestone_id": "M1"},
        oc.ROLE_IMPLEMENTER,
        "Do the bounded task and stop.",
        {"run_id": "run-1", "lease_id": "lease-1"},
    )
    assert record["head_sha"] is None
    client.messages = completed_message()
    adapter.observe("run-1")
    adapter.bind_head("run-1", "c" * 40)
    receipt = adapter.build_receipt("run-1", outcome="completed")
    assert receipt["head_sha"] == "c" * 40
    with pytest.raises(oc.OpenCodeAdapterError, match="invalid_head_sha"):
        adapter.bind_head("run-1", "short")


def test_opencode_cli_writes_role_configuration(tmp_path, capsys):
    assert oc.opencode_cli_main(["config", "--project", str(tmp_path), "--write"]) == 0
    assert (tmp_path / "opencode.json").is_file()
    assert json.loads(capsys.readouterr().out)["ok"] is True
    assert oc.opencode_cli_main(["config", "--project", str(tmp_path), "--write"]) == 2


def test_completed_worker_receipt_requests_controller_verification(tmp_path):
    controller = Controller(tmp_path / "controller.db", root=tmp_path)
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    controller.create_feature(
        "feature-a", repository="example/repo", worktree_path=str(worktree),
        branch="main", base_sha="a" * 40, idempotency_key="create",
    )
    contract = {
        "id": "feature-a", "version": 1, "schema_version": 2, "invariants": [{"id": "INV-1", "statement": "fixture invariant", "verification": "test", "milestone_ids": ["M1"], "case_ids": ["c1"]}], "contract_sha256": "b" * 64,
        "coverage": [{"requirement_id": "R1", "case_ids": ["c1", "c1;fails"], "layer": "unit"}],
        "requirements": [{"id": "R1", "description": "Bounded task", "assurance": [{"kind": "scenario", "reference": "c1"}]}],
        "milestones": [{
            "id": "M1", "depends_on": [], "requirements": ["R1"], "case_ids": ["c1", "c1;fails"], "failure_case_ids": ["c1;fails"],
            "surfaces": ["controller"], "risk": "high",
            "architecture": "controller-sqlite", "visible_behavior": False,
        }],
    }
    controller.approve_contract("feature-a", contract=contract, expected_revision=1,
                                approver="planner", idempotency_key="approve")
    leased = controller.acquire_lease(
        "feature-a", "M1", worker_id=oc.ROLE_IMPLEMENTER, run_id="run-1",
        expected_revision=2, idempotency_key="lease",
    )

    adapter, client = make_adapter()
    start_run(adapter, run_id="run-1", lease_id=leased["lease"]["lease_id"])
    client.messages = completed_message()
    adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="completed", summary="Implemented M1")
    result = adapter.submit_worker_receipt(
        controller, receipt, expected_revision=leased["state"]["revision"],
        idempotency_key="verify",
    )
    state = controller.get_feature("feature-a")
    assert state["milestones"]["M1"]["state"] == "VERIFYING"
    assert result["worker_claim_trusted"] is False
    assert result["controller_state"]["head_sha"] == "a" * 40
    assert controller.list_events("feature-a")[-1]["details"]["worker_claim_trusted"] is False


def test_worker_receipt_refuses_an_incomplete_run(tmp_path):
    controller = Controller(tmp_path / "controller.db", root=tmp_path)
    adapter, client = make_adapter()
    start_run(adapter)
    client.messages = interrupted_message()
    adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="blocked")
    with pytest.raises(oc.OpenCodeAdapterError, match="incomplete_run"):
        adapter.submit_worker_receipt(
            controller, receipt, expected_revision=1, idempotency_key="verify",
        )


def test_stale_controller_revision_is_not_hidden_by_the_adapter(tmp_path):
    controller = Controller(tmp_path / "controller.db", root=tmp_path)
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    controller.create_feature(
        "feature-a", repository="example/repo", worktree_path=str(worktree),
        branch="main", base_sha="a" * 40, idempotency_key="create",
    )
    adapter, client = make_adapter()
    start_run(adapter)
    client.messages = completed_message()
    adapter.observe("run-1")
    receipt = adapter.build_receipt("run-1", outcome="completed")
    with pytest.raises(ControllerError, match="stale_revision"):
        adapter.submit_worker_receipt(
            controller, receipt, expected_revision=99, idempotency_key="verify",
        )


def test_run_event_normalization_accepts_only_consistent_native_events():
    rows = [
        {"type": "tool_use", "sessionID": "parent", "part": {
            "tool": "task",
            "state": {"status": "completed", "metadata": {
                "parentSessionId": "parent", "sessionId": "child",
            }},
        }},
    ]
    encoded = "\n".join(json.dumps(row) for row in rows)
    result = oc.normalize_run_events(encoded, expected_session_id="parent")
    assert result["ok"] is True
    assert result["child_sessions"] == [{"parent_session_id": "parent", "child_session_id": "child"}]

    assert oc.normalize_run_events(encoded + "\nnot json")["ok"] is False
    assert oc.normalize_run_events(encoded, expected_session_id="other")["ok"] is False
    missing_type = json.dumps({"sessionID": "parent"})
    assert oc.normalize_run_events(missing_type)["ok"] is False
    error = oc.normalize_run_events(json.dumps({"type": "error", "sessionID": "parent"}), expected_session_id="parent")
    assert error["failed"] is True and error["ok"] is False
