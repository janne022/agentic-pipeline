"""OpenCode harness adapter: roles, server runs, observation, and receipts.

The adapter talks to the documented OpenCode HTTP server (``opencode serve``)
and to its JSON event stream (``opencode run --format json``). It is deliberately
launcher-observed: a returned receipt is a claim for the controller to validate,
not an authenticated proof of identity, completion, review, or CI success.

Tested with OpenCode ``1.18.10``. See ``docs/opencode-integration.md`` for the
supported commands, observed evidence, and the capabilities this adapter
explicitly refuses to claim.
"""
from __future__ import annotations

import base64
import fnmatch
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import secrets
import shutil
import subprocess
import threading
import time
from typing import Any, Callable, Iterable, Mapping, Sequence
import urllib.error
import urllib.parse
import urllib.request

from .model_routing import RoutingCeilingReached, RoutingError

TESTED_VERSION = "1.18.10"
SUPPORTED_VERSIONS = frozenset({TESTED_VERSION})

ROLE_IMPLEMENTER = "apipe-implementer"
ROLE_REVIEWER = "apipe-reviewer"
ROLES = (ROLE_IMPLEMENTER, ROLE_REVIEWER)

ROLE_DEFINITIONS: dict[str, dict[str, Any]] = {
    ROLE_IMPLEMENTER: {
        "description": "agentic-pipeline implementer: may read, edit, and run commands in the assigned worktree.",
        "mode": "primary",
        "permission": {
            "read": "allow",
            "glob": "allow",
            "grep": "allow",
            "list": "allow",
            "edit": "allow",
            "bash": "allow",
            "external_directory": "deny",
            "webfetch": "deny",
            "websearch": "deny",
            "task": {"*": "deny"},
        },
    },
    ROLE_REVIEWER: {
        "description": "agentic-pipeline reviewer: read-only inspection; no edits, commands, delegation, or network.",
        "mode": "primary",
        "permission": {
            "read": "allow",
            "glob": "allow",
            "grep": "allow",
            "list": "allow",
            "edit": "deny",
            "bash": "deny",
            "external_directory": "deny",
            "webfetch": "deny",
            "websearch": "deny",
            "task": {"*": "deny"},
        },
    },
}

_SESSION_RE = re.compile(r"^ses_[A-Za-z0-9]+$")
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_RUN_STATES = frozenset({"running", "completed", "aborted", "failed", "interrupted", "missing", "unknown"})
_RECEIPT_OUTCOMES = frozenset({"completed", "failed", "cancelled", "interrupted", "blocked"})
_TERMINAL_STATES = frozenset({"completed", "aborted", "failed", "missing"})
_UNSET = object()
# A session that has no assistant message yet is still starting, not interrupted.
_START_GRACE_SECONDS = 5.0


class OpenCodeAdapterError(RuntimeError):
    """A typed adapter refusal or native failure."""

    def __init__(
        self,
        code: str,
        diagnostic: str,
        *,
        category: str = "RUN_PROTOCOL_ERROR",
        retryable: bool = False,
        http_status: int | None = None,
    ) -> None:
        self.http_status = http_status
        self.code = code
        self.diagnostic = diagnostic
        self.category = category
        self.retryable = retryable
        super().__init__(f"{code}: {diagnostic}")

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "diagnostic": self.diagnostic,
            "category": self.category,
            "retryable": self.retryable,
        }


def _sha256(value: Any) -> str:
    payload = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def parse_version(raw: str | None) -> str | None:
    """Extract a dotted version from CLI output without accepting arbitrary text."""
    if not isinstance(raw, str):
        return None
    match = re.fullmatch(r"\s*(\d+\.\d+\.\d+)\s*", raw)
    return match.group(1) if match else None


def version_supported(version: str | None) -> bool:
    return version in SUPPORTED_VERSIONS


def probe_version(
    executable: str | None = None,
    *,
    env: Mapping[str, str] | None = None,
    timeout: float = 15.0,
) -> dict[str, Any]:
    """Read ``opencode --version``. This never starts a session."""
    path = executable or shutil.which("opencode")
    if not path:
        return {"available": False, "path": None, "version": None, "supported": False,
                "diagnostic": "opencode_not_found"}
    try:
        proc = subprocess.run(
            [path, "--version"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
            env=dict(env) if env is not None else None,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"available": False, "path": path, "version": None, "supported": False,
                "diagnostic": f"version_probe_failed:{type(exc).__name__}"}
    version = parse_version(proc.stdout)
    return {
        "available": proc.returncode == 0 and version is not None,
        "path": path,
        "version": version,
        "supported": version_supported(version),
        "diagnostic": None if proc.returncode == 0 and version is not None else "unexpected_version_output",
    }


def role_configuration(role: str) -> dict[str, Any]:
    """Return a defensive copy of one agent role definition."""
    if role not in ROLE_DEFINITIONS:
        raise OpenCodeAdapterError(
            "unsupported_role",
            f"role must be one of {sorted(ROLE_DEFINITIONS)}",
            category="CONFIG_ERROR",
        )
    return json.loads(json.dumps(ROLE_DEFINITIONS[role]))


def project_configuration(*, model: str | None = None) -> dict[str, Any]:
    """Build an OpenCode project config containing only the pipeline roles."""
    config: dict[str, Any] = {
        "$schema": "https://opencode.ai/config.json",
        "snapshot": False,
        "autoupdate": False,
        "agent": {role: role_configuration(role) for role in ROLES},
    }
    if model is not None:
        if not isinstance(model, str) or not model.strip():
            raise OpenCodeAdapterError("invalid_model", "model must be a nonempty string", category="CONFIG_ERROR")
        config["model"] = model.strip()
    return config


def write_project_configuration(
    project_dir: str | Path,
    *,
    model: str | None = None,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Write ``opencode.json`` into a disposable project.

    An existing file is refused unless ``overwrite`` is set, so an adapter run
    cannot silently replace a repository's configuration.
    """
    project = Path(project_dir).resolve()
    if not project.is_dir():
        raise OpenCodeAdapterError("project_missing", f"project directory does not exist: {project}", category="CONFIG_ERROR")
    path = project / "opencode.json"
    if path.exists() and not overwrite:
        raise OpenCodeAdapterError("config_exists", f"refusing to replace {path}", category="CONFIG_ERROR")
    payload = project_configuration(model=model)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {
        "path": str(path),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "roles": list(ROLES),
        "model": model,
    }


class OpenCodeClient:
    """Small JSON HTTP client for the OpenCode server, injectable for tests."""

    def __init__(
        self,
        base_url: str,
        *,
        password: str,
        opener: Callable[..., Any] | None = None,
        timeout: float = 30.0,
    ) -> None:
        try:
            parsed = urllib.parse.urlsplit(base_url)
            valid = (parsed.scheme == "http" and parsed.hostname == "127.0.0.1"
                     and parsed.username is None and parsed.password is None and parsed.port is not None
                     and 1 <= parsed.port <= 65535 and parsed.path in {"", "/"}
                     and not parsed.query and not parsed.fragment)
        except (ValueError, TypeError):
            valid = False
        if not valid or not isinstance(password, str) or not password:
            raise OpenCodeAdapterError("invalid_server_address", "authenticated loopback server address required", category="CONFIG_ERROR")
        self.base_url = base_url.rstrip("/")
        self._authorization = "Basic " + base64.b64encode(("opencode:" + password).encode("utf-8")).decode("ascii")
        self._opener = opener or urllib.request.build_opener(
            urllib.request.ProxyHandler({}), _NoRedirect(),
        ).open
        self.timeout = timeout

    def request(
        self,
        method: str,
        path: str,
        payload: Any = _UNSET,
        *,
        timeout: float | None = None,
    ) -> Any:
        if not path.startswith("/"):
            raise OpenCodeAdapterError("invalid_request_path", "path must start with '/'", category="CONFIG_ERROR")
        data = None
        headers = {"accept": "application/json", "authorization": self._authorization}
        if payload is not _UNSET:
            data = json.dumps(payload).encode("utf-8")
            headers["content-type"] = "application/json"
        request = urllib.request.Request(
            self.base_url + path,
            data=data,
            headers=headers,
            method=method,
        )
        try:
            with self._opener(request, timeout=timeout or self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            raise OpenCodeAdapterError(
                "server_http_error",
                f"{method} {path} returned HTTP {exc.code}",
                category="INFRA_WAIT",
                retryable=exc.code >= 500 or exc.code == 429,
                http_status=exc.code,
            ) from exc
        except (urllib.error.URLError, OSError, TimeoutError) as exc:
            raise OpenCodeAdapterError(
                "server_unavailable",
                f"{method} {path} failed: {type(exc).__name__}",
                category="INFRA_WAIT",
                retryable=True,
            ) from exc
        if not raw:
            return None
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise OpenCodeAdapterError(
                "malformed_server_response",
                f"{method} {path} returned non-JSON data",
            ) from exc

    def get(self, path: str) -> Any:
        return self.request("GET", path)

    def post(self, path: str, payload: Any = _UNSET) -> Any:
        return self.request("POST", path, payload)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class OpenCodeServer:
    """Start and stop an ``opencode serve`` process on a loopback port."""

    def __init__(
        self,
        project_dir: str | Path,
        *,
        executable: str | None = None,
        host: str = "127.0.0.1",
        port: int = 0,
        env: Mapping[str, str] | None = None,
        startup_timeout: float = 30.0,
    ) -> None:
        self.project_dir = Path(project_dir).resolve()
        self.executable = executable or shutil.which("opencode")
        self.host = host
        self.port = port
        self.env = dict(env) if env is not None else dict(os.environ)
        self.startup_timeout = startup_timeout
        self.client: OpenCodeClient | None = None
        self._process: subprocess.Popen[Any] | None = None

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"

    def start(self) -> "OpenCodeServer":
        if self._process is not None and self._process.poll() is None:
            return self
        if not self.executable:
            raise OpenCodeAdapterError("opencode_not_found", "opencode executable is not on PATH", category="CONFIG_ERROR")
        if not self.project_dir.is_dir():
            raise OpenCodeAdapterError("project_missing", f"project directory does not exist: {self.project_dir}", category="CONFIG_ERROR")
        if self.host != "127.0.0.1" or self.port != 0:
            raise OpenCodeAdapterError("invalid_server_address", "server must use 127.0.0.1 and port 0", category="CONFIG_ERROR")
        password = secrets.token_urlsafe(32)
        child_env = dict(self.env)
        child_env["OPENCODE_SERVER_USERNAME"] = "opencode"
        child_env["OPENCODE_SERVER_PASSWORD"] = password
        try:
            self._process = subprocess.Popen(
                [self.executable, "serve", "--hostname", self.host, "--port", "0", "--pure"],
                cwd=self.project_dir,
                env=child_env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
            )
        except OSError as exc:
            raise OpenCodeAdapterError(
                "server_start_failed",
                f"could not start opencode serve: {type(exc).__name__}",
                category="INFRA_WAIT",
                retryable=True,
            ) from exc
        stdout_lines: queue.Queue[str] = queue.Queue(maxsize=64)
        found = threading.Event()
        process = self._process
        def drain() -> None:
            assert process.stdout is not None
            while line := process.stdout.readline(4096):
                if not found.is_set():
                    try:
                        stdout_lines.put_nowait(line)
                    except queue.Full:
                        pass
        threading.Thread(target=drain, daemon=True).start()
        deadline = time.monotonic() + max(1.0, self.startup_timeout)
        last_error: Exception | None = None
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                self.stop()
                raise OpenCodeAdapterError(
                    "server_exited",
                    f"opencode serve exited with code {process.returncode}",
                    category="INFRA_WAIT",
                    retryable=True,
                )
            if self.client is None:
                try:
                    line = stdout_lines.get(timeout=0.1).strip()
                except queue.Empty:
                    continue
                match = re.fullmatch(r"opencode server listening on http://127\.0\.0\.1:(\d+)", line)
                if not match:
                    continue
                selected_port = int(match.group(1))
                if not 1 <= selected_port <= 65535:
                    continue
                self.port = selected_port
                self.client = OpenCodeClient(self.base_url, password=password)
                found.set()
            try:
                health = self.client.get("/global/health")
                if isinstance(health, dict) and health.get("healthy") is True and process.poll() is None:
                    return self
            except OpenCodeAdapterError as exc:
                last_error = exc
            time.sleep(0.1)
        self.stop()
        raise OpenCodeAdapterError(
            "server_start_timeout",
            f"opencode serve did not become healthy within {self.startup_timeout}s"
            + (f" ({type(last_error).__name__})" if last_error else ""),
            category="INFRA_WAIT",
            retryable=True,
        )

    def stop(self) -> dict[str, Any]:
        process, self._process = self._process, None
        self.client = None
        self.port = 0
        if process is None:
            return {"stopped": True, "already_stopped": True}
        if process.poll() is not None:
            return {"stopped": True, "exit_code": process.returncode}
        if os.name == "nt":
            # The npm shim starts the real server in a child process. Terminate
            # the owned tree so a disposable probe cannot leave a listener behind.
            killed = subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            try:
                process.wait(timeout=5)
                return {"stopped": True, "outcome": "terminated_tree", "exit_code": process.returncode,
                        "taskkill_exit_code": killed.returncode}
            except subprocess.TimeoutExpired:
                pass
        process.terminate()
        try:
            process.wait(timeout=5)
            outcome = "terminated"
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)
            outcome = "killed"
        return {"stopped": True, "outcome": outcome, "exit_code": process.returncode}

    def __enter__(self) -> "OpenCodeServer":
        return self.start()

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.stop()


class OpenCodeAdapter:
    """Role-scoped OpenCode runs with launcher-observed receipts.

    Runs require an owned :class:`OpenCodeServer` and its matching client.
    """

    def __init__(
        self,
        *,
        project_dir: str | Path,
        version: str | None = None,
        executable: str | None = None,
        server: OpenCodeServer | None = None,
        client: OpenCodeClient | None = None,
        model: str | None = None,
        clock: Callable[[], float] = time.monotonic,
        router: Any = None,
    ) -> None:
        self.router = router
        self.project_dir = Path(project_dir).resolve()
        self.executable = executable
        self._clock = clock
        self.model = model
        self.server = server
        self.client = client or (server.client if server is not None else None)
        self.version = version
        self._version_checked = False
        self._runs: dict[str, dict[str, Any]] = {}
        self._observed: dict[str, dict[str, Any]] = {}

    def attach_server(self, server: OpenCodeServer) -> "OpenCodeAdapter":
        self.server = server
        self.client = server.client
        return self

    def _require_client(self) -> OpenCodeClient:
        if not isinstance(self.server, OpenCodeServer):
            raise OpenCodeAdapterError("server_not_configured", "an adapter-owned server is required", category="CONFIG_ERROR")
        if self.client is None:
            self.server.start()
            self.client = self.server.client
        process = self.server._process
        if (process is None or process.poll() is not None or self.client is not self.server.client
                or self.project_dir != self.server.project_dir):
            raise OpenCodeAdapterError("server_not_owned", "server process or client is not the active owned launch", category="SECURITY_INCIDENT")
        assert self.client is not None
        return self.client

    def _ensure_version(self) -> str | None:
        if not self._version_checked:
            if self.version is not None and not version_supported(self.version):
                raise OpenCodeAdapterError("unsupported_version", "requested OpenCode version is unsupported", category="CONFIG_ERROR")
            if self.server is not None and self.executable is not None and self.server.executable != self.executable:
                raise OpenCodeAdapterError("unsupported_version", "adapter executable differs from server executable", category="CONFIG_ERROR")
            executable = self.server.executable if self.server is not None else self.executable
            probed = probe_version(executable)
            if not probed["available"]:
                raise OpenCodeAdapterError(
                    "opencode_unavailable",
                    str(probed["diagnostic"]),
                    category="CONFIG_ERROR",
                )
            if self.version is not None and self.version != probed["version"]:
                raise OpenCodeAdapterError("unsupported_version", "requested version does not match executable", category="CONFIG_ERROR")
            self.version = probed["version"]
            self._version_checked = True
        return self.version

    def capabilities(self, *, verified: Iterable[str] | None = None) -> dict[str, Any]:
        """Report implemented operations separately from operations actually verified.

        Caller-supplied operation names are not proof of a recorded live probe.
        """
        version = self.version
        if not self._version_checked:
            probed = probe_version(self.executable)
            version = probed["version"]
        if verified:
            raise OpenCodeAdapterError("unverified_capability_claim", "capability verification requires recorded evidence", category="CONFIG_ERROR")
        verified_operations: list[str] = []
        return {
            "harness": "opencode",
            "version": version,
            "tested_version": TESTED_VERSION,
            "supported_versions": sorted(SUPPORTED_VERSIONS),
            "version_supported": version_supported(version),
            "operations": {
                "capabilities": "implemented",
                "start": "implemented",
                "observe": "implemented",
                "cancel": "implemented",
                "recover": "partial",
                "submit_result": "implemented",
                "submit_worker_receipt": "implemented",
                "submit_review_receipt": "unsupported",
            },
            "verified": verified_operations,
            "unverified": sorted({
                "start", "observe", "cancel", "recover", "submit_result",
                "submit_worker_receipt", "submit_review_receipt",
            } - set(verified_operations)),
            "unsupported": {
                "authenticated_reviewer_provenance": (
                    "A role configuration and a launcher-observed session do not authenticate a separate owner. "
                    "Review receipts are refused; release and independent-review claims fail closed."
                ),
                "authenticated_ci": (
                    "OpenCode does not read required GitHub checks. CI evidence must come from the existing "
                    "read-only CI observer and be admitted by the controller."
                ),
                "automatic_crash_replay": (
                    "A persisted or interrupted session can be inspected, but in-progress work is not replayed "
                    "automatically after a worker crash."
                ),
            },
            "constraints": {
                "server": "opencode serve --hostname 127.0.0.1 --port <port>",
                "cli_events": "opencode run --format json",
                "authentication": "uses the existing provider authentication of the invoking account",
                "role_isolation": "tool exposure only; not an OS sandbox or authenticated identity boundary",
                "trust_boundary": "receipts are launcher-observed claims for controller validation",
            },
        }

    def _require_supported_version(self) -> str:
        version = self._ensure_version()
        if not version_supported(version):
            raise OpenCodeAdapterError(
                "unsupported_version",
                f"tested OpenCode version is {TESTED_VERSION}; observed {version or 'unknown'}",
                category="CONFIG_ERROR",
            )
        assert version is not None
        return version

    def _require_role(self, role: str) -> None:
        if role not in ROLE_DEFINITIONS:
            raise OpenCodeAdapterError(
                "unsupported_role",
                f"role must be one of {sorted(ROLE_DEFINITIONS)}",
                category="CONFIG_ERROR",
            )

    def _agents(self, client: OpenCodeClient) -> list[dict[str, Any]] | None:
        try:
            agents = client.get("/agent")
        except OpenCodeAdapterError:
            return None
        rows: Any = agents
        if isinstance(agents, dict):
            rows = agents.get("agents", agents.get("data"))
        if not isinstance(rows, list):
            return None
        if any(not isinstance(row, dict) or not isinstance(row.get("name"), str) for row in rows):
            return None
        return rows

    @staticmethod
    def _reviewer_permissions_safe(agent: dict[str, Any]) -> bool:
        """Require blanket denials with no later possibly matching exceptions."""
        return OpenCodeAdapter._denies(agent, ("edit", "bash", "task", "webfetch", "websearch"))

    @staticmethod
    def _implementer_permissions_safe(agent: dict[str, Any]) -> bool:
        """Implementers may edit and run bash, but nothing outside the project or the run."""
        return OpenCodeAdapter._denies(agent, ("external_directory", "task", "webfetch", "websearch"))

    @staticmethod
    def _denies(agent: dict[str, Any], tools: Sequence[str]) -> bool:
        rules = agent.get("permission")
        if not isinstance(rules, list) or any(
            not isinstance(rule, dict)
            or not all(isinstance(rule.get(key), str) for key in ("permission", "pattern", "action"))
            or rule["action"] not in {"allow", "ask", "deny"}
            for rule in rules
        ):
            return False
        for tool in tools:
            blanket = -1
            for index, rule in enumerate(rules):
                if fnmatch.fnmatchcase(tool, rule["permission"]) and rule["pattern"] == "*" and rule["action"] == "deny":
                    blanket = index
            if blanket < 0 or any(
                fnmatch.fnmatchcase(tool, rule["permission"]) and rule["action"] != "deny"
                for rule in rules[blanket + 1:]
            ):
                return False
        return True

    def _route(self, task: Mapping[str, Any], role: str) -> dict[str, Any] | None:
        """Resolve the model before any native request; refuse, never fall back."""
        if self.router is None:
            return None
        stage = "review" if role == ROLE_REVIEWER else "implement"
        try:
            return self.router.route(stage, task.get("agent_role"), task.get("routing_override"))
        except RoutingCeilingReached as exc:
            raise OpenCodeAdapterError(exc.code, str(exc), category="CHECKPOINT") from exc
        except RoutingError as exc:
            raise OpenCodeAdapterError(exc.code, str(exc), category="CONFIG_ERROR") from exc
        except Exception as exc:
            raise OpenCodeAdapterError(
                "routing_failed", f"router raised {type(exc).__name__}", category="CONFIG_ERROR",
            ) from exc

    def start(
        self,
        task: Mapping[str, Any],
        role: str,
        context: str,
        ownership: Mapping[str, Any],
    ) -> dict[str, Any]:
        """Request a bounded native run and return launcher-observed identity."""
        version = self._require_supported_version()
        self._require_role(role)
        if not isinstance(context, str) or not context.strip():
            raise OpenCodeAdapterError("empty_context", "context must be a nonempty prompt", category="CONFIG_ERROR")
        if not isinstance(task, Mapping):
            raise OpenCodeAdapterError("invalid_task", "task must be a mapping", category="CONFIG_ERROR")
        feature_id = task.get("feature_id")
        milestone_id = task.get("milestone_id")
        if not isinstance(feature_id, str) or not feature_id:
            raise OpenCodeAdapterError("invalid_task", "task.feature_id must be a nonempty string", category="CONFIG_ERROR")
        if not isinstance(milestone_id, str) or not milestone_id:
            raise OpenCodeAdapterError("invalid_task", "task.milestone_id must be a nonempty string", category="CONFIG_ERROR")
        if not isinstance(ownership, Mapping):
            raise OpenCodeAdapterError("invalid_ownership", "ownership must be a mapping", category="CONFIG_ERROR")
        run_id = ownership.get("run_id")
        lease_id = ownership.get("lease_id")
        if not isinstance(run_id, str) or not run_id.strip():
            raise OpenCodeAdapterError("invalid_ownership", "ownership.run_id must be a nonempty string", category="CONFIG_ERROR")
        if not isinstance(lease_id, str) or not lease_id.strip():
            raise OpenCodeAdapterError("invalid_ownership", "ownership.lease_id must be a nonempty string", category="CONFIG_ERROR")
        run_id = run_id.strip()
        if run_id in self._runs:
            raise OpenCodeAdapterError("duplicate_run", f"run {run_id} was already started", category="RUN_PROTOCOL_ERROR")
        head_sha = ownership.get("head_sha")
        if head_sha is not None and (not isinstance(head_sha, str) or not _SHA_RE.fullmatch(head_sha)):
            raise OpenCodeAdapterError("invalid_head_sha", "ownership.head_sha must be a full lowercase SHA", category="CONFIG_ERROR")

        routing = self._route(task, role)
        client = self._require_client()
        health =client.get("/global/health")
        if (not isinstance(health, dict) or health.get("healthy") is not True
                or health.get("version") != version):
            raise OpenCodeAdapterError("unsupported_version", "server version is unavailable or differs from executable", category="CONFIG_ERROR")
        agents = self._agents(client)
        matches = [agent for agent in agents or [] if agent["name"] == role]
        if len(matches) != 1:
            raise OpenCodeAdapterError(
                "agent_not_configured",
                f"agent {role!r} is not present in the project configuration",
                category="CONFIG_ERROR",
            )
        if role == ROLE_REVIEWER and not self._reviewer_permissions_safe(matches[0]):
            raise OpenCodeAdapterError(
                "unsafe_reviewer_permissions", "reviewer tool restrictions are missing or overridden",
                category="SECURITY_INCIDENT",
            )
        if role == ROLE_IMPLEMENTER and not self._implementer_permissions_safe(matches[0]):
            raise OpenCodeAdapterError(
                "unsafe_implementer_permissions",
                "implementer external_directory, task and web restrictions are missing or overridden",
                category="SECURITY_INCIDENT",
            )
        created = client.post("/session", {
            "title": f"apipe:{feature_id}:{milestone_id}:{run_id}",
        })
        session_id = created.get("id") if isinstance(created, dict) else None
        if not isinstance(session_id, str) or not _SESSION_RE.fullmatch(session_id):
            raise OpenCodeAdapterError(
                "invalid_native_session",
                "POST /session did not return a valid native session id",
            )
        native_directory = created.get("directory") if isinstance(created, dict) else None
        if native_directory is not None:
            try:
                matches_project = Path(native_directory).resolve() == self.project_dir
            except (OSError, TypeError):
                matches_project = False
            if not matches_project:
                try:
                    client.post(f"/session/{session_id}/abort")
                except OpenCodeAdapterError:
                    pass
                raise OpenCodeAdapterError(
                    "invalid_native_session",
                    "native session directory does not match the requested project",
                )
        prompt: dict[str, Any] = {
            "parts": [{"type": "text", "text": context}],
            "agent": role,
        }
        if routing is not None:
            prompt["model"] = {"providerID": routing["resolved_provider"], "modelID": routing["resolved_model"]}
        elif self.model:
            provider_id, _, model_id = self.model.partition("/")
            if not provider_id or not model_id:
                raise OpenCodeAdapterError(
                    "invalid_model",
                    "model must be a provider/model string",
                    category="CONFIG_ERROR",
                )
            prompt["model"] = {"providerID": provider_id, "modelID": model_id}
        try:
            client.post(f"/session/{session_id}/prompt_async", prompt)
        except OpenCodeAdapterError:
            try:
                client.post(f"/session/{session_id}/abort")
            except OpenCodeAdapterError:
                pass
            raise
        record = {
            "harness": "opencode",
            "version": version,
            "feature_id": feature_id,
            "milestone_id": milestone_id,
            "role": role,
            "run_id": run_id,
            "lease_id": lease_id.strip(),
            "generation": ownership.get("generation"),
            "head_sha": head_sha,
            "worker_id": ownership.get("worker_id"),
            "session_id": session_id,
            "project_dir": str(self.project_dir),
            "started_at": time.time(),
            "started_monotonic": self._clock(),
            "authenticated": False,
        }
        if routing is not None:
            record["routing"] = routing
        self._runs[run_id] = record
        return dict(record)

    def bind_head(self, run: str | Mapping[str, Any], head_sha: str) -> dict[str, Any]:
        """Bind the launcher-observed final source revision before issuing a receipt."""
        record = self._run(run)
        if not isinstance(head_sha, str) or not _SHA_RE.fullmatch(head_sha):
            raise OpenCodeAdapterError("invalid_head_sha", "head_sha must be a full lowercase SHA", category="CONFIG_ERROR")
        record["head_sha"] = head_sha
        return dict(record)

    def _run(self, run: str | Mapping[str, Any]) -> dict[str, Any]:
        run_id = run.get("run_id") if isinstance(run, Mapping) else run
        if not isinstance(run_id, str) or run_id not in self._runs:
            raise OpenCodeAdapterError(
                "unknown_run",
                "run was not started by this adapter instance",
                category="RUN_PROTOCOL_ERROR",
            )
        return self._runs[run_id]

    @staticmethod
    def _normalize_status(payload: Any, session_id: str) -> str | None:
        status = payload
        if isinstance(payload, dict):
            if session_id in payload:
                status = payload[session_id]
            elif set(payload) == {"type"}:
                status = payload
            else:
                status = None
        if isinstance(status, dict):
            value = status.get("type") or status.get("state")
            return value if isinstance(value, str) else None
        return status if isinstance(status, str) else None

    @staticmethod
    def _message_parts(messages: Any) -> list[tuple[dict[str, Any], dict[str, Any]]]:
        rows: list[tuple[dict[str, Any], dict[str, Any]]] = []
        if not isinstance(messages, list):
            return rows
        for message in messages:
            if not isinstance(message, dict):
                continue
            info = message.get("info") if isinstance(message.get("info"), dict) else message
            parts = message.get("parts")
            if not isinstance(parts, list) or not parts:
                rows.append((info, {}))
                continue
            for part in parts:
                if isinstance(part, dict):
                    rows.append((info, part))
        return rows

    def observe(self, run: str | Mapping[str, Any]) -> dict[str, Any]:
        """Read native status and tool evidence without trusting assistant text."""
        record = self._run(run)
        session_id = record["session_id"]
        client = self._require_client()
        self._observed.pop(record["run_id"], None)
        try:
            status_payload = client.get("/session/status")
        except OpenCodeAdapterError as exc:
            if exc.http_status == 404:
                return self._observation(record, "missing", [], [], "not_found", 0)
            raise
        if not isinstance(status_payload, dict) or (session_id in status_payload
                and self._normalize_status(status_payload, session_id) not in {"idle", "busy", "running", "retry"}):
            return self._observation(record, "unknown", [], [], "invalid_native_status", 0)
        try:
            messages = client.get(f"/session/{session_id}/message?limit=200")
        except OpenCodeAdapterError as exc:
            if exc.http_status == 404:
                return self._observation(record, "missing", [], [], "not_found", 0)
            raise
        if not isinstance(messages, list) or any(not isinstance(message, dict) for message in messages):
            return self._observation(record, "unknown", [], [], "invalid_native_messages", 0)
        status = self._normalize_status(status_payload, session_id)
        rows = self._message_parts(messages)
        last_message = messages[-1] if messages else {}
        latest = last_message.get("info") if isinstance(last_message.get("info"), dict) else {}
        if latest.get("role") != "assistant":
            latest = {}
        errors = [latest["error"]] if isinstance(latest.get("error"), dict) else []
        aborted = any(error.get("name") == "MessageAbortedError" for error in errors)
        failed = bool(errors) and not aborted
        completed_at = latest.get("time", {}).get("completed") if isinstance(latest.get("time"), dict) else None
        completed = (latest.get("sessionID") == session_id and latest.get("finish") == "stop"
                     and type(completed_at) in (int, float) and completed_at > 0)
        if aborted:
            state = "aborted"
        elif failed:
            state = "failed"
        elif status in {"busy", "running", "retry"}:
            state = "running"
        elif status in {"idle", None} and completed:
            state = "completed"
        elif (status is None and not any(isinstance(m.get("info"), dict) and m["info"].get("role") == "assistant"
                                         for m in messages)
              and self._clock() - record.get("started_monotonic", float("-inf")) < _START_GRACE_SECONDS):
            # Just started: the server has not produced an assistant message yet.
            state = "running"
        elif status in {"idle", None}:
            # No assistant completion record: the run stopped or never advanced.
            state = "interrupted"
        else:
            state = "unknown"

        tool_calls: list[dict[str, Any]] = []
        child_sessions: list[dict[str, Any]] = []
        for info, part in rows:
            if part.get("type") != "tool":
                continue
            native_state = part.get("state") if isinstance(part.get("state"), dict) else {}
            metadata = native_state.get("metadata") if isinstance(native_state.get("metadata"), dict) else {}
            call = {
                "tool": part.get("tool"),
                "status": native_state.get("status"),
                "session_id": info.get("sessionID"),
                "parent_session_id": metadata.get("parentSessionId"),
                "child_session_id": metadata.get("sessionId"),
                "call_id": part.get("callID") or part.get("id"),
            }
            tool_calls.append(call)
            if part.get("tool") == "task" and isinstance(metadata.get("sessionId"), str):
                child_sessions.append({
                    "parent_session_id": metadata.get("parentSessionId"),
                    "child_session_id": metadata["sessionId"],
                    "status": native_state.get("status"),
                })
        observation = self._observation(
            record, state, tool_calls, child_sessions, status, len(rows),
        )
        self._observed[record["run_id"]] = observation
        return observation

    @staticmethod
    def _observation(
        record: Mapping[str, Any],
        state: str,
        tool_calls: list[dict[str, Any]],
        child_sessions: list[dict[str, Any]],
        native_status: str | None,
        message_count: int,
    ) -> dict[str, Any]:
        return {
            "harness": "opencode",
            "version": record.get("version"),
            "run_id": record.get("run_id"),
            "session_id": record.get("session_id"),
            "role": record.get("role"),
            "state": state,
            "terminal": state in _TERMINAL_STATES,
            "native_status": native_status,
            "message_count": message_count,
            "tool_calls": tool_calls,
            "child_sessions": child_sessions,
            "authenticated": False,
        }

    def cancel(self, run: str | Mapping[str, Any]) -> dict[str, Any]:
        """Request native abort and report what the server actually returned."""
        record = self._run(run)
        client = self._require_client()
        accepted = client.post(f"/session/{record['session_id']}/abort")
        observation = self.observe(record)
        state = observation["state"]
        # Only a native abort is a cancellation. An interrupted run has no
        # abort evidence (it may have stopped for another reason), and a run
        # that finished or failed before the abort landed is already terminal.
        return {
            "run_id": record["run_id"],
            "session_id": record["session_id"],
            "requested": True,
            "accepted": accepted is True,
            "state": state,
            "cancelled": state == "aborted",
            "already_terminal": state in {"completed", "failed"},
            "automatic_replay": False,
            "observation": observation,
        }

    def recover(self, run: str | Mapping[str, Any]) -> dict[str, Any]:
        """Report persisted native state; never claim replay or preserved work."""
        record = self._run(run)
        observation = self.observe(record)
        state = observation["state"]
        if state == "missing":
            return {
                "run_id": record["run_id"],
                "supported": False,
                "recovered": False,
                "state": state,
                "reason": "native_session_missing",
                "automatic_replay": False,
            }
        if state in _TERMINAL_STATES:
            return {
                "run_id": record["run_id"],
                "supported": True,
                "recovered": True,
                "state": state,
                "reason": "native_terminal_state_observed",
                "automatic_replay": False,
            }
        if state == "running":
            return {
                "run_id": record["run_id"],
                "supported": True,
                "recovered": False,
                "state": state,
                "reason": "run_still_active",
                "action": "observe_or_cancel_before_replacement",
                "automatic_replay": False,
            }
        return {
            "run_id": record["run_id"],
            "supported": True,
            "recovered": False,
            "state": state,
            "reason": "session_persisted_without_terminal_evidence",
            "action": "manual_resume_required",
            "automatic_replay": False,
        }

    def build_receipt(
        self,
        run: str | Mapping[str, Any],
        *,
        outcome: str,
        summary: str = "",
        observed: Mapping[str, Any] | None = None,
        evidence: Sequence[Mapping[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Build a launcher-observed receipt from the current native observation."""
        record = self._run(run)
        if outcome not in _RECEIPT_OUTCOMES:
            raise OpenCodeAdapterError(
                "invalid_outcome",
                f"outcome must be one of {sorted(_RECEIPT_OUTCOMES)}",
                category="CONFIG_ERROR",
            )
        observation = dict(observed) if observed is not None else self.observe(record)
        body = {
            "kind": "opencode_session_receipt",
            "harness": "opencode",
            "version": record["version"],
            "feature_id": record["feature_id"],
            "milestone_id": record["milestone_id"],
            "role": record["role"],
            "run_id": record["run_id"],
            "lease_id": record["lease_id"],
            "generation": record.get("generation"),
            "head_sha": record.get("head_sha"),
            "session_id": record["session_id"],
            "outcome": outcome,
            "summary": summary.strip(),
            "observed_state": observation.get("state"),
            "tool_calls": list(observation.get("tool_calls") or []),
            "child_sessions": list(observation.get("child_sessions") or []),
            "evidence": [dict(item) for item in (evidence or ())],
            **({"routing": dict(record["routing"])} if record.get("routing") else {}),
            "launcher_observed": True,
            "authenticated": False,
            "controller_validation_required": True,
            "observed_at": time.time(),
        }
        body["receipt_sha256"] = _sha256(body)
        return body

    @staticmethod
    def _validate_receipt(receipt: Mapping[str, Any]) -> None:
        if not isinstance(receipt, Mapping):
            raise OpenCodeAdapterError("invalid_receipt", "receipt must be a mapping", category="CONFIG_ERROR")
        required = {
            "kind", "harness", "version", "feature_id", "milestone_id", "role",
            "run_id", "lease_id", "session_id", "outcome", "observed_state",
            "launcher_observed", "authenticated", "controller_validation_required",
        }
        missing = sorted(required - set(receipt))
        if missing:
            raise OpenCodeAdapterError("invalid_receipt", f"receipt missing fields: {missing}", category="CONFIG_ERROR")
        if receipt.get("kind") != "opencode_session_receipt" or receipt.get("harness") != "opencode":
            raise OpenCodeAdapterError("invalid_receipt", "unexpected receipt kind or harness", category="CONFIG_ERROR")
        if receipt.get("outcome") not in _RECEIPT_OUTCOMES:
            raise OpenCodeAdapterError("invalid_receipt", "unexpected receipt outcome", category="CONFIG_ERROR")
        if receipt.get("authenticated") is not False:
            raise OpenCodeAdapterError(
                "unsupported_authentication_claim",
                "OpenCode session receipts are launcher-observed and cannot claim authentication",
                category="SECURITY_INCIDENT",
            )
        if receipt.get("launcher_observed") is not True or receipt.get("controller_validation_required") is not True:
            raise OpenCodeAdapterError(
                "invalid_receipt",
                "receipt must be launcher-observed and require controller validation",
                category="CONFIG_ERROR",
            )
        if not isinstance(receipt.get("session_id"), str) or not _SESSION_RE.fullmatch(receipt["session_id"]):
            raise OpenCodeAdapterError("invalid_receipt", "receipt has an invalid native session id", category="CONFIG_ERROR")
        if not isinstance(receipt.get("run_id"), str) or not receipt["run_id"]:
            raise OpenCodeAdapterError("invalid_receipt", "receipt has an invalid run id", category="CONFIG_ERROR")
        if receipt.get("head_sha") is not None and (
            not isinstance(receipt.get("head_sha"), str) or not _SHA_RE.fullmatch(receipt["head_sha"])
        ):
            raise OpenCodeAdapterError("invalid_receipt", "receipt has an invalid head SHA", category="CONFIG_ERROR")

    def submit_result(self, receipt: Mapping[str, Any]) -> dict[str, Any]:
        """Validate a receipt as a claim. This does not certify completion or review.

        ``summary`` is launcher-authored free text with no native counterpart in the
        observation, so it is not compared to one; it is bound only by the receipt
        digest and reaches the controller as an untrusted claim.
        """
        self._validate_receipt(receipt)
        if receipt.get("role") == ROLE_REVIEWER:
            raise OpenCodeAdapterError(
                "unsupported_reviewer_provenance",
                "OpenCode reviewer sessions are not authenticated as a distinct owner; review receipts are refused",
                category="SECURITY_INCIDENT",
            )
        run_id = str(receipt["run_id"])
        record = self._run(run_id)
        for key in ("feature_id", "milestone_id", "role", "lease_id", "session_id"):
            if receipt.get(key) != record.get(key):
                raise OpenCodeAdapterError(
                    "receipt_binding_mismatch",
                    f"receipt {key} does not match the launcher-observed run",
                    category="SECURITY_INCIDENT",
                )
        if receipt.get("head_sha") not in (None, record.get("head_sha")):
            raise OpenCodeAdapterError(
                "receipt_binding_mismatch",
                "receipt head SHA does not match the launcher-observed run",
                category="SECURITY_INCIDENT",
            )
        digest = receipt.get("receipt_sha256")
        if digest is not None:
            body = {key: value for key, value in receipt.items() if key != "receipt_sha256"}
            if digest != _sha256(body):
                raise OpenCodeAdapterError(
                    "receipt_digest_mismatch",
                    "receipt digest does not match its contents",
                    category="SECURITY_INCIDENT",
                )
        observed = self._observed.get(run_id)
        if observed is None and receipt.get("outcome") == "completed":
            raise OpenCodeAdapterError(
                "unverified_completion",
                "no launcher observation exists for this run",
                category="RUN_PROTOCOL_ERROR",
            )
        if observed is not None and (
            receipt.get("observed_state") != observed.get("state")
            or _sha256([receipt.get("tool_calls") or [], receipt.get("child_sessions") or []])
            != _sha256([observed.get("tool_calls") or [], observed.get("child_sessions") or []])
        ):
            raise OpenCodeAdapterError(
                "receipt_observation_mismatch",
                "receipt observation does not match the last launcher observation",
                category="SECURITY_INCIDENT",
            )
        if receipt.get("outcome") == "completed" and observed is not None and observed.get("state") != "completed":
            raise OpenCodeAdapterError(
                "unverified_completion",
                f"launcher observed {observed.get('state')}, not completed",
                category="RUN_PROTOCOL_ERROR",
            )
        return {
            "accepted": True,
            "trusted": False,
            "claim": True,
            "controller_validation_required": True,
            "run_id": run_id,
            "session_id": receipt["session_id"],
            "receipt_sha256": receipt.get("receipt_sha256") or _sha256(receipt),
        }

    def submit_review_receipt(self, receipt: Mapping[str, Any]) -> dict[str, Any]:
        """Always refuse reviewer receipts until an authenticated boundary exists."""
        self._validate_receipt(receipt)
        raise OpenCodeAdapterError(
            "unsupported_reviewer_provenance",
            "independent review cannot be established from an OpenCode role configuration or local session",
            category="SECURITY_INCIDENT",
        )

    def submit_worker_receipt(
        self,
        controller: Any,
        receipt: Mapping[str, Any],
        *,
        expected_revision: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Validate a completed implementer receipt, then request controller verification."""
        self.submit_result(receipt)
        if receipt.get("role") != ROLE_IMPLEMENTER:
            raise OpenCodeAdapterError(
                "unsupported_receipt_role",
                "only implementer receipts can request milestone verification",
                category="SECURITY_INCIDENT",
            )
        if receipt.get("outcome") != "completed":
            raise OpenCodeAdapterError(
                "incomplete_run",
                "only a completed launcher-observed run can request verification",
                category="RUN_PROTOCOL_ERROR",
                retryable=True,
            )
        state = controller.request_milestone_verification(
            receipt["feature_id"],
            receipt["milestone_id"],
            lease_id=receipt["lease_id"],
            head_sha=receipt["head_sha"],
            summary=receipt.get("summary") or "OpenCode implementer run completed",
            expected_revision=expected_revision,
            idempotency_key=idempotency_key,
        )
        return {
            "controller_state": state,
            "receipt_sha256": receipt.get("receipt_sha256"),
            "worker_claim_trusted": False,
        }


def assert_distinct_reviewer(
    *,
    author_id: str | None,
    reviewer_id: str | None,
    author_session_id: str | None = None,
    reviewer_session_id: str | None = None,
) -> None:
    """Reject self-review and the same native session before any controller write."""
    if author_id and reviewer_id and author_id.strip().lower() == reviewer_id.strip().lower():
        raise OpenCodeAdapterError(
            "self_review_rejected",
            "reviewer must differ from the implementer",
            category="SECURITY_INCIDENT",
        )
    if author_session_id and reviewer_session_id and author_session_id == reviewer_session_id:
        raise OpenCodeAdapterError(
            "self_review_rejected",
            "reviewer session must differ from the implementer session",
            category="SECURITY_INCIDENT",
        )


def normalize_run_events(
    output: str,
    *,
    expected_session_id: str | None = None,
) -> dict[str, Any]:
    """Normalize ``opencode run --format json`` events into observed facts.

    Malformed lines fail closed. Assistant text is never treated as evidence;
    only native tool state and session identifiers are returned.
    """
    events: list[dict[str, Any]] = []
    for line in output.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            return {"ok": False, "diagnostic": "malformed_event_stream"}
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            return {"ok": False, "diagnostic": "malformed_event_stream"}
        events.append(event)
    session_ids = sorted({
        event.get("sessionID") for event in events
        if isinstance(event.get("sessionID"), str) and event.get("sessionID")
    })
    if expected_session_id is not None and session_ids != [expected_session_id]:
        return {"ok": False, "diagnostic": "unexpected_session_identity"}
    tools: list[dict[str, Any]] = []
    aborted = False
    failed = False
    for event in events:
        if event.get("type") == "error":
            failed = True
        part = event.get("part")
        if not isinstance(part, dict):
            continue
        if part.get("type") != "tool" and event.get("type") != "tool_use":
            continue
        state = part.get("state") if isinstance(part.get("state"), dict) else {}
        metadata = state.get("metadata") if isinstance(state.get("metadata"), dict) else {}
        tool = {
            "tool": part.get("tool"),
            "status": state.get("status"),
            "session_id": event.get("sessionID"),
            "parent_session_id": metadata.get("parentSessionId"),
            "child_session_id": metadata.get("sessionId"),
        }
        tools.append(tool)
        if state.get("status") == "error":
            failed = True
            if "abort" in str(state.get("error", "")).lower():
                aborted = True
    return {
        "ok": not failed,
        "session_ids": session_ids,
        "tool_calls": tools,
        "child_sessions": [
            {"parent_session_id": tool["parent_session_id"], "child_session_id": tool["child_session_id"]}
            for tool in tools
            if isinstance(tool.get("child_session_id"), str)
        ],
        "aborted": aborted,
        "failed": failed,
        "event_count": len(events),
    }


def probe_live_capabilities(
    *,
    project_dir: str | Path,
    prompt: str,
    executable: str | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float = 180.0,
) -> dict[str, Any]:
    """Run one bounded ``opencode run --format json`` and return observed facts."""
    path = executable or shutil.which("opencode")
    if not path:
        raise OpenCodeAdapterError("opencode_not_found", "opencode executable is not on PATH", category="CONFIG_ERROR")
    version = probe_version(path, env=env)
    if not version["supported"]:
        raise OpenCodeAdapterError(
            "unsupported_version",
            f"tested version is {TESTED_VERSION}; observed {version['version'] or 'unknown'}",
            category="CONFIG_ERROR",
        )
    try:
        proc = subprocess.run(
            [path, "run", "--pure", "--format", "json", "--dir", str(Path(project_dir).resolve()), prompt],
            cwd=Path(project_dir).resolve(),
            env=dict(env) if env is not None else None,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise OpenCodeAdapterError(
            "probe_execution_failed",
            f"opencode run failed: {type(exc).__name__}",
            category="INFRA_WAIT",
            retryable=True,
        ) from exc
    normalized = normalize_run_events(proc.stdout)
    normalized.update({
        "version": version["version"],
        "exit_code": proc.returncode,
        "ok": bool(normalized.get("ok")) and proc.returncode == 0,
    })
    return normalized

def opencode_cli_main(argv: list[str] | None = None) -> int:
    """``apipe opencode`` capabilities/config/version command surface."""
    import argparse

    parser = argparse.ArgumentParser(prog="apipe opencode", description="inspect and configure the OpenCode adapter")
    sub = parser.add_subparsers(dest="opencode_command", required=True)

    p_caps = sub.add_parser("capabilities", help="report version, operations, and unsupported claims")
    p_caps.add_argument("--project", default=".", type=Path)
    p_caps.add_argument("--json", action="store_true", dest="as_json")

    p_config = sub.add_parser("config", help="print or write the role configuration")
    p_config.add_argument("--project", default=".", type=Path)
    p_config.add_argument("--model", default=None)
    p_config.add_argument("--write", action="store_true", help="write opencode.json into the project")
    p_config.add_argument("--overwrite", action="store_true", help="replace an existing opencode.json")

    sub.add_parser("version", help="read the installed OpenCode version")

    args = parser.parse_args(argv)
    if args.opencode_command == "version":
        print(json.dumps(probe_version(), sort_keys=True))
        return 0
    if args.opencode_command == "capabilities":
        probed = probe_version()
        adapter = OpenCodeAdapter(project_dir=args.project, version=probed["version"])
        payload = adapter.capabilities()
        payload["installed"] = probed
        print(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    if args.opencode_command == "config":
        if not args.write:
            print(json.dumps(project_configuration(model=args.model), indent=2, sort_keys=True))
            return 0
        try:
            result = write_project_configuration(args.project, model=args.model, overwrite=args.overwrite)
        except OpenCodeAdapterError as exc:
            print(json.dumps({"ok": False, **exc.as_dict()}, sort_keys=True))
            return 2
        print(json.dumps({"ok": True, **result}, sort_keys=True))
        return 0
    return 2
