"""Codex harness adapter over the ``codex app-server`` JSONL protocol (issue #134).

The adapter implements the same portable contract as ``opencode_adapter``: roles,
launcher-observed runs, fail-closed observation and receipts that are claims for
the controller to validate, never authenticated proof.

Protocol facts used here are only those recorded by ``scripts/probe_codex_app_server.py``
and ``docs/portable-harness-delegation.md`` (``codex-cli 0.166.0-alpha.5.1``):
``initialize`` / ``initialized``, ``thread/start`` (``cwd``, ``approvalPolicy``,
``sandbox``, ``ephemeral``, ``developerInstructions``) -> ``result.thread.id``,
``turn/start`` (``threadId``, ``approvalPolicy``, ``sandboxPolicy``, ``input``) ->
``result.turn.id``, the ``turn/completed`` notification, ``thread/turns/list``
(``data[].status`` / ``data[].items``, ``nextCursor``) and ``turn/interrupt``.
Anything else (turn failure statuses, an in-progress status string, the
``turn/interrupt`` parameter names, the ``workspaceWrite`` policy fields) was not
recorded; the adapter treats it as unverified and fails closed to ``unknown``.

Nothing here has run against a live provider. Every capability is reported as
unverified until ``scripts/probe_codex_adapter_live.py`` is run by the owner.
The transport is injectable so tests replay recorded message shapes.
"""
from __future__ import annotations

import hashlib
import json
import queue
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

from .model_routing import RoutingCeilingReached, RoutingError

TESTED_VERSION = "0.166.0-alpha.5.1"
SUPPORTED_VERSIONS = frozenset({TESTED_VERSION})

ROLE_IMPLEMENTER = "apipe-implementer"
ROLE_REVIEWER = "apipe-reviewer"
ROLES = (ROLE_IMPLEMENTER, ROLE_REVIEWER)

# Per-role native settings. "read-only" and the {"type": "readOnly"} policy are
# the values observed by the probe; the workspace-write spellings are the ones
# named in the delegation findings and remain unverified for production use.
ROLE_DEFINITIONS: dict[str, dict[str, Any]] = {
    ROLE_IMPLEMENTER: {
        "sandbox": "workspace-write",
        "sandbox_policy": {"type": "workspaceWrite"},
        "instructions": "agentic-pipeline implementer: work only inside the assigned worktree.",
    },
    ROLE_REVIEWER: {
        "sandbox": "read-only",
        "sandbox_policy": {"type": "readOnly"},
        "instructions": "agentic-pipeline reviewer: read-only inspection; make no edits.",
    },
}
APPROVAL_POLICY = "never"
_READ_ONLY_SANDBOXES = frozenset({"read-only"})

_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_THREAD_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")
_VERSION_RE = re.compile(r"codex-cli (\S+)")
_RECEIPT_OUTCOMES = frozenset({"completed", "failed", "cancelled", "interrupted", "blocked"})
_TERMINAL_STATES = frozenset({"completed", "missing"})
_START_GRACE_SECONDS = 5.0
_QUIET_ITEM_TYPES = frozenset({"agentMessage", "userMessage"})


class CodexAdapterError(RuntimeError):
    """A typed adapter refusal or native failure."""

    def __init__(self, code: str, diagnostic: str, *, category: str = "RUN_PROTOCOL_ERROR",
                 retryable: bool = False) -> None:
        self.code = code
        self.diagnostic = diagnostic
        self.category = category
        self.retryable = retryable
        super().__init__(f"{code}: {diagnostic}")

    def as_dict(self) -> dict[str, Any]:
        return {"code": self.code, "diagnostic": self.diagnostic,
                "category": self.category, "retryable": self.retryable}


def _sha256(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def parse_version(raw: str | None) -> str | None:
    """Extract the version from ``codex --version`` output (``codex-cli <version>``)."""
    if not isinstance(raw, str) or len(raw) > 100:
        return None
    match = _VERSION_RE.fullmatch(raw.strip())
    return match.group(1) if match else None


def version_supported(version: str | None) -> bool:
    return version in SUPPORTED_VERSIONS


def probe_version(executable: str | None = None, *, timeout: float = 15.0) -> dict[str, Any]:
    """Read ``codex --version``. This never starts a session."""
    path = executable or shutil.which("codex")
    if not path:
        return {"available": False, "path": None, "version": None, "supported": False,
                "diagnostic": "codex_not_found"}
    try:
        proc = subprocess.run([path, "--version"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        return {"available": False, "path": path, "version": None, "supported": False,
                "diagnostic": f"version_probe_failed:{type(exc).__name__}"}
    version = parse_version(proc.stdout)
    ok = proc.returncode == 0 and version is not None
    return {"available": ok, "path": path, "version": version, "supported": version_supported(version),
            "diagnostic": None if ok else "unexpected_version_output"}


def role_configuration(role: str) -> dict[str, Any]:
    """Return a defensive copy of one role's native settings."""
    if role not in ROLE_DEFINITIONS:
        raise CodexAdapterError("unsupported_role", f"role must be one of {sorted(ROLE_DEFINITIONS)}",
                                category="CONFIG_ERROR")
    return json.loads(json.dumps(ROLE_DEFINITIONS[role]))


class CodexTransport(Protocol):
    """Injectable app-server connection (one JSON object per line, no ``jsonrpc`` field)."""

    def request(self, method: str, params: Mapping[str, Any]) -> Any:
        """Send a request and return ``result``; raise ``CodexAdapterError`` on an error reply."""

    def notify(self, method: str, params: Mapping[str, Any]) -> None:
        """Send a notification (no id)."""

    def drain(self) -> list[dict[str, Any]]:
        """Return and clear server-initiated messages received so far."""

    def reject(self, request_id: Any, message: str) -> None:
        """Answer a server-initiated request with an error; never approve."""

    def alive(self) -> bool:
        """True while the owned app-server is usable."""

    def close(self) -> None:
        """Stop the owned app-server."""


class StdioTransport:
    """``codex app-server`` over stdio. There is no network listener to authenticate:
    the adapter owns the child process and its pipes, and passes no ``--listen`` option."""

    def __init__(self, project_dir: str | Path, *, executable: str | None = None,
                 request_timeout: float = 120.0) -> None:
        self.project_dir = Path(project_dir).resolve()
        self.executable = executable or shutil.which("codex")
        self.request_timeout = request_timeout
        self._process: subprocess.Popen[Any] | None = None
        self._lines: queue.Queue[Any] = queue.Queue()
        self._events: list[dict[str, Any]] = []
        self._next_id = 1

    def command(self) -> list[str]:
        if not self.executable:
            raise CodexAdapterError("codex_not_found", "codex executable is not on PATH", category="CONFIG_ERROR")
        return [self.executable, "app-server", "--enable", "multi_agent"]

    def start(self) -> "StdioTransport":
        if self._process is not None and self._process.poll() is None:
            return self
        if not self.project_dir.is_dir():
            raise CodexAdapterError("project_missing", f"project directory does not exist: {self.project_dir}",
                                    category="CONFIG_ERROR")
        argv = self.command()
        try:
            self._process = subprocess.Popen(
                argv, cwd=self.project_dir, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace", bufsize=1)
        except OSError as exc:
            raise CodexAdapterError("server_start_failed", f"could not start codex app-server: {type(exc).__name__}",
                                    category="INFRA_WAIT", retryable=True) from exc
        process = self._process

        def read_lines() -> None:
            assert process.stdout is not None
            for line in process.stdout:
                try:
                    self._lines.put(json.loads(line))
                except (ValueError, TypeError):
                    self._lines.put({"_malformed": True})
            self._lines.put(None)

        threading.Thread(target=read_lines, daemon=True).start()
        return self

    def alive(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def _write(self, payload: Mapping[str, Any]) -> None:
        if not self.alive():
            raise CodexAdapterError("server_unavailable", "codex app-server is not running",
                                    category="INFRA_WAIT", retryable=True)
        assert self._process is not None and self._process.stdin is not None
        try:
            self._process.stdin.write(json.dumps(payload) + "\n")
            self._process.stdin.flush()
        except OSError as exc:
            raise CodexAdapterError("server_unavailable", f"write failed: {type(exc).__name__}",
                                    category="INFRA_WAIT", retryable=True) from exc

    def request(self, method: str, params: Mapping[str, Any]) -> Any:
        request_id = self._next_id
        self._next_id += 1
        self._write({"method": method, "params": dict(params), "id": request_id})
        deadline = time.monotonic() + self.request_timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise CodexAdapterError("server_timeout", f"{method} timed out", category="INFRA_WAIT", retryable=True)
            try:
                message = self._lines.get(timeout=remaining)
            except queue.Empty:
                continue
            if message is None or not isinstance(message, dict) or message.get("_malformed"):
                raise CodexAdapterError("malformed_server_response", f"{method}: closed or malformed stream")
            if message.get("id") == request_id and "method" not in message:
                if "error" in message:
                    raise CodexAdapterError("native_error", f"{method} returned an error reply")
                return message.get("result")
            self._events.append(message)

    def notify(self, method: str, params: Mapping[str, Any]) -> None:
        self._write({"method": method, "params": dict(params)})

    def drain(self) -> list[dict[str, Any]]:
        while True:
            try:
                message = self._lines.get_nowait()
            except queue.Empty:
                break
            if isinstance(message, dict) and not message.get("_malformed"):
                self._events.append(message)
        events, self._events = self._events, []
        return events

    def reject(self, request_id: Any, message: str) -> None:
        self._write({"id": request_id, "error": {"code": -32000, "message": message}})

    def close(self) -> None:
        process, self._process = self._process, None
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


class CodexAdapter:
    """Role-scoped Codex app-server runs with launcher-observed receipts."""

    def __init__(self, *, project_dir: str | Path, transport: CodexTransport, version: str | None = None,
                 executable: str | None = None, reviewer_sandbox: str = "read-only",
                 clock: Callable[[], float] = time.monotonic, router: Any = None) -> None:
        self.router = router
        self.project_dir = Path(project_dir).resolve()
        self.transport = transport
        self.version = version
        self.executable = executable
        self.reviewer_sandbox = reviewer_sandbox
        self._clock = clock
        self._initialized = False
        self._runs: dict[str, dict[str, Any]] = {}
        self._observed: dict[str, dict[str, Any]] = {}

    # --- capabilities ---

    def capabilities(self, *, verified: Iterable[str] | None = None) -> dict[str, Any]:
        """Implemented operations versus verified ones. Nothing is verified offline."""
        if verified:
            raise CodexAdapterError("unverified_capability_claim",
                                    "capability verification requires a recorded live probe", category="CONFIG_ERROR")
        operations = {
            "capabilities": "implemented", "start": "implemented", "observe": "implemented",
            "cancel": "partial", "recover": "partial", "submit_result": "implemented",
            "submit_worker_receipt": "implemented", "submit_review_receipt": "unsupported",
        }
        return {
            "harness": "codex",
            "version": self.version,
            "tested_version": TESTED_VERSION,
            "supported_versions": sorted(SUPPORTED_VERSIONS),
            "version_supported": version_supported(self.version),
            "operations": operations,
            "verified": [],
            "unverified": sorted(name for name, status in operations.items() if status != "unsupported"),
            "unsupported": {
                "authenticated_reviewer_provenance": (
                    "Codex subagents inherit the parent sandbox and a local thread does not authenticate a "
                    "separate owner. Review receipts are refused; independent review fails closed."),
                "authenticated_ci": "Codex does not read required checks; CI evidence comes from the CI observer.",
                "automatic_crash_replay": "An interrupted thread can be read back; work is not replayed automatically.",
                "reviewer_permission_enforcement": (
                    "The reviewer sandbox is requested on thread/start; the response shape that would confirm it "
                    "was not recorded, so enforcement is unverified."),
            },
            "unverified_protocol": [
                "turn_failure_status", "in_progress_turn_status", "turn_interrupt_parameters",
                "workspace_write_policy_fields", "thread_not_found_error",
            ],
            "constraints": {
                "transport": "codex app-server over stdio; no network listener",
                "approvals": "server-initiated requests are rejected, never approved",
                "role_isolation": "sandbox request only; not an authenticated identity boundary",
                "trust_boundary": "receipts are launcher-observed claims for controller validation",
            },
        }

    # --- helpers ---

    def _require_supported_version(self) -> str:
        if self.version is None:
            probed = probe_version(self.executable)
            if not probed["available"]:
                raise CodexAdapterError("codex_unavailable", str(probed["diagnostic"]), category="CONFIG_ERROR")
            self.version = probed["version"]
        if not version_supported(self.version):
            raise CodexAdapterError(
                "unsupported_version",
                f"tested Codex version is {TESTED_VERSION}; observed {self.version or 'unknown'}",
                category="CONFIG_ERROR")
        assert self.version is not None
        return self.version

    def _require_transport(self) -> CodexTransport:
        if not self.transport.alive():
            raise CodexAdapterError("server_not_owned", "app-server is not running as an owned process",
                                    category="SECURITY_INCIDENT")
        if not self._initialized:
            self.transport.request("initialize", {
                "clientInfo": {"name": "apipe_adapter", "title": "agentic-pipeline adapter", "version": "0.1.0"},
                "capabilities": {"experimentalApi": True}})
            self.transport.notify("initialized", {})
            self._initialized = True
        return self.transport

    def _run(self, run: str | Mapping[str, Any]) -> dict[str, Any]:
        run_id = run.get("run_id") if isinstance(run, Mapping) else run
        if not isinstance(run_id, str) or run_id not in self._runs:
            raise CodexAdapterError("unknown_run", "run was not started by this adapter instance")
        return self._runs[run_id]

    def _pump(self) -> None:
        """Route server messages to runs; reject every server-initiated request."""
        for message in self.transport.drain():
            method, params = message.get("method"), message.get("params")
            if not isinstance(method, str) or not isinstance(params, dict):
                continue
            thread_id = params.get("threadId")
            record = next((r for r in self._runs.values() if r["session_id"] == thread_id), None)
            if "id" in message:
                self.transport.reject(message["id"], "adapter does not authorize actions")
                if record is not None:
                    record["denied_requests"].append({"method": method})
                continue
            if record is None:
                continue
            if method == "turn/completed":
                turn = params.get("turn")
                if isinstance(turn, dict) and turn.get("id") == record["turn_id"]:
                    record["turn_status"] = turn.get("status")
            elif method == "item/completed":
                item = params.get("item")
                if (isinstance(item, dict) and item.get("type") == "subAgentActivity"
                        and isinstance(item.get("agentThreadId"), str)):
                    record["children"].append({
                        "parent_session_id": thread_id, "child_session_id": item["agentThreadId"],
                        "status": item.get("kind")})

    # --- operations ---

    def start(self, task: Mapping[str, Any], role: str, context: str, ownership: Mapping[str, Any]) -> dict[str, Any]:
        """Request a bounded native run and return launcher-observed identity."""
        version = self._require_supported_version()
        if role not in ROLE_DEFINITIONS:
            raise CodexAdapterError("unsupported_role", f"role must be one of {sorted(ROLE_DEFINITIONS)}",
                                    category="CONFIG_ERROR")
        if not isinstance(context, str) or not context.strip():
            raise CodexAdapterError("empty_context", "context must be a nonempty prompt", category="CONFIG_ERROR")
        if not isinstance(task, Mapping):
            raise CodexAdapterError("invalid_task", "task must be a mapping", category="CONFIG_ERROR")
        for key in ("feature_id", "milestone_id"):
            if not isinstance(task.get(key), str) or not task[key]:
                raise CodexAdapterError("invalid_task", f"task.{key} must be a nonempty string", category="CONFIG_ERROR")
        if not isinstance(ownership, Mapping):
            raise CodexAdapterError("invalid_ownership", "ownership must be a mapping", category="CONFIG_ERROR")
        for key in ("run_id", "lease_id"):
            if not isinstance(ownership.get(key), str) or not ownership[key].strip():
                raise CodexAdapterError("invalid_ownership", f"ownership.{key} must be a nonempty string",
                                        category="CONFIG_ERROR")
        run_id, lease_id = ownership["run_id"].strip(), ownership["lease_id"].strip()
        if run_id in self._runs:
            raise CodexAdapterError("duplicate_run", f"run {run_id} was already started")
        head_sha = ownership.get("head_sha")
        if head_sha is not None and (not isinstance(head_sha, str) or not _SHA_RE.fullmatch(head_sha)):
            raise CodexAdapterError("invalid_head_sha", "ownership.head_sha must be a full lowercase SHA",
                                    category="CONFIG_ERROR")
        routing = self._route(task, role)
        definition = role_configuration(role)
        if role == ROLE_REVIEWER:
            if self.reviewer_sandbox not in _READ_ONLY_SANDBOXES:
                raise CodexAdapterError("unsafe_reviewer_permissions",
                                        "reviewer sandbox must be read-only", category="SECURITY_INCIDENT")
            definition["sandbox"] = self.reviewer_sandbox

        transport = self._require_transport()
        started = transport.request("thread/start", {
            "cwd": str(self.project_dir), "approvalPolicy": APPROVAL_POLICY,
            "sandbox": definition["sandbox"], "ephemeral": False,
            "developerInstructions": definition["instructions"]})  # g0:allow:secrets #134 protocol field name
        thread = started.get("thread") if isinstance(started, dict) else None
        thread_id = thread.get("id") if isinstance(thread, dict) else None
        if (not isinstance(thread_id, str) or not _THREAD_RE.fullmatch(thread_id)
                or thread.get("ephemeral") is not False):
            raise CodexAdapterError("invalid_native_session",
                                    "thread/start did not return a persisted thread with a valid id")
        turn_started = transport.request("turn/start", {
            "threadId": thread_id, "approvalPolicy": APPROVAL_POLICY,
            "sandboxPolicy": definition["sandbox_policy"],
            "input": [{"type": "text", "text": context}]})
        turn = turn_started.get("turn") if isinstance(turn_started, dict) else None
        turn_id = turn.get("id") if isinstance(turn, dict) else None
        if not isinstance(turn_id, str) or not turn_id:
            raise CodexAdapterError("invalid_native_session", "turn/start did not return a turn id")
        record = {
            "harness": "codex", "version": version,
            "feature_id": task["feature_id"], "milestone_id": task["milestone_id"], "role": role,
            "run_id": run_id, "lease_id": lease_id, "generation": ownership.get("generation"),
            "head_sha": head_sha, "worker_id": ownership.get("worker_id"),
            "session_id": thread_id, "turn_id": turn_id, "project_dir": str(self.project_dir),
            "started_at": time.time(), "started_monotonic": self._clock(), "authenticated": False,
            "turn_status": None, "cancel_requested": False, "denied_requests": [], "children": [],
        }
        if routing is not None:
            record["routing"] = routing
        self._runs[run_id] = record
        return self._public(record)

    def _route(self, task: Mapping[str, Any], role: str) -> dict[str, Any] | None:
        """Resolve the model before any native request; refuse, never fall back."""
        if self.router is None:
            return None
        stage = "review" if role == ROLE_REVIEWER else "implement"
        try:
            return self.router.route(stage, task.get("agent_role"), task.get("routing_override"))
        except RoutingCeilingReached as exc:
            raise CodexAdapterError(exc.code, str(exc), category="CHECKPOINT") from exc
        except RoutingError as exc:
            raise CodexAdapterError(exc.code, str(exc), category="CONFIG_ERROR") from exc
        except Exception as exc:
            raise CodexAdapterError(
                "routing_failed", f"router raised {type(exc).__name__}", category="CONFIG_ERROR",
            ) from exc

    @staticmethod
    def _public(record: Mapping[str, Any]) -> dict[str, Any]:
        hidden = {"turn_status", "cancel_requested", "denied_requests", "children"}
        return {k: v for k, v in record.items() if k not in hidden}

    def bind_head(self, run: str | Mapping[str, Any], head_sha: str) -> dict[str, Any]:
        record = self._run(run)
        if not isinstance(head_sha, str) or not _SHA_RE.fullmatch(head_sha):
            raise CodexAdapterError("invalid_head_sha", "head_sha must be a full lowercase SHA", category="CONFIG_ERROR")
        record["head_sha"] = head_sha
        return self._public(record)

    def observe(self, run: str | Mapping[str, Any]) -> dict[str, Any]:
        """Read persisted turn history. Completion needs a completed row ending in an agent message."""
        record = self._run(run)
        transport = self._require_transport()
        self._observed.pop(record["run_id"], None)
        self._pump()
        try:
            listing = transport.request("thread/turns/list", {
                "threadId": record["session_id"], "itemsView": "full", "limit": 10})
        except CodexAdapterError as exc:
            if exc.code != "native_error":
                raise
            # The not-found error shape was not recorded: report unknown, never completion.
            return self._observation(record, "unknown", [], "request_error")
        rows = listing.get("data") if isinstance(listing, dict) else None
        if (not isinstance(rows, list) or len(rows) != 1 or not isinstance(rows[0], dict)
                or listing.get("nextCursor") is not None):
            if isinstance(rows, list) and not rows and self._within_grace(record):
                return self._observation(record, "running", [], "starting")
            return self._observation(record, "unknown", [], "invalid_native_turns")
        row = rows[0]
        status = row.get("status")
        items = row.get("items")
        items = items if isinstance(items, list) and all(isinstance(i, dict) for i in items) else None
        notified = record["turn_status"]
        tool_calls = [
            {"tool": item.get("type"), "status": item.get("status"), "session_id": record["session_id"],
             "call_id": item.get("id")}
            for item in items or () if item.get("type") not in _QUIET_ITEM_TYPES
            and item.get("type") != "subAgentActivity"]
        if status == "completed" and notified not in (None, "completed"):
            state = "unknown"
        elif status == "completed":
            final = items[-1] if items else {}
            state = "completed" if (final.get("type") == "agentMessage"
                                    and isinstance(final.get("text"), str)) else "unknown"
        elif status == "interrupted":
            state = "interrupted"
        elif self._within_grace(record):
            state = "running"
        else:
            # An in-progress or failure status string was never recorded; do not guess.
            state = "unknown"
        return self._observation(record, state, tool_calls, status if isinstance(status, str) else None)

    def _within_grace(self, record: Mapping[str, Any]) -> bool:
        return self._clock() - record.get("started_monotonic", float("-inf")) < _START_GRACE_SECONDS

    def _observation(self, record: dict[str, Any], state: str, tool_calls: list[dict[str, Any]],
                     native_status: str | None) -> dict[str, Any]:
        observation = {
            "harness": "codex", "version": record.get("version"), "run_id": record["run_id"],
            "session_id": record["session_id"], "role": record["role"], "state": state,
            "terminal": state in _TERMINAL_STATES, "native_status": native_status,
            "tool_calls": tool_calls, "child_sessions": [dict(c) for c in record["children"]],
            "denied_requests": [dict(d) for d in record["denied_requests"]],
            "authenticated": False,
        }
        self._observed[record["run_id"]] = observation
        return observation

    def cancel(self, run: str | Mapping[str, Any]) -> dict[str, Any]:
        """Request ``turn/interrupt`` and report only what is read back."""
        record = self._run(run)
        transport = self._require_transport()
        record["cancel_requested"] = True
        transport.request("turn/interrupt", {"threadId": record["session_id"], "turnId": record["turn_id"]})
        observation = self.observe(record)
        state = observation["state"]
        return {
            "run_id": record["run_id"], "session_id": record["session_id"], "requested": True,
            "state": state, "cancelled": state == "interrupted",
            "already_terminal": state == "completed", "automatic_replay": False,
            "observation": observation,
        }

    def recover(self, run: str | Mapping[str, Any]) -> dict[str, Any]:
        """Report persisted native state; never claim replay or preserved work."""
        record = self._run(run)
        state = self.observe(record)["state"]
        base = {"run_id": record["run_id"], "state": state, "automatic_replay": False}
        if state == "missing":
            return {**base, "supported": False, "recovered": False, "reason": "native_session_missing"}
        if state == "completed":
            return {**base, "supported": True, "recovered": True, "reason": "native_terminal_state_observed"}
        if state == "running":
            return {**base, "supported": True, "recovered": False, "reason": "run_still_active",
                    "action": "observe_or_cancel_before_replacement"}
        return {**base, "supported": True, "recovered": False,
                "reason": "session_persisted_without_terminal_evidence", "action": "manual_resume_required"}

    def build_receipt(self, run: str | Mapping[str, Any], *, outcome: str, summary: str = "",
                      observed: Mapping[str, Any] | None = None,
                      evidence: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
        record = self._run(run)
        if outcome not in _RECEIPT_OUTCOMES:
            raise CodexAdapterError("invalid_outcome", f"outcome must be one of {sorted(_RECEIPT_OUTCOMES)}",
                                    category="CONFIG_ERROR")
        observation = dict(observed) if observed is not None else self.observe(record)
        body = {
            "kind": "codex_thread_receipt", "harness": "codex", "version": record["version"],
            "feature_id": record["feature_id"], "milestone_id": record["milestone_id"],
            "role": record["role"], "run_id": record["run_id"], "lease_id": record["lease_id"],
            "generation": record.get("generation"), "head_sha": record.get("head_sha"),
            "session_id": record["session_id"], "outcome": outcome, "summary": summary.strip(),
            "observed_state": observation.get("state"),
            "tool_calls": list(observation.get("tool_calls") or []),
            "child_sessions": list(observation.get("child_sessions") or []),
            "evidence": [dict(item) for item in (evidence or ())],
            **({"routing": dict(record["routing"])} if record.get("routing") else {}),
            "launcher_observed": True, "authenticated": False,
            "controller_validation_required": True, "observed_at": time.time(),
        }
        body["receipt_sha256"] = _sha256(body)
        return body

    @staticmethod
    def _validate_receipt(receipt: Mapping[str, Any]) -> None:
        if not isinstance(receipt, Mapping):
            raise CodexAdapterError("invalid_receipt", "receipt must be a mapping", category="CONFIG_ERROR")
        required = {"kind", "harness", "version", "feature_id", "milestone_id", "role", "run_id", "lease_id",
                    "session_id", "outcome", "observed_state", "launcher_observed", "authenticated",
                    "controller_validation_required"}
        missing = sorted(required - set(receipt))
        if missing:
            raise CodexAdapterError("invalid_receipt", f"receipt missing fields: {missing}", category="CONFIG_ERROR")
        if receipt.get("kind") != "codex_thread_receipt" or receipt.get("harness") != "codex":
            raise CodexAdapterError("invalid_receipt", "unexpected receipt kind or harness", category="CONFIG_ERROR")
        if receipt.get("outcome") not in _RECEIPT_OUTCOMES:
            raise CodexAdapterError("invalid_receipt", "unexpected receipt outcome", category="CONFIG_ERROR")
        if receipt.get("authenticated") is not False:
            raise CodexAdapterError("unsupported_authentication_claim",
                                    "Codex receipts are launcher-observed and cannot claim authentication",
                                    category="SECURITY_INCIDENT")
        if receipt.get("launcher_observed") is not True or receipt.get("controller_validation_required") is not True:
            raise CodexAdapterError("invalid_receipt",
                                    "receipt must be launcher-observed and require controller validation",
                                    category="CONFIG_ERROR")
        if not isinstance(receipt.get("session_id"), str) or not _THREAD_RE.fullmatch(receipt["session_id"]):
            raise CodexAdapterError("invalid_receipt", "receipt has an invalid native thread id",
                                    category="CONFIG_ERROR")
        if not isinstance(receipt.get("run_id"), str) or not receipt["run_id"]:
            raise CodexAdapterError("invalid_receipt", "receipt has an invalid run id", category="CONFIG_ERROR")
        if receipt.get("head_sha") is not None and (
                not isinstance(receipt["head_sha"], str) or not _SHA_RE.fullmatch(receipt["head_sha"])):
            raise CodexAdapterError("invalid_receipt", "receipt has an invalid head SHA", category="CONFIG_ERROR")

    def submit_result(self, receipt: Mapping[str, Any]) -> dict[str, Any]:
        """Validate a receipt as a claim. This does not certify completion or review."""
        self._validate_receipt(receipt)
        if receipt.get("role") == ROLE_REVIEWER:
            raise CodexAdapterError(
                "unsupported_reviewer_provenance",
                "Codex reviewer threads are not authenticated as a distinct owner; review receipts are refused",
                category="SECURITY_INCIDENT")
        run_id = str(receipt["run_id"])
        record = self._run(run_id)
        for key in ("feature_id", "milestone_id", "role", "lease_id", "session_id"):
            if receipt.get(key) != record.get(key):
                raise CodexAdapterError("receipt_binding_mismatch",
                                        f"receipt {key} does not match the launcher-observed run",
                                        category="SECURITY_INCIDENT")
        if receipt.get("head_sha") not in (None, record.get("head_sha")):
            raise CodexAdapterError("receipt_binding_mismatch",
                                    "receipt head SHA does not match the launcher-observed run",
                                    category="SECURITY_INCIDENT")
        digest = receipt.get("receipt_sha256")
        if digest is not None and digest != _sha256({k: v for k, v in receipt.items() if k != "receipt_sha256"}):
            raise CodexAdapterError("receipt_digest_mismatch", "receipt digest does not match its contents",
                                    category="SECURITY_INCIDENT")
        observed = self._observed.get(run_id)
        if observed is None and receipt.get("outcome") == "completed":
            raise CodexAdapterError("unverified_completion", "no launcher observation exists for this run")
        if observed is not None and (
                receipt.get("observed_state") != observed.get("state")
                or _sha256([receipt.get("tool_calls") or [], receipt.get("child_sessions") or []])
                != _sha256([observed.get("tool_calls") or [], observed.get("child_sessions") or []])):
            raise CodexAdapterError("receipt_observation_mismatch",
                                    "receipt observation does not match the last launcher observation",
                                    category="SECURITY_INCIDENT")
        if receipt.get("outcome") == "completed" and observed is not None and observed.get("state") != "completed":
            raise CodexAdapterError("unverified_completion",
                                    f"launcher observed {observed.get('state')}, not completed")
        return {"accepted": True, "trusted": False, "claim": True, "controller_validation_required": True,
                "run_id": run_id, "session_id": receipt["session_id"],
                "receipt_sha256": receipt.get("receipt_sha256") or _sha256(receipt)}

    def submit_review_receipt(self, receipt: Mapping[str, Any]) -> dict[str, Any]:
        """Always refuse reviewer receipts until an authenticated boundary exists."""
        self._validate_receipt(receipt)
        raise CodexAdapterError(
            "unsupported_reviewer_provenance",
            "independent review cannot be established from a Codex sandbox request or local thread",
            category="SECURITY_INCIDENT")

    def submit_worker_receipt(self, controller: Any, receipt: Mapping[str, Any], *, expected_revision: int,
                              idempotency_key: str) -> dict[str, Any]:
        """Validate a completed implementer receipt, then request controller verification."""
        self.submit_result(receipt)
        if receipt.get("role") != ROLE_IMPLEMENTER:
            raise CodexAdapterError("unsupported_receipt_role",
                                    "only implementer receipts can request milestone verification",
                                    category="SECURITY_INCIDENT")
        if receipt.get("outcome") != "completed":
            raise CodexAdapterError("incomplete_run",
                                    "only a completed launcher-observed run can request verification",
                                    retryable=True)
        state = controller.request_milestone_verification(
            receipt["feature_id"], receipt["milestone_id"], lease_id=receipt["lease_id"],
            head_sha=receipt["head_sha"], summary=receipt.get("summary") or "Codex implementer run completed",
            expected_revision=expected_revision, idempotency_key=idempotency_key)
        return {"controller_state": state, "receipt_sha256": receipt.get("receipt_sha256"),
                "worker_claim_trusted": False}


def assert_distinct_reviewer(*, author_id: str | None, reviewer_id: str | None,
                             author_session_id: str | None = None,
                             reviewer_session_id: str | None = None) -> None:
    """Reject self-review and the same native thread before any controller write."""
    if author_id and reviewer_id and author_id.strip().lower() == reviewer_id.strip().lower():
        raise CodexAdapterError("self_review_rejected", "reviewer must differ from the implementer",
                                category="SECURITY_INCIDENT")
    if author_session_id and reviewer_session_id and author_session_id == reviewer_session_id:
        raise CodexAdapterError("self_review_rejected", "reviewer thread must differ from the implementer thread",
                                category="SECURITY_INCIDENT")
