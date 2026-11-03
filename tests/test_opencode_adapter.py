import json
from pathlib import Path

import pytest

from hermes_pipeline import opencode_adapter as oc
from hermes_pipeline.controller import Controller, ControllerError


SESSION = "ses_testabc123"
CHILD = "ses_childabc123"


class FakeClient:
    def __init__(self):
        self.calls = []
        self.agent_names = [oc.ROLE_IMPLEMENTER, oc.ROLE_REVIEWER]
        self.status = {}
        self.messages = []
        self.abort_result = True
        self.error_paths = set()
        self.created_sessions = 0
        self.session_response = {"id": SESSION}

    def get(self, path):
        self.calls.append(("GET", path, None))
        if path in self.error_paths:
            raise oc.OpenCodeAdapterError("server_http_error", "failed", category="INFRA_WAIT")
        if path == "/agent":
            return [{"name": name} for name in self.agent_names]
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
        "info": {"role": "assistant", "sessionID": SESSION, "time": {"completed": 1}},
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


def make_adapter(version=oc.TESTED_VERSION):
    client = FakeClient()
    return oc.OpenCodeAdapter(project_dir=Path.cwd(), version=version, client=client), client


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
    verified = adapter.capabilities(verified=["start", "cancel"])
    assert verified["verified"] == ["cancel", "start"]


def test_unsupported_version_fails_closed_before_creating_a_session():
    adapter, client = make_adapter(version="1.19.0")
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
    client = FakeClient()
    adapter = oc.OpenCodeAdapter(project_dir=Path.cwd(), version=oc.TESTED_VERSION,
                                 client=client, model="opencode/big-pickle")
    start_run(adapter)
    prompt = [call for call in client.calls if call[1].endswith("/prompt_async")][0][2]
    assert prompt["model"] == {"providerID": "opencode", "modelID": "big-pickle"}

    invalid = oc.OpenCodeAdapter(project_dir=Path.cwd(), version=oc.TESTED_VERSION,
                                 client=FakeClient(), model="not-a-model")
    with pytest.raises(oc.OpenCodeAdapterError, match="invalid_model"):
        start_run(invalid)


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


def test_observe_reports_missing_session_instead_of_inventing_completion():
    adapter, client = make_adapter()
    start_run(adapter)
    client.error_paths = {f"/session/{SESSION}/message?limit=200"}
    observation = adapter.observe("run-1")
    assert observation["state"] == "missing"
    assert observation["terminal"] is True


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
    missing = adapter.cancel("run-1")
    assert missing["requested"] is False
    assert missing["state"] == "missing"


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
    assert adapter.recover("run-1")["supported"] is False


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
        "id": "feature-a", "version": 1, "contract_sha256": "b" * 64,
        "coverage": [{"requirement_id": "R1", "case_ids": ["c1"], "layer": "unit"}],
        "requirements": [{"id": "R1", "description": "Bounded task", "assurance": [{"kind": "scenario", "reference": "c1"}]}],
        "milestones": [{
            "id": "M1", "depends_on": [], "requirements": ["R1"], "case_ids": ["c1"],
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
