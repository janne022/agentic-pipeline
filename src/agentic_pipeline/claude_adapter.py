"""Claude Code harness adapter over headless ``claude -p --output-format stream-json`` (issue #274).

Same portable contract as ``codex_adapter`` and ``opencode_adapter``: roles from
the manifest, launcher-observed runs, fail-closed observation, and receipts that
are claims for the controller to validate, never authenticated proof.

Headless interface facts relied on (Claude Code CLI reference, not recorded by a
live run here): ``-p``/``--print`` with the prompt, ``--output-format stream-json``
(needs ``--verbose``), ``--session-id <uuid>``, ``--resume <session-id>``,
``--model``, ``--permission-mode``, ``--allowedTools``, ``--disallowedTools`` and
``--append-system-prompt``. Stream events used: ``system``/``init`` with
``session_id``, ``assistant`` messages with ``tool_use`` blocks, and a final
``result`` event (``subtype``, ``is_error``, ``result``, ``permission_denials``).
A read-only run loads nothing the reviewed worker can change (#781): ``--restricted``, user setting sources,
no slash commands, strict MCP, ``--settings`` with the installed station's guard hook, and an environment
without the variables that would turn project files on again. ``_check_argv`` refuses to start without them.

All of it is unverified until ``scripts/probe_claude_adapter_live.py`` is run by
the owner; anything unrecognised resolves to ``unknown``, never completion.
Nothing in this module runs ``claude`` at import or in tests: the transport is
injected and the offline fake lives in ``tests/conformance/claude_fake.py``.
"""
from __future__ import annotations

import hashlib
import json
import os
import queue
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Protocol, Sequence

from . import install_claude
from .agent_roles import RoleError, WRITE_TOOLS, _claude_tool, is_mcp_tool, load_manifest
from .model_routing import RoutingCeilingReached, RoutingError

REVIEWER_ROLE = "qa-judge"
READ_ONLY_PERMISSION_MODE = "dontAsk"
WRITE_PERMISSION_MODE = "acceptEdits"
DENIED_DELEGATION_TOOLS = ("Task", "Agent")
READ_ONLY_DENIED_TOOLS = ("Bash", "Edit", "Write", "NotebookEdit", "MultiEdit") + DENIED_DELEGATION_TOOLS
SETTING_SOURCES = "project,local"  # write roles
# #781: read-only roles. ``--restricted`` needs Claude Code 2.1.248 and ignores user, project and local settings.
MIN_CLAUDE_VERSION = (2, 1, 248)
REVIEWER_SETTING_SOURCES = "user"
REVIEWER_FLAGS = ("--restricted", "--disable-slash-commands", "--strict-mcp-config")
REVIEWER_ENV = {"CLAUDE_CODE_DISABLE_CLAUDE_MDS": "1", "CLAUDE_CODE_DISABLE_AUTO_MEMORY": "1"}  # g0:allow:secrets #781 variable names
# Inherited variables that load project files again, switch hooks or the guard off, or make the guard hook's
# interpreter or shell read code by a path the worktree can answer.
REVIEWER_REMOVED_ENV = (
    "CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD", "CLAUDE_CODE_SIMPLE", "CLAUDE_CODE_SAFE_MODE",  # g0:allow:secrets #781 variable names
    "PIPELINE_GUARD_DISABLE", "PYTHONPATH", "PYTHONHOME", "BASH_ENV", "ENV")  # g0:allow:secrets #781 variable names
DEFAULT_MAX_TURNS = 50
DEFAULT_TIMEOUT_SECONDS = 3600.0

MAX_EVENTS_PER_OBSERVE = 500
EOF_WAIT_SECONDS = 2.0  # how long observe waits for a reader to reach EOF once the process has exited
MAX_TOOL_CALLS = 200
MAX_FILES_TOUCHED = 100
MAX_EXCERPT_CHARS = 2000
MAX_REPORT_CHARS = 64 * 1024  # #745: a reviewer's final report is kept whole up to here, never cut
MAX_LINE_BYTES = 1 << 20
MAX_QUEUED_EVENTS = 10000

_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
_SESSION_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_RECEIPT_OUTCOMES = frozenset({"completed", "failed", "cancelled", "interrupted", "blocked"})
_TERMINAL_STATES = frozenset({"completed", "failed", "interrupted", "missing"})
_FILE_TOOLS = frozenset(WRITE_TOOLS)


class ClaudeAdapterError(RuntimeError):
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


def _bounded(text: Any, limit: int = MAX_EXCERPT_CHARS) -> str:
    return text[:limit] if isinstance(text, str) else ""


# --- transport ---

class ClaudeTransport(Protocol):
    """One headless ``claude`` process per run, with a process group of its own."""

    def launch(self, argv: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None) -> None:
        """Start the process in ``cwd``; raise ``ClaudeAdapterError`` on failure.

        ``env`` is the whole environment of a read-only run (#781) and is passed only for one; without it the
        process inherits the caller's."""

    def drain(self, limit: int) -> list[dict[str, Any]]:
        """Return at most ``limit`` parsed stream events; a bad line is ``{"type": "_malformed"}``."""

    def returncode(self) -> int | None:
        """Exit status, ``None`` while running (negative means killed by that signal)."""

    def terminate_group(self) -> bool:
        """Terminate the whole process group; True when no member is known to remain."""


def _parse_event(raw: bytes) -> dict[str, Any]:
    """One stream-json line as an event; anything unreadable is ``{"type": "_malformed"}``."""
    try:
        if len(raw) > MAX_LINE_BYTES:
            raise ValueError("line too long")
        event = json.loads(raw)
        if not isinstance(event, dict):
            raise ValueError("not an object")
    except ValueError:
        return {"type": "_malformed"}
    return event


class _EventQueue:
    """Events from a reader thread, bounded, drained by the adapter."""

    def __init__(self) -> None:
        self._events: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=MAX_QUEUED_EVENTS)
        self.dropped = 0
        self.eof = threading.Event()  # set by the reader when it has read the stream to its end

    def put(self, event: dict[str, Any]) -> None:
        try:
            self._events.put_nowait(event)
        except queue.Full:
            self.dropped += 1

    def drain(self, limit: int) -> list[dict[str, Any]]:
        events: list[dict[str, Any]] = []
        while len(events) < limit:
            try:
                events.append(self._events.get_nowait())
            except queue.Empty:
                break
        return events


class SubprocessTransport:
    """Real transport: ``claude`` in its own process group, stdout read by one thread.

    By default it also starts a session of its own. ``own_session=False`` keeps the caller's session, with a
    process group of its own: the process supervisor then does not see it as a stray root, because it only
    attributes children that left the controller's session (#666). Reviewers run this way.
    """

    def __init__(self, *, own_session: bool = True) -> None:
        self._process: subprocess.Popen[bytes] | None = None
        self._queue = _EventQueue()
        self._own_session = own_session

    @property
    def dropped(self) -> int:
        return self._queue.dropped

    def launch(self, argv: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None) -> None:
        if self._process is not None:
            raise ClaudeAdapterError("transport_reused", "one transport serves one process")
        try:
            posix = os.name == "posix"
            flags = 0 if posix else getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)  # g0:allow:secrets #274 flag name, not a secret
            self._process = subprocess.Popen(
                list(argv), cwd=cwd, env=None if env is None else dict(env), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, start_new_session=posix and self._own_session, creationflags=flags,
                process_group=0 if posix and not self._own_session else None)
        except OSError as exc:
            raise ClaudeAdapterError("claude_start_failed", f"could not start claude: {type(exc).__name__}",
                                     category="INFRA_WAIT", retryable=True) from exc
        process = self._process

        def read_lines() -> None:
            assert process.stdout is not None
            try:
                for raw in iter(lambda: process.stdout.readline(MAX_LINE_BYTES + 1), b""):
                    self._queue.put(_parse_event(raw))
            finally:
                self._queue.eof.set()

        threading.Thread(target=read_lines, daemon=True).start()

    def wait_eof(self, timeout: float) -> bool:
        """Wait, bounded, until the reader has read the stream to its end (the process has exited)."""
        return self._queue.eof.wait(timeout)

    def drain(self, limit: int) -> list[dict[str, Any]]:
        return self._queue.drain(limit)

    def returncode(self) -> int | None:
        return None if self._process is None else self._process.poll()

    @property
    def pid(self) -> int | None:
        return None if self._process is None else self._process.pid

    def terminate_group(self) -> bool:
        process = self._process
        if process is None:
            return True
        if os.name == "posix":
            for sig in (signal.SIGTERM, signal.SIGKILL):
                try:
                    os.killpg(process.pid, sig)
                except ProcessLookupError:
                    break
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    continue
                if sig == signal.SIGTERM:
                    # The leader is gone; sweep any stragglers still in the group.
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                break
            return process.poll() is not None
        subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"], check=False,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return process.poll() is not None


class SupervisedTransport:
    """``claude`` started through the controller's process supervisor, under a milestone lease (#666).

    ``spawn(feature_id=, milestone_id=, lease_id=, argv=, cwd=, stdout_path=)`` starts the process and returns a
    handle with ``pid`` and ``exit_status()`` (``None`` while running). The controller records the process for the
    lease and keeps it a zombie until the lease is released, so the exit status can still be read. The worker writes
    its stream-json to a regular file that one thread tails, so an unread pipe can never stall it and no pipe
    descriptor stays open in a daemon the worker leaves behind.

    The transport cannot stop the process: signalling is the supervisor's, done by the controller when the lease is
    released (checkpoint, verification request, expiry), and only then is the tree verified ended.
    """

    POLL_SECONDS = 0.05

    def __init__(self, spawn: Callable[..., Any], stream_dir: Path) -> None:
        self._spawn = spawn
        self._stream_dir = Path(stream_dir)
        self._queue = _EventQueue()
        self._handle: Any = None
        self._owner: dict[str, Any] = {}

    def bind(self, **owner: Any) -> None:
        self._owner = owner

    def launch(self, argv: Sequence[str], cwd: Path) -> None:
        if self._handle is not None:
            raise ClaudeAdapterError("transport_reused", "one transport serves one process")
        owner = self._owner
        if not all(isinstance(owner.get(k), str) and owner[k] for k in ("feature_id", "milestone_id", "lease_id")):
            raise ClaudeAdapterError("lease_required", "a supervised worker needs its feature, milestone and lease",
                                     category="CONFIG_ERROR")
        stem = re.sub(r"[^A-Za-z0-9_.-]", "_", str(owner.get("run_id") or "run"))
        path = self._stream_dir / f"{stem}-{uuid.uuid4().hex[:8]}.jsonl"
        try:
            if owner.get("on_stream"):  # #826: recorded durably before the worker exists, or it is not started
                owner["on_stream"](path)
            self._handle = self._spawn(feature_id=owner["feature_id"], milestone_id=owner["milestone_id"],
                                       lease_id=owner["lease_id"], argv=list(argv), cwd=cwd, stdout_path=path)
        except ClaudeAdapterError:
            raise
        except Exception as exc:  # noqa: BLE001 - a refusal by the controller or supervisor, or an OS error
            raise ClaudeAdapterError("claude_start_failed",
                                     f"could not start claude under supervision: {getattr(exc, 'code', type(exc).__name__)}: {exc}",
                                     category="INFRA_WAIT") from exc
        threading.Thread(target=self._tail, args=(path,), daemon=True).start()

    def _tail(self, path: Path) -> None:
        handle, buf, skipping = self._handle, b"", False
        try:
            self._tail_stream(path, handle, buf, skipping)
        finally:
            self._queue.eof.set()

    def wait_eof(self, timeout: float) -> bool:
        """Wait, bounded, until the tail has read the file to its end after the exit."""
        return self._queue.eof.wait(timeout)

    def _tail_stream(self, path: Path, handle: Any, buf: bytes, skipping: bool) -> None:
        with path.open("rb") as stream:
            while True:
                exited = handle.exit_status() is not None  # asked first: what was written before the exit is then in the file
                chunk = stream.read()
                if not chunk:
                    if exited:
                        if buf and not skipping:
                            self._queue.put(_parse_event(buf))  # a last line without its newline
                        return
                    time.sleep(self.POLL_SECONDS)
                    continue
                buf += chunk
                while (end := buf.find(b"\n")) >= 0:
                    line, buf = buf[:end + 1], buf[end + 1:]
                    if skipping:
                        skipping = False  # the end of a line that was too long
                    else:
                        self._queue.put(_parse_event(line))
                if len(buf) > MAX_LINE_BYTES:
                    self._queue.put({"type": "_malformed"})
                    buf, skipping = b"", True

    def drain(self, limit: int) -> list[dict[str, Any]]:
        return self._queue.drain(limit)

    def returncode(self) -> int | None:
        return None if self._handle is None else self._handle.exit_status()

    @property
    def pid(self) -> int | None:
        return None if self._handle is None else self._handle.pid

    def terminate_group(self) -> bool:
        return False  # not ours to signal: the controller stops and verifies the tree when it releases the lease


class RoleTransport:
    """The transport the belt gives each run: a write role runs under its lease, a read-only role does not (#666).

    A reviewer holds no lease and no worktree hold, so it starts as a plain child of the belt, in the belt's session
    with a process group of its own. A write role needs ``spawn``; without one it is refused, never started unsupervised.
    """

    def __init__(self, spawn: Callable[..., Any] | None, stream_dir: Path) -> None:
        self._spawn, self._stream_dir = spawn, Path(stream_dir)
        self._inner: Any = None

    def bind(self, *, access: str, **owner: Any) -> None:
        if access == "read-only":
            self._inner = SubprocessTransport(own_session=False)
        elif self._spawn is None:
            raise ClaudeAdapterError("process_supervision_unavailable",
                                     "a write role needs the process supervisor and none was given",
                                     category="CONFIG_ERROR")
        else:
            self._inner = SupervisedTransport(self._spawn, self._stream_dir)
            self._inner.bind(**owner)

    def _need(self) -> Any:
        if self._inner is None:
            raise ClaudeAdapterError("transport_unbound", "the run's role was not bound before launch",
                                     category="CONFIG_ERROR")
        return self._inner

    def launch(self, argv: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None) -> None:
        if env is None:
            self._need().launch(argv, cwd)
        else:  # only a read-only run has one; a supervised transport takes none and fails here
            self._need().launch(argv, cwd, env=env)

    def drain(self, limit: int) -> list[dict[str, Any]]:
        return self._need().drain(limit)

    def wait_eof(self, timeout: float) -> bool:
        return self._need().wait_eof(timeout)

    def returncode(self) -> int | None:
        return self._need().returncode()

    @property
    def pid(self) -> int | None:
        return getattr(self._inner, "pid", None)

    def terminate_group(self) -> bool:
        return self._need().terminate_group()


class DetachedTransport:
    """Stands in for the process of a run started by an earlier adapter instance: no events, no
    exit status read back (reported as killed, never as success), nothing to terminate."""

    pid = None

    def launch(self, argv: Sequence[str], cwd: Path, env: Mapping[str, str] | None = None) -> None:
        raise ClaudeAdapterError("transport_detached", "a detached run has no process to launch")

    def drain(self, limit: int) -> list[dict[str, Any]]:
        return []

    def returncode(self) -> int | None:
        return -1

    def terminate_group(self) -> bool:
        return True


class EndedTransport(DetachedTransport):
    """#826: stands in for a worker an earlier process started and that has provably ended: its events were read
    from its stream file, and there is no exit status."""

    def returncode(self) -> int | None:
        return None


def read_recorded_stream(path: Path, session_id: str) -> list[dict[str, Any]] | None:
    """#826: the events of a stream file that holds the complete run of ``session_id``, else None.

    Complete: every line ends and parses, there is an ``init`` event, every ``init`` and ``result`` event names
    this session, and the last event is a ``result``."""
    events: list[dict[str, Any]] = []
    try:
        with Path(path).open("rb") as stream:
            for raw in iter(lambda: stream.readline(MAX_LINE_BYTES + 1), b""):
                event = _parse_event(raw) if raw.endswith(b"\n") else {"type": "_malformed"}
                if event.get("type") == "_malformed":
                    return None
                events.append(event)
    except OSError:
        return None
    bound = [e for e in events if e.get("type") == "result" or (e.get("type"), e.get("subtype")) == ("system", "init")]
    if (not events or events[-1].get("type") != "result" or not any(e.get("type") == "system" for e in bound)
            or any(e.get("session_id") != session_id for e in bound)):
        return None
    return events


# --- roles ---

def role_configuration(role: str) -> dict[str, Any]:
    """Native settings for one manifest role. Unknown roles are refused."""
    try:
        roles = load_manifest()
    except RoleError as exc:
        raise ClaudeAdapterError("manifest_unreadable", str(exc), category="CONFIG_ERROR") from exc
    if role not in roles:
        raise ClaudeAdapterError("unsupported_role", f"role must be one of {sorted(roles)}",
                                 category="CONFIG_ERROR")
    entry = roles[role]
    return {
        "name": role, "access": entry["access"], "tools": [_claude_tool(t) for t in entry["tools"]],
        "builtin_tools": [t for t in entry["tools"] if not is_mcp_tool(t)],
        "claude_model": entry["claude_model"],
        "instructions": (f"agentic-pipeline role {role}:{entry['purpose']} Work only inside the assigned "
                         f"worktree." + (" Read-only: make no edits." if entry["access"] == "read-only" else "")),
    }


class ClaudeAdapter:
    """Role-scoped headless Claude Code runs with launcher-observed receipts."""

    def __init__(self, *, project_dir: str | Path, transport_factory: Callable[[], ClaudeTransport],
                 version: str | None = None, executable: str | None = None, router: Any = None,
                 read_only_permission_mode: str = READ_ONLY_PERMISSION_MODE,
                 max_turns: int = DEFAULT_MAX_TURNS, timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
                 mcp_config: str | Path | None = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.project_dir = Path(project_dir).resolve()
        self.transport_factory = transport_factory
        self.version = version
        self.executable = executable
        self.router = router
        self.read_only_permission_mode = read_only_permission_mode
        self.max_turns = max_turns
        self.timeout_seconds = timeout_seconds
        self.mcp_config = str(mcp_config) if mcp_config is not None else None
        self._clock = clock
        self._runs: dict[str, dict[str, Any]] = {}
        self._observed: dict[str, dict[str, Any]] = {}

    # --- capabilities ---

    def capabilities(self, *, verified: Iterable[str] | None = None) -> dict[str, Any]:
        if verified:
            raise ClaudeAdapterError("unverified_capability_claim",
                                     "capability verification requires a recorded live probe",
                                     category="CONFIG_ERROR")
        operations = {
            "capabilities": "implemented", "start": "implemented", "observe": "implemented",
            "cancel": "implemented", "recover": "partial", "submit_result": "implemented",
            "submit_worker_receipt": "implemented", "submit_review_receipt": "unsupported",
        }
        return {
            "harness": "claude", "version": self.version, "operations": operations, "verified": [],
            "unverified": sorted(n for n, s in operations.items() if s != "unsupported"),
            "unsupported": {
                "authenticated_reviewer_provenance": (
                    "A local headless session does not authenticate a separate owner; review receipts are refused."),
                "automatic_crash_replay": "A session id can be resumed with a new prompt; work is not replayed.",
            },
            "unverified_protocol": [
                "stream_json_event_shapes", "session_id_flag", "resume_flag", "permission_mode_plan_read_only",
                "tools_flag_semantics", "disallowed_tools_semantics", "task_vs_agent_tool_name",
                "permission_prompts_flag", "dontask_mode_denies_unlisted_tools", "init_error_event_fields",
                "max_turns_flag", "setting_sources_flag", "result_error_subtypes", "process_group_termination_with_claude",
            ],
            "constraints": {
                "transport": "headless claude -p over stdout stream-json; stdin closed; no network listener",
                "role_isolation": "tool allowlist and permission mode only; not an authenticated identity boundary",
                "trust_boundary": "receipts are launcher-observed claims for controller validation",
            },
        }

    # --- helpers ---

    def _run(self, run: str | Mapping[str, Any]) -> dict[str, Any]:
        run_id = run.get("run_id") if isinstance(run, Mapping) else run
        if not isinstance(run_id, str) or run_id not in self._runs:
            raise ClaudeAdapterError("unknown_run", "run was not started by this adapter instance")
        return self._runs[run_id]

    def _route(self, task: Mapping[str, Any], role: str) -> dict[str, Any] | None:
        """Resolve the model before any process starts; refuse, never fall back."""
        if self.router is None:
            return None
        stage = "review" if role == REVIEWER_ROLE else "implement"
        try:
            return self.router.route(stage, role, task.get("routing_override"))
        except RoutingCeilingReached as exc:
            raise ClaudeAdapterError(exc.code, str(exc), category="CHECKPOINT") from exc
        except RoutingError as exc:
            raise ClaudeAdapterError(exc.code, str(exc), category="CONFIG_ERROR") from exc
        except Exception as exc:
            raise ClaudeAdapterError(
                "routing_failed", f"router raised {type(exc).__name__}", category="CONFIG_ERROR",
            ) from exc

    # --- the read-only session (#781) ---

    def _of_worktree(self, path: str | Path) -> bool:
        """Whether the path, as written or with links resolved, is in the worktree."""
        path = Path(path)
        return any(p.is_relative_to(self.project_dir) for p in (Path(os.path.abspath(path)), path.resolve()))

    def reviewer_settings(self) -> str:
        """``--settings`` of a read-only run: the guard hook as ``apipe install claude`` renders it.

        The hook runs the station's code, so a station inside the worktree is refused: the worker could change it.
        """
        station = [Path(__file__), install_claude.running_checkout() if install_claude.install_mode() == "checkout"
                   else install_claude.release_exe()]
        inside = [str(p) for p in station if p is None or self._of_worktree(p)]
        if inside:
            raise self._unsafe(f"the station's guard must be outside the worktree {self.project_dir}; inside it: "
                               f"{', '.join(inside)}")
        return json.dumps({"hooks": {"PreToolUse": [install_claude.hook_entry()]}}, sort_keys=True)

    def reviewer_env(self) -> dict[str, str]:
        """The environment of a read-only run: the caller's, without what would load project files."""
        env = {k: v for k, v in os.environ.items() if k not in REVIEWER_REMOVED_ENV}
        env.update(REVIEWER_ENV)
        # a relative entry is looked up from the child's working directory, which is the worktree
        env["PATH"] = os.pathsep.join(p for p in env.get("PATH", "").split(os.pathsep)
                                      if os.path.isabs(p) and not self._of_worktree(p))
        if install_claude.install_mode() == "checkout":  # the hook command reads its checkout from this
            env[install_claude.HOME_VAR] = str(install_claude.running_checkout())
        return env

    @staticmethod
    def _unsafe(diagnostic: str) -> ClaudeAdapterError:
        return ClaudeAdapterError("unsafe_reviewer_permissions", diagnostic, category="SECURITY_INCIDENT")

    def command(self, definition: Mapping[str, Any], prompt: str, session_id: str, *, resume: bool,
                model: str | None) -> list[str]:
        """Build argv. Read-only roles get a restricted tool set (``--tools``), not just pre-approval."""
        exe = self.executable or shutil.which("claude") or "claude"
        read_only = definition["access"] == "read-only"
        if read_only:
            builtin = [t for t in definition["builtin_tools"] if t not in READ_ONLY_DENIED_TOOLS]
            mode, available, allowed = self.read_only_permission_mode, builtin, builtin
            denied = READ_ONLY_DENIED_TOOLS
        else:
            mode, available, allowed = WRITE_PERMISSION_MODE, definition["builtin_tools"], definition["tools"]
            denied = DENIED_DELEGATION_TOOLS
        argv = [exe, "-p", "--output-format", "stream-json", "--verbose",
                "--resume" if resume else "--session-id", session_id,
                "--permission-mode", mode, "--permission-prompts", "none",
                "--tools", ",".join(available), "--allowedTools", ",".join(allowed),
                "--disallowedTools", ",".join(denied),
                "--max-turns", str(self.max_turns),
                "--setting-sources", REVIEWER_SETTING_SOURCES if read_only else SETTING_SOURCES,
                "--strict-mcp-config", "--append-system-prompt", definition["instructions"]]
        if read_only:  # #781; no --mcp-config either, whatever the adapter was given
            argv += ["--restricted", "--disable-slash-commands", "--settings", self.reviewer_settings()]
        elif self.mcp_config:
            argv += ["--mcp-config", self.mcp_config]
        if not read_only and definition.get("name"):
            # The session is then a worker for the guard's main-thread fence (#683); a missing
            # .claude/agents/<role>.md is claude's concern at launch, not the argv's.
            argv += ["--agent", definition["name"]]
        if model:
            argv += ["--model", model]
        return argv + ["--", prompt]

    def _check_argv(self, definition: Mapping[str, Any], argv: Sequence[str],
                    env: Mapping[str, str] | None) -> None:
        """Refuse before spawning when a read-only role's command line or environment is not restricted."""
        if definition["access"] != "read-only":
            return
        head = list(argv[:argv.index("--")] if "--" in argv else argv)  # what follows is the prompt

        def flag(name: str) -> str:
            return head[head.index(name) + 1] if head.count(name) == 1 and head[-1] != name else ""

        exe = head[0] if head else ""
        if os.path.dirname(exe) and (not os.path.isabs(exe) or self._of_worktree(exe)):
            raise self._unsafe(f"the claude executable {exe!r} is not an absolute path outside the worktree")
        missing = [name for name in REVIEWER_FLAGS if name not in head]
        if flag("--setting-sources") != REVIEWER_SETTING_SOURCES:
            missing.append(f"--setting-sources {REVIEWER_SETTING_SOURCES}")
        if flag("--settings") != self.reviewer_settings():
            missing.append("--settings with the station's guard hook")
        missing += [f"{k}={v}" for k, v in REVIEWER_ENV.items() if (env or {}).get(k) != v]
        missing += [f"an environment without {k}" for k in REVIEWER_REMOVED_ENV if env is None or k in env]
        if missing or "--mcp-config" in head:
            raise self._unsafe(f"a read-only role needs {', '.join(missing) or 'no --mcp-config'}")

        tools = set(flag("--tools").split(",")) - {""}
        bad = (flag("--permission-mode") != READ_ONLY_PERMISSION_MODE or flag("--permission-prompts") != "none"
               or not tools or tools & set(READ_ONLY_DENIED_TOOLS) or any(t.startswith("mcp__") for t in tools)
               or not set(READ_ONLY_DENIED_TOOLS) <= set(flag("--disallowedTools").split(",")))
        if bad:
            raise self._unsafe("read-only roles need --tools without shell/write tools, dontAsk mode, "
                               "no prompts and a deny list")

    def _launch(self, record: dict[str, Any], prompt: str, *, resume: bool) -> None:
        definition = record["definition"]
        model = (record.get("routing") or {}).get("resolved_model")
        if model is None and definition["claude_model"] != "inherit":
            model = definition["claude_model"]
        argv = self.command(definition, prompt, record["session_id"], resume=resume, model=model)
        env = self.reviewer_env() if definition["access"] == "read-only" else None
        self._check_argv(definition, argv, env)  # what is launched, on a start and on a resume
        transport = self.transport_factory()
        bind = getattr(transport, "bind", None)
        if callable(bind):  # a transport that must know who it runs for (the belt's: lease, role access)
            note = record.get("on_stream")
            extra = {"on_stream": lambda path: note(record["session_id"], str(path))} if note else {}
            bind(access=definition["access"], run_id=record["run_id"], feature_id=record["feature_id"],
                 milestone_id=record["milestone_id"], lease_id=record["lease_id"], **extra)
        if env is None:
            transport.launch(argv, self.project_dir)
        else:
            transport.launch(argv, self.project_dir, env=env)
        record["transport"] = transport
        record["launches"] += 1
        record["result"] = None
        record["cancel_requested"] = False
        record["launched_at"] = self._clock()

    # --- operations ---

    def start(self, task: Mapping[str, Any], role: str, context: str, ownership: Mapping[str, Any]) -> dict[str, Any]:
        definition = role_configuration(role)
        if not self.project_dir.is_dir():
            raise ClaudeAdapterError("worktree_missing", f"worktree does not exist: {self.project_dir}",
                                     category="CONFIG_ERROR")
        if not isinstance(context, str) or not context.strip():
            raise ClaudeAdapterError("empty_context", "context must be a nonempty prompt", category="CONFIG_ERROR")
        if not isinstance(task, Mapping):
            raise ClaudeAdapterError("invalid_task", "task must be a mapping", category="CONFIG_ERROR")
        for key in ("feature_id", "milestone_id"):
            if not isinstance(task.get(key), str) or not task[key]:
                raise ClaudeAdapterError("invalid_task", f"task.{key} must be a nonempty string",
                                         category="CONFIG_ERROR")
        if not isinstance(ownership, Mapping):
            raise ClaudeAdapterError("invalid_ownership", "ownership must be a mapping", category="CONFIG_ERROR")
        for key in ("run_id", "lease_id"):
            if not isinstance(ownership.get(key), str) or not ownership[key].strip():
                raise ClaudeAdapterError("invalid_ownership", f"ownership.{key} must be a nonempty string",
                                         category="CONFIG_ERROR")
        worktree = ownership.get("worktree")
        if worktree is not None and Path(str(worktree)).resolve() != self.project_dir:
            raise ClaudeAdapterError("worktree_mismatch", "ownership.worktree is not the adapter's worktree",
                                     category="SECURITY_INCIDENT")
        run_id, lease_id = ownership["run_id"].strip(), ownership["lease_id"].strip()
        if run_id in self._runs:
            raise ClaudeAdapterError("duplicate_run", f"run {run_id} was already started")
        head_sha = ownership.get("head_sha")
        if head_sha is not None and (not isinstance(head_sha, str) or not _SHA_RE.fullmatch(head_sha)):
            raise ClaudeAdapterError("invalid_head_sha", "ownership.head_sha must be a full lowercase SHA",
                                     category="CONFIG_ERROR")
        routing = self._route(task, role)
        record: dict[str, Any] = {
            "harness": "claude", "version": self.version,
            "feature_id": task["feature_id"], "milestone_id": task["milestone_id"], "role": role,
            "run_id": run_id, "lease_id": lease_id, "generation": ownership.get("generation"),
            "head_sha": head_sha, "worker_id": ownership.get("worker_id"),
            "session_id": str(uuid.uuid4()), "project_dir": str(self.project_dir),
            "started_at": time.time(), "authenticated": False,
            "definition": definition, "launches": 0, "transport": None, "result": None,
            "cancel_requested": False, "init_errors": [], "timed_out": False, "launched_at": 0.0, "init_session_id": None, "session_mismatch": False, "tool_calls": [], "files_touched": [],
            "denied_requests": [], "excerpt": "", "malformed": 0, "events_seen": 0, "change_request": None,
        }
        if routing is not None:
            record["routing"] = routing
        if callable(ownership.get("on_stream")):
            record["on_stream"] = ownership["on_stream"]
        self._launch(record, context, resume=False)
        self._runs[run_id] = record
        return self._public(record)

    def knows(self, run_id: str) -> bool:
        return run_id in self._runs

    def process_id(self, run: str | Mapping[str, Any]) -> int | None:
        """Pid of the run's launched process when its transport exposes one."""
        pid = getattr(self._run(run)["transport"], "pid", None)
        return pid if type(pid) is int and pid > 0 else None

    def take_over(self, stored: Mapping[str, Any], events: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
        """#826: ``adopt`` a run whose process provably ended, with the events of its stream file."""
        self.adopt(stored)
        record = self._runs[stored["run_id"]]
        record["transport"] = EndedTransport()
        for event in events:
            self._ingest(record, event)
        return self._public(record)

    def adopt(self, stored: Mapping[str, Any]) -> dict[str, Any]:
        """Re-register a run an earlier process started (from its persisted record) with a detached
        transport, so ``observe``/``recover`` work on it. Starts no process."""
        run_id = stored.get("run_id")
        if not isinstance(run_id, str) or not run_id or run_id in self._runs:
            raise ClaudeAdapterError("invalid_run", "adopt needs a run id this adapter does not know")
        if not isinstance(stored.get("session_id"), str) or str(stored.get("project_dir")) != str(self.project_dir):
            raise ClaudeAdapterError("invalid_run", "stored run has no session id or belongs to another worktree",
                                     category="SECURITY_INCIDENT")
        record: dict[str, Any] = {
            "harness": "claude", "version": self.version, "feature_id": stored.get("feature_id"),
            "milestone_id": stored.get("milestone_id"), "role": stored["role"], "run_id": run_id,
            "lease_id": stored.get("lease_id"), "generation": None, "head_sha": None, "worker_id": None,
            "session_id": stored["session_id"], "project_dir": str(self.project_dir),
            "started_at": stored.get("started_at"), "authenticated": False,
            "definition": role_configuration(stored["role"]), "launches": 0, "transport": DetachedTransport(),
            "result": None, "cancel_requested": False, "init_errors": [], "timed_out": False, "launched_at": 0.0,
            "init_session_id": None, "session_mismatch": False, "tool_calls": [], "files_touched": [],
            "denied_requests": [], "excerpt": "", "malformed": 0, "events_seen": 0, "change_request": None,
        }
        self._runs[run_id] = record
        return self._public(record)

    @staticmethod
    def _public(record: Mapping[str, Any]) -> dict[str, Any]:
        hidden = {"definition", "transport", "result", "cancel_requested", "init_errors", "timed_out", "launched_at", "init_session_id", "session_mismatch", "tool_calls",
                  "files_touched", "denied_requests", "excerpt", "malformed", "events_seen", "launches", "change_request", "on_stream"}
        return {k: v for k, v in record.items() if k not in hidden}

    def bind_head(self, run: str | Mapping[str, Any], head_sha: str) -> dict[str, Any]:
        record = self._run(run)
        if not isinstance(head_sha, str) or not _SHA_RE.fullmatch(head_sha):
            raise ClaudeAdapterError("invalid_head_sha", "head_sha must be a full lowercase SHA",
                                     category="CONFIG_ERROR")
        record["head_sha"] = head_sha
        return self._public(record)

    def _ingest(self, record: dict[str, Any], event: Mapping[str, Any]) -> None:
        record["events_seen"] += 1
        kind = event.get("type")
        if kind == "system" and event.get("subtype") == "init":
            sid = event.get("session_id")
            record["init_session_id"] = sid if isinstance(sid, str) else None
            if sid != record["session_id"]:
                record["session_mismatch"] = True
            for key in ("mcp_server_errors", "plugin_errors"):
                if event.get(key):
                    record["init_errors"].append(key)
        elif kind == "assistant":
            message = event.get("message")
            blocks = message.get("content") if isinstance(message, Mapping) else None
            for block in blocks if isinstance(blocks, list) else ():
                if not isinstance(block, Mapping):
                    continue
                if block.get("type") == "text":
                    record["excerpt"] = _bounded(block.get("text"))
                    self._note_change_request(record, block.get("text"))
                elif block.get("type") == "tool_use":
                    if len(record["tool_calls"]) < MAX_TOOL_CALLS:
                        record["tool_calls"].append({
                            "tool": _bounded(block.get("name"), 100), "call_id": _bounded(block.get("id"), 100),
                            "session_id": record["session_id"]})
                    path = (block.get("input") or {}).get("file_path") if isinstance(block.get("input"), Mapping) else None
                    if (block.get("name") in _FILE_TOOLS and isinstance(path, str)
                            and path not in record["files_touched"]
                            and len(record["files_touched"]) < MAX_FILES_TOUCHED):
                        record["files_touched"].append(_bounded(path, 500))
        elif kind == "result":
            errors = event.get("errors")
            for said in (event.get("result"), *(errors if isinstance(errors, list) else ())):
                self._note_change_request(record, said)
            record["result"] = {
                "subtype": _bounded(event.get("subtype"), 100), "is_error": event.get("is_error"),
                "session_id": event.get("session_id"), "text": self._result_text(event),
                "harness_limit": self._harness_limit(event), "usage": self._usage(event),
            }
            record["result"].update(self._report(record["role"], event))
            denials = event.get("permission_denials")
            for denial in denials[:50] if isinstance(denials, list) else ():
                if isinstance(denial, Mapping):
                    record["denied_requests"].append({"tool": _bounded(denial.get("tool_name"), 100)})
        elif kind == "_malformed":
            record["malformed"] += 1

    @staticmethod
    def _note_change_request(record: dict[str, Any], text: Any) -> None:
        """#746: keep the latest text that says REQUEST_CHANGES (any case), whatever way the run ends."""
        at = text.lower().find("request_changes") if isinstance(text, str) else -1
        if at >= 0:
            record["change_request"] = text[max(0, at - MAX_REPORT_CHARS // 2):][:MAX_REPORT_CHARS]

    def change_request(self, run: str) -> str | None:
        """What the run wrote, complete or not, that says REQUEST_CHANGES; ``None`` for none or an unknown run.

        Events still queued are read first: a run that ended badly may have written more than was observed.
        """
        record = self._runs.get(run)
        if record is None:
            return None
        for _ in range(MAX_QUEUED_EVENTS // MAX_EVENTS_PER_OBSERVE + 1):
            events = record["transport"].drain(MAX_EVENTS_PER_OBSERVE)
            if not events:
                break
            for event in events:
                if isinstance(event, Mapping):
                    self._ingest(record, event)
        return record.get("change_request")

    @staticmethod
    def _usage(event: Mapping[str, Any]) -> dict[str, Any]:
        """#670: what the final result event reports; a field the harness did not report is absent, never 0."""

        def num(value: Any, kind: type) -> Any:
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
                return None
            return kind(value)

        usage: dict[str, Any] = {}
        ms = num(event.get("duration_ms"), float)
        if ms is not None:
            usage["wall_time_seconds"] = ms / 1000.0
        for key, name in (("num_turns", "turns"),):
            if (v := num(event.get(key), int)) is not None:
                usage[name] = v
        if (cost := num(event.get("total_cost_usd"), float)) is not None:
            usage["cost_usd"] = cost
        tokens = event.get("usage")
        if isinstance(tokens, Mapping):
            for key, name in (("input_tokens", "input_tokens"), ("output_tokens", "output_tokens"),
                              ("cache_read_input_tokens", "cache_read_tokens"),
                              ("cache_creation_input_tokens", "cache_creation_tokens")):
                if (v := num(tokens.get(key), int)) is not None:
                    usage[name] = v
        models = event.get("modelUsage")
        if isinstance(models, Mapping) and models:
            usage["model"] = _bounded(next(iter(models)), 100)
        return usage

    @staticmethod
    def _harness_limit(event: Mapping[str, Any]) -> str | None:
        """#684: the result text of a usage/rate limit (429, usage_limit_reached, rate_limit_error), else None."""
        if (event.get("api_error_status") == 429
                or event.get("api_error") in ("usage_limit_reached", "rate_limit_error")
                or event.get("api_error_type") == "rate_limit_error"):
            return _bounded(event.get("result")) or "harness usage limit reached"
        return None

    @staticmethod
    def _result_text(event: Mapping[str, Any]) -> str:
        """Success carries ``result``; error subtypes carry ``errors`` instead and ``result`` is never read."""
        if event.get("subtype") == "success" and event.get("is_error") is False:
            return _bounded(event.get("result"))
        errors = event.get("errors")
        return _bounded("; ".join(str(e) for e in errors[:20])) if isinstance(errors, list) else ""

    @staticmethod
    def _report(role: str, event: Mapping[str, Any]) -> dict[str, Any]:
        """#745: the success result's length, and for the reviewer the whole text if it is within the limit.

        The text is never cut: over the limit it is ``None``. Other roles keep only ``text`` (the excerpt).
        """
        if event.get("subtype") != "success" or event.get("is_error") is not False:
            return {"report": None, "report_chars": None}
        text = event.get("result") if isinstance(event.get("result"), str) else ""
        keep = role == REVIEWER_ROLE and len(text) <= MAX_REPORT_CHARS
        return {"report": text if keep else None, "report_chars": len(text)}

    def final_report(self, run: str | Mapping[str, Any]) -> tuple[str | None, int | None]:
        """``(complete report, its length)`` of the run's final success result.

        The report is ``None`` when it is over ``MAX_REPORT_CHARS`` (the length then says so), when the run is
        not the reviewer's, or when no complete report was recorded (no success result, an adopted or older
        record). A caller must not fall back to the excerpt: that is a cut text.
        """
        result = self._run(run)["result"] or {}
        return result.get("report"), result.get("report_chars")

    def observe(self, run: str | Mapping[str, Any]) -> dict[str, Any]:
        """Fold new stream events into the run and report state. Completion needs a clean success result."""
        record = self._run(run)
        transport = record["transport"]
        self._observed.pop(record["run_id"], None)
        for event in transport.drain(MAX_EVENTS_PER_OBSERVE):
            if isinstance(event, Mapping):
                self._ingest(record, event)
        code = transport.returncode()
        if code is not None and record["result"] is None:
            # The race behind "exited 0, no result" (#680): the process exited after the drain above but its reader
            # had not yet queued the last lines. Let the reader reach EOF (bounded), then drain again.
            wait_eof = getattr(transport, "wait_eof", None)
            if wait_eof is not None:
                wait_eof(EOF_WAIT_SECONDS)
            for event in transport.drain(MAX_EVENTS_PER_OBSERVE):
                if isinstance(event, Mapping):
                    self._ingest(record, event)
        result = record["result"]
        if code is None and result is None and not record["timed_out"]:
            reason = None
            if record["init_errors"]:
                reason = "init_errors:" + ",".join(sorted(set(record["init_errors"])))
            elif self._clock() - record["launched_at"] > self.timeout_seconds:
                reason = "wall_clock_timeout"
            if reason:
                record["timed_out"] = True
                record["failure_reason"] = reason
                transport.terminate_group()
                code = transport.returncode()
        if record.get("failure_reason") and result is None:
            state = "failed"
        elif record["session_mismatch"]:
            state = "unknown"
        elif result is not None:
            ok = (result["subtype"] == "success" and result["is_error"] is False
                  and result["session_id"] in (None, record["session_id"]))
            if not ok:
                state = "failed"
            else:
                state = "completed" if code in (None, 0) else "unknown"
        elif code is None:
            state = "running"
        elif record["cancel_requested"] or code < 0:
            state = "interrupted"
        elif code == 0:
            state = "unknown"  # exited cleanly without a result event
        else:
            state = "failed"
        observation = {
            "harness": "claude", "version": record.get("version"), "run_id": record["run_id"],
            "session_id": record["session_id"], "role": record["role"], "state": state,
            "terminal": state in _TERMINAL_STATES, "native_status": result["subtype"] if result else None,
            "exit_status": code, "failure_reason": record.get("failure_reason"), "tool_calls": [dict(c) for c in record["tool_calls"]], "child_sessions": [],
            "denied_requests": [dict(d) for d in record["denied_requests"]],
            "malformed_events": record["malformed"], "authenticated": False,
        }
        if result and result.get("harness_limit"):
            observation["harness_limit"] = result["harness_limit"]
        if result and result.get("usage"):
            observation["usage"] = dict(result["usage"])
        self._observed[record["run_id"]] = observation
        return observation

    def cancel(self, run: str | Mapping[str, Any]) -> dict[str, Any]:
        """Terminate the run's process group and report only what is read back."""
        record = self._run(run)
        record["cancel_requested"] = True
        group_gone = record["transport"].terminate_group()
        observation = self.observe(record)
        state = observation["state"]
        return {
            "run_id": record["run_id"], "session_id": record["session_id"], "requested": True,
            "group_terminated": group_gone, "state": state, "cancelled": state == "interrupted",
            "already_terminal": state in {"completed", "failed"}, "automatic_replay": False,
            "observation": observation,
        }

    def recover(self, run: str | Mapping[str, Any], *, resume_prompt: str | None = None) -> dict[str, Any]:
        """Report native state. With an explicit ``resume_prompt``, resume the persisted session as a
        new turn; this never claims replay of earlier work or that it was preserved."""
        record = self._run(run)
        state = self.observe(record)["state"]
        base = {"run_id": record["run_id"], "session_id": record["session_id"], "state": state,
                "automatic_replay": False, "recovered": False}
        if state == "running":
            return {**base, "supported": True, "reason": "run_still_active",
                    "action": "observe_or_cancel_before_replacement"}
        if state == "completed":
            return {**base, "supported": True, "recovered": True, "reason": "native_terminal_state_observed"}
        if resume_prompt is None:
            return {**base, "supported": True, "reason": "session_persisted_without_terminal_evidence",
                    "action": "manual_resume_required"}
        if not resume_prompt.strip():
            raise ClaudeAdapterError("empty_context", "resume_prompt must be nonempty", category="CONFIG_ERROR")
        self._launch(record, resume_prompt, resume=True)
        return {**base, "supported": True, "state": "running", "resumed": True,
                "reason": "resume_launched_new_turn", "work_preserved_claimed": False}

    def build_receipt(self, run: str | Mapping[str, Any], *, outcome: str, summary: str = "",
                      observed: Mapping[str, Any] | None = None,
                      evidence: Sequence[Mapping[str, Any]] | None = None) -> dict[str, Any]:
        record = self._run(run)
        if outcome not in _RECEIPT_OUTCOMES:
            raise ClaudeAdapterError("invalid_outcome", f"outcome must be one of {sorted(_RECEIPT_OUTCOMES)}",
                                     category="CONFIG_ERROR")
        observation = dict(observed) if observed is not None else self.observe(record)
        body = {
            "kind": "claude_session_receipt", "harness": "claude", "version": record["version"],
            "feature_id": record["feature_id"], "milestone_id": record["milestone_id"],
            "role": record["role"], "run_id": record["run_id"], "lease_id": record["lease_id"],
            "generation": record.get("generation"), "head_sha": record.get("head_sha"),
            "session_id": record["session_id"], "outcome": outcome, "summary": summary.strip(),
            "observed_state": observation.get("state"), "exit_status": observation.get("exit_status"),
            "failure_reason": observation.get("failure_reason"),
            "tool_calls": list(observation.get("tool_calls") or []),
            "child_sessions": list(observation.get("child_sessions") or []),
            "denied_requests": list(observation.get("denied_requests") or []),
            "output_excerpt": record["excerpt"] if not record["result"] else record["result"]["text"],
            "files_touched_reported": list(record["files_touched"]),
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
            raise ClaudeAdapterError("invalid_receipt", "receipt must be a mapping", category="CONFIG_ERROR")
        required = {"kind", "harness", "version", "feature_id", "milestone_id", "role", "run_id", "lease_id",
                    "session_id", "outcome", "observed_state", "launcher_observed", "authenticated",
                    "controller_validation_required"}
        missing = sorted(required - set(receipt))
        if missing:
            raise ClaudeAdapterError("invalid_receipt", f"receipt missing fields: {missing}", category="CONFIG_ERROR")
        if receipt.get("kind") != "claude_session_receipt" or receipt.get("harness") != "claude":
            raise ClaudeAdapterError("invalid_receipt", "unexpected receipt kind or harness", category="CONFIG_ERROR")
        if receipt.get("outcome") not in _RECEIPT_OUTCOMES:
            raise ClaudeAdapterError("invalid_receipt", "unexpected receipt outcome", category="CONFIG_ERROR")
        if receipt.get("authenticated") is not False:
            raise ClaudeAdapterError("unsupported_authentication_claim",
                                     "Claude receipts are launcher-observed and cannot claim authentication",
                                     category="SECURITY_INCIDENT")
        if receipt.get("launcher_observed") is not True or receipt.get("controller_validation_required") is not True:
            raise ClaudeAdapterError("invalid_receipt",
                                     "receipt must be launcher-observed and require controller validation",
                                     category="CONFIG_ERROR")
        if not isinstance(receipt.get("session_id"), str) or not _SESSION_RE.fullmatch(receipt["session_id"]):
            raise ClaudeAdapterError("invalid_receipt", "receipt has an invalid session id", category="CONFIG_ERROR")
        if not isinstance(receipt.get("run_id"), str) or not receipt["run_id"]:
            raise ClaudeAdapterError("invalid_receipt", "receipt has an invalid run id", category="CONFIG_ERROR")
        if receipt.get("head_sha") is not None and (
                not isinstance(receipt["head_sha"], str) or not _SHA_RE.fullmatch(receipt["head_sha"])):
            raise ClaudeAdapterError("invalid_receipt", "receipt has an invalid head SHA", category="CONFIG_ERROR")

    def submit_result(self, receipt: Mapping[str, Any]) -> dict[str, Any]:
        """Validate a receipt as a claim. This does not certify completion or review."""
        self._validate_receipt(receipt)
        if receipt.get("role") == REVIEWER_ROLE:
            raise ClaudeAdapterError(
                "unsupported_reviewer_provenance",
                "Claude reviewer sessions are not authenticated as a distinct owner; review receipts are refused",
                category="SECURITY_INCIDENT")
        run_id = str(receipt["run_id"])
        record = self._run(run_id)
        for key in ("feature_id", "milestone_id", "role", "lease_id", "session_id"):
            if receipt.get(key) != record.get(key):
                raise ClaudeAdapterError("receipt_binding_mismatch",
                                         f"receipt {key} does not match the launcher-observed run",
                                         category="SECURITY_INCIDENT")
        if receipt.get("head_sha") not in (None, record.get("head_sha")):
            raise ClaudeAdapterError("receipt_binding_mismatch",
                                     "receipt head SHA does not match the launcher-observed run",
                                     category="SECURITY_INCIDENT")
        digest = receipt.get("receipt_sha256")
        if digest is not None and digest != _sha256({k: v for k, v in receipt.items() if k != "receipt_sha256"}):
            raise ClaudeAdapterError("receipt_digest_mismatch", "receipt digest does not match its contents",
                                     category="SECURITY_INCIDENT")
        observed = self._observed.get(run_id)
        if observed is None and receipt.get("outcome") == "completed":
            raise ClaudeAdapterError("unverified_completion", "no launcher observation exists for this run")
        if observed is not None and (
                receipt.get("observed_state") != observed.get("state")
                or _sha256(receipt.get("tool_calls") or []) != _sha256(observed.get("tool_calls") or [])):
            raise ClaudeAdapterError("receipt_observation_mismatch",
                                     "receipt observation does not match the last launcher observation",
                                     category="SECURITY_INCIDENT")
        if receipt.get("outcome") == "completed" and observed is not None and observed.get("state") != "completed":
            raise ClaudeAdapterError("unverified_completion",
                                     f"launcher observed {observed.get('state')}, not completed")
        return {"accepted": True, "trusted": False, "claim": True, "controller_validation_required": True,
                "run_id": run_id, "session_id": receipt["session_id"],
                "receipt_sha256": receipt.get("receipt_sha256") or _sha256(receipt)}

    def submit_review_receipt(self, receipt: Mapping[str, Any]) -> dict[str, Any]:
        """Always refuse reviewer receipts until an authenticated boundary exists."""
        self._validate_receipt(receipt)
        raise ClaudeAdapterError(
            "unsupported_reviewer_provenance",
            "independent review cannot be established from a local headless Claude session",
            category="SECURITY_INCIDENT")

    def submit_worker_receipt(self, controller: Any, receipt: Mapping[str, Any], *, expected_revision: int,
                              idempotency_key: str) -> dict[str, Any]:
        """Validate a completed write-role receipt, then request controller verification."""
        self.submit_result(receipt)
        if self._run(str(receipt["run_id"]))["definition"]["access"] != "write":
            raise ClaudeAdapterError("unsupported_receipt_role",
                                     "only write-role receipts can request milestone verification",
                                     category="SECURITY_INCIDENT")
        if receipt.get("outcome") != "completed":
            raise ClaudeAdapterError("incomplete_run",
                                     "only a completed launcher-observed run can request verification",
                                     retryable=True)
        state = controller.request_milestone_verification(
            receipt["feature_id"], receipt["milestone_id"], lease_id=receipt["lease_id"],
            head_sha=receipt["head_sha"], summary=receipt.get("summary") or "Claude worker run completed",
            expected_revision=expected_revision, idempotency_key=idempotency_key)
        return {"controller_state": state, "receipt_sha256": receipt.get("receipt_sha256"),
                "worker_claim_trusted": False}


def assert_distinct_reviewer(*, author_id: str | None, reviewer_id: str | None,
                             author_session_id: str | None = None,
                             reviewer_session_id: str | None = None) -> None:
    """Reject self-review and the same native session before any controller write."""
    if author_id and reviewer_id and author_id.strip().lower() == reviewer_id.strip().lower():
        raise ClaudeAdapterError("self_review_rejected", "reviewer must differ from the implementer",
                                 category="SECURITY_INCIDENT")
    if author_session_id and reviewer_session_id and author_session_id == reviewer_session_id:
        raise ClaudeAdapterError("self_review_rejected", "reviewer session must differ from the implementer session",
                                 category="SECURITY_INCIDENT")
