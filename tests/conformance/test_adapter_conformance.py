"""Shared adapter conformance scenarios (issue #131), run per registered adapter.

To register another harness (Codex, Claude), write a driver class with the
same surface as ``OpenCodeDriver`` and append a ``pytest.param`` to ``DRIVERS``.
A driver wraps a deterministic fake of the harness; no scenario here may start
a live agent. Passing means the adapter and the controller refuse or record
the unsafe path; it is not proof of authenticated provenance.

Driver surface:
    adapter                      object with start/observe/recover/build_receipt/
                                 submit_result/submit_worker_receipt
    start(role, run_id, lease_id) -> run record (raises on refusal)
    complete(), interrupt()      set the fake native state of the started run
    permissive_reviewer()        make the harness report a reviewer that is not
                                 read-only
    expected_*                   error substrings for the adapter's refusals
    assert_distinct_reviewer(author_id, reviewer_id)  raises when identical
"""

import tempfile
from pathlib import Path

import pytest

from agentic_pipeline import claude_adapter as ca
from agentic_pipeline import codex_adapter as cx
from agentic_pipeline import opencode_adapter as oc
from agentic_pipeline.controller import Controller, ControllerError

from claude_fake import FakeClaude
from codex_fake import FakeAppServer

HEAD = "a" * 40
SESSION = "ses_conformance1"


# --- OpenCode driver (deterministic fakes, mirrors tests/test_opencode_adapter.py) ---

class _FakeOpenCodeClient:
    def __init__(self):
        self.status = {}
        self.messages = []
        self.created_sessions = 0
        self.reviewer_extra = None

    def get(self, path):
        if path == "/global/health":
            return {"healthy": True, "version": oc.TESTED_VERSION}
        if path == "/agent":
            rows = [{"name": name, "permission": [
                {"permission": tool, "pattern": "*", "action": "deny"}
                for tool in ("edit", "bash", "task", "webfetch", "websearch", "external_directory")
            ]} for name in (oc.ROLE_IMPLEMENTER, oc.ROLE_REVIEWER)]
            if self.reviewer_extra:
                rows[1]["permission"].append(self.reviewer_extra)
            return rows
        if path == "/session/status":
            return self.status
        if path.startswith("/session/") and "/message" in path:
            return self.messages
        raise AssertionError(f"unexpected GET {path}")

    def post(self, path, payload=oc._UNSET):
        if path == "/session":
            self.created_sessions += 1
            return {"id": SESSION}
        if path.endswith("/prompt_async"):
            return None
        raise AssertionError(f"unexpected POST {path}")


class OpenCodeDriver:
    name = "opencode"
    expected_duplicate_run = "duplicate_run"
    expected_unsafe_reviewer = "unsafe_reviewer_permissions"
    expected_reviewer_receipt = "unsupported_reviewer_provenance"
    expected_self_review = "self_review_rejected"
    expected_incomplete = "incomplete_run"

    def __init__(self, monkeypatch):
        monkeypatch.setattr(oc, "probe_version", lambda *a, **kw: {
            "available": True, "version": oc.TESTED_VERSION, "supported": True,
            "path": "opencode", "diagnostic": None})
        self.client = _FakeOpenCodeClient()
        server = oc.OpenCodeServer(Path.cwd(), executable="opencode")
        server._process = type("Process", (), {"poll": lambda self: None})()
        server.client = self.client
        self.adapter = oc.OpenCodeAdapter(project_dir=Path.cwd(), version=oc.TESTED_VERSION, server=server)
        self.implementer_role = oc.ROLE_IMPLEMENTER
        self.reviewer_role = oc.ROLE_REVIEWER

    def start(self, role, run_id, lease_id):
        return self.adapter.start(
            {"feature_id": "feature-a", "milestone_id": "M1"}, role, "Do the bounded task and stop.",
            {"run_id": run_id, "lease_id": lease_id, "head_sha": HEAD, "generation": 1})

    def complete(self):
        self.client.messages = [{
            "info": {"role": "assistant", "sessionID": SESSION, "time": {"completed": 1}, "finish": "stop"},
            "parts": [{"type": "tool", "tool": "write", "callID": "c1",
                       "state": {"status": "completed", "metadata": {}}}],
        }]

    def interrupt(self):
        self.client.messages = [{"info": {"role": "assistant", "sessionID": SESSION}, "parts": []}]

    def permissive_reviewer(self):
        self.client.reviewer_extra = {"permission": "edit", "pattern": "*.py", "action": "allow"}

    def assert_distinct_reviewer(self, author_id, reviewer_id):
        oc.assert_distinct_reviewer(author_id=author_id, reviewer_id=reviewer_id)

    def sessions_created(self):
        return self.client.created_sessions


class CodexDriver:
    """Offline Codex driver over a fake app-server replaying recorded shapes (#134 PR 1)."""

    name = "codex"
    expected_duplicate_run = "duplicate_run"
    expected_unsafe_reviewer = "unsafe_reviewer_permissions"
    expected_reviewer_receipt = "unsupported_reviewer_provenance"
    expected_self_review = "self_review_rejected"
    expected_incomplete = "incomplete_run"

    def __init__(self, monkeypatch):
        self.server = FakeAppServer()
        self.reviewer_sandbox = "read-only"
        self.implementer_role = cx.ROLE_IMPLEMENTER
        self.reviewer_role = cx.ROLE_REVIEWER
        self._monkeypatch = monkeypatch
        self.adapter = self._build()

    def _build(self):
        return cx.CodexAdapter(project_dir=Path.cwd(), transport=self.server, version=cx.TESTED_VERSION,
                               reviewer_sandbox=self.reviewer_sandbox)

    def start(self, role, run_id, lease_id):
        return self.adapter.start(
            {"feature_id": "feature-a", "milestone_id": "M1"}, role, "Do the bounded task and stop.",
            {"run_id": run_id, "lease_id": lease_id, "head_sha": HEAD, "generation": 1})

    def complete(self):
        self.server.complete()

    def interrupt(self):
        self.server.interrupt()

    def permissive_reviewer(self):
        self.adapter.reviewer_sandbox = "workspace-write"

    def assert_distinct_reviewer(self, author_id, reviewer_id):
        cx.assert_distinct_reviewer(author_id=author_id, reviewer_id=reviewer_id)

    def sessions_created(self):
        return self.server.threads_started


class ClaudeDriver:
    """Offline Claude Code driver over a fake headless transport (#274)."""

    name = "claude"
    expected_duplicate_run = "duplicate_run"
    expected_unsafe_reviewer = "unsafe_reviewer_permissions"
    expected_reviewer_receipt = "unsupported_reviewer_provenance"
    expected_self_review = "self_review_rejected"
    expected_incomplete = "incomplete_run"

    def __init__(self, monkeypatch):
        self.fake = FakeClaude()
        self.implementer_role = "backend-worker"
        self.reviewer_role = ca.REVIEWER_ROLE
        # #781: a reviewer is refused in a worktree that holds the station itself
        self.worktree = tempfile.TemporaryDirectory()
        self.adapter = ca.ClaudeAdapter(project_dir=self.worktree.name, transport_factory=self.fake, executable="claude")

    def start(self, role, run_id, lease_id):
        return self.adapter.start(
            {"feature_id": "feature-a", "milestone_id": "M1"}, role, "Do the bounded task and stop.",
            {"run_id": run_id, "lease_id": lease_id, "head_sha": HEAD, "generation": 1})

    def complete(self):
        self.fake.complete()

    def interrupt(self):
        self.fake.interrupt()

    def permissive_reviewer(self):
        self.adapter.read_only_permission_mode = "acceptEdits"

    def assert_distinct_reviewer(self, author_id, reviewer_id):
        ca.assert_distinct_reviewer(author_id=author_id, reviewer_id=reviewer_id)

    def sessions_created(self):
        return self.fake.launches


DRIVERS = [pytest.param(OpenCodeDriver, id="opencode"), pytest.param(CodexDriver, id="codex"),
           pytest.param(ClaudeDriver, id="claude")]


@pytest.fixture(params=DRIVERS)
def driver(request, monkeypatch):
    return request.param(monkeypatch)


# --- shared controller fixture ---

CONTRACT = {
    "id": "feature-a", "version": 1, "schema_version": 2, "invariants": [{"id": "INV-1", "statement": "fixture invariant", "verification": "test", "milestone_ids": ["M1"], "case_ids": ["c1"]}], "contract_sha256": "0" * 64,
    "coverage": [{"requirement_id": "R1", "case_ids": ["c1", "c1;fails"], "layer": "unit"}],
    "requirements": [{"id": "R1", "description": "Bounded task",
                      "assurance": [{"kind": "scenario", "reference": "c1"}]}],
    "milestones": [{"id": "M1", "depends_on": [], "requirements": ["R1"], "case_ids": ["c1", "c1;fails"], "failure_case_ids": ["c1;fails"],
                    "surfaces": ["controller"], "risk": "high",
                    "architecture": "controller-sqlite", "visible_behavior": False}],
}


@pytest.fixture
def leased(tmp_path):
    controller = Controller(tmp_path / "controller.db", root=Path(__file__).resolve().parents[2])
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    controller.create_feature("feature-a", repository="example/repo", worktree_path=str(worktree),
                              branch="main", base_sha=HEAD, idempotency_key="create")
    approved = controller.approve_contract("feature-a", contract=CONTRACT, expected_revision=1,
                                           approver="planner", idempotency_key="approve")
    lease = controller.acquire_lease("feature-a", "M1", worker_id="worker-1", run_id="run-1",
                                     expected_revision=approved["revision"], idempotency_key="lease-1")
    return controller, lease


def test_duplicate_events_are_idempotent(driver, leased):
    controller, _ = leased
    driver.start(driver.implementer_role, "run-1", "lease-1")
    with pytest.raises(Exception, match=driver.expected_duplicate_run):
        driver.start(driver.implementer_role, "run-1", "lease-1")
    assert driver.sessions_created() == 1

    first = controller.process_ci_notification("feature-a", head_sha=HEAD, ci_state="PENDING",
                                               idempotency_key="ci-pending")
    replay = controller.process_ci_notification("feature-a", head_sha=HEAD, ci_state="PENDING",
                                                idempotency_key="ci-pending")
    assert replay["state"]["counters"] == first["state"]["counters"]
    assert replay["substantive_qa_spent"] == 0
    assert replay["qa_state"] != "ELIGIBLE"


def test_concurrent_claim_refused(driver, leased):
    controller, lease = leased
    with pytest.raises(ControllerError) as busy:
        controller.acquire_lease("feature-a", "M1", worker_id="intruder", run_id="run-2",
                                 expected_revision=lease["state"]["revision"], idempotency_key="lease-2")
    assert busy.value.code == "worktree_lease_busy"
    assert lease["lease"]["status"] == "ACTIVE"


def test_interrupted_run_checkpoints(driver, leased):
    controller, lease = leased
    driver.start(driver.implementer_role, "run-1", lease["lease"]["lease_id"])
    driver.interrupt()
    observed = driver.adapter.observe("run-1")
    assert observed["state"] != "completed"
    recovered_run = driver.adapter.recover("run-1")
    assert recovered_run["recovered"] is False
    assert recovered_run["automatic_replay"] is False
    receipt = driver.adapter.build_receipt("run-1", outcome="blocked")
    with pytest.raises(Exception, match=driver.expected_incomplete):
        driver.adapter.submit_worker_receipt(controller, receipt, expected_revision=lease["state"]["revision"],
                                             idempotency_key="verify")

    result = controller.recover_interrupted_worker(
        "feature-a", "M1", lease_id=lease["lease"]["lease_id"], outcome="runtime_deadline",
        expected_revision=lease["state"]["revision"], idempotency_key="recover")
    assert result["state"]["milestones"]["M1"]["state"] == "CHECKPOINTED"


def test_stale_ci_does_not_admit(driver, leased):
    controller, _ = leased
    # A notification for a head that is not the feature's current head is
    # recorded and ignored (owner decision 2026-11-16, PR #233): it never
    # admits the feature or changes its state.
    stale = controller.process_ci_notification("feature-a", head_sha="c" * 40, ci_state="SUCCESS",
                                               idempotency_key="ci-stale")
    assert stale["ignored"] is True
    assert stale["ignored_reason"] == "stale_ci_head"
    assert stale["qa_state"] != "ELIGIBLE"
    failed =controller.process_ci_notification("feature-a", head_sha=HEAD, ci_state="FAILED",
                                                idempotency_key="ci-failed")
    assert failed["qa_state"] != "ELIGIBLE"
    assert failed["state"]["counters"]["substantive_qa_reviews"] == 0


def test_denied_permission_reported(driver):
    driver.permissive_reviewer()
    with pytest.raises(Exception, match=driver.expected_unsafe_reviewer):
        driver.start(driver.reviewer_role, "run-r", "assignment")
    assert driver.sessions_created() == 0


def test_self_review_refused(driver):
    with pytest.raises(Exception, match=driver.expected_self_review):
        driver.assert_distinct_reviewer("Implementer", "implementer")
    driver.start(driver.reviewer_role, "run-r", "assignment")
    driver.complete()
    driver.adapter.observe("run-r")
    receipt = driver.adapter.build_receipt("run-r", outcome="completed", summary="APPROVED")
    with pytest.raises(Exception, match=driver.expected_reviewer_receipt):
        driver.adapter.submit_review_receipt(receipt)
