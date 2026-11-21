"""Claude Code PreToolUse hook entry point for target repositories.

``python -m hermes_pipeline.guard_hook`` runs the hook adapter and the
pipeline-guard plugin of the hermes-pipeline checkout this package comes from,
so a repository installed with ``hpipe install claude`` carries no copy of the
guard that can drift: rules, push gates and the ``PIPELINE_GUARD_DISABLE``
bypass are exactly those of ``.claude/hooks/pipeline_guard.py``.

The push gates still run the *pushed* repository's ``.hermes/pipeline/run_gate.py``
(written by ``hpipe init``); a repository without one has no gates to run.

Limit: the guard sources live next to the package (a source checkout or an
editable install), not inside a built wheel. ``missing_parts`` reports what is
absent, and the hook fails closed (exit 2) when it cannot load them.

Main-thread fence (#311): before the adapter runs, ``main_thread_fence`` refuses
(exit 2) a main-session ``Write``/``Edit``/``MultiEdit``/``NotebookEdit`` inside
the project work tree (rule W) and a main-session ``Agent``/``Task`` spawn of
anything but the pipeline roles, the read-only built-ins and ``impeccable-*``
(rule S). The main thread is a payload with no ``agent_id`` and an empty or
``orchestrator`` ``agent_type``; subagent calls are never fenced. The target's
``.hermes/pipeline.yaml`` ``claude: {main_thread_writes: allow}`` opts out; an
unreadable manifest keeps the fence on. The fence fails closed when git
cannot answer (missing, timeout, any error other than "not a git repository")
or stdin cannot be read; "not a git work tree" still allows. Rule S only takes effect once the
installed hook matcher includes ``Agent``.

Accepted gap: Bash/PowerShell writes by the main thread (sed, heredocs,
scripts) are not fenced; a pattern guard cannot reliably tell a write from a
read. The fence makes the default path (Edit/Write) delegate; it is not a
sandbox.

Telemetry (#314): every refusal this entry point returns (the fence's, the
adapter's, the push gates') appends a ``guard_refusal`` line (rule id and a
normalised command shape, never arguments) to ``.hermes/runs/<session>.jsonl``;
``hpipe report guard`` lists them. Any failure to write it is swallowed. Only
installed target repos, which run ``python -m hermes_pipeline.guard_hook``,
record refusals: this repo's own dev hook ``.claude/hooks/pipeline_guard.py``
does not go through here, so its refusals are not recorded until the owner
wires it (follow-up; agents cannot edit ``.claude/hooks``).
"""

from __future__ import annotations

import importlib.util
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import yaml

from hermes_pipeline.agent_roles import OPTIONAL_ROLES, REQUIRED_ROLES

WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
SPAWN_TOOLS = frozenset({"Agent", "Task"})
ALLOWED_SPAWNS = frozenset(REQUIRED_ROLES + OPTIONAL_ROLES
                           + ("Explore", "Plan", "claude-code-guide", "web-fetch"))
WRITE_REFUSAL = (
    "pipeline-guard: the main session orchestrates and does not edit the repository "
    "itself. Delegate this change to a frontend-worker or backend-worker subagent "
    "(Agent tool) with a concrete plan: files, behaviour, tests, verification. "
    "Writes outside the repository (a scratchpad) are allowed. To turn this off, "
    "set claude.main_thread_writes: allow in .hermes/pipeline.yaml."
)

HOOK_RELATIVE = Path(".claude") / "hooks" / "pipeline_guard.py"
PLUGIN_RELATIVE = Path("plugins") / "pipeline-guard" / "__init__.py"


FAIL_CLOSED_TAIL = (
    '; s=$?; [ "$s" = 0 ] || [ "$s" = 2 ] || '
    '{ echo "pipeline-guard: guard could not start (exit $s); blocking" >&2; exit 2; }; '
    'exit "$s"'
)


def fail_closed_command(core: str) -> str:
    """Wrap a shell command so any status other than 0 or 2 becomes exit 2.

    Claude Code blocks a tool call only on exit 2; ``uv`` missing (127), a bad
    project path or a crash in the guard exit with other codes, which it treats
    as a non-blocking error. 0 (allow) and 2 (the guard's own block) pass
    through unchanged. The command runs under POSIX sh (Git Bash on Windows).
    """
    return core + FAIL_CLOSED_TAIL


def pipeline_root() -> Path:
    """The hermes-pipeline checkout this package is installed from."""
    return Path(__file__).resolve().parents[2]


def missing_parts(root: Path) -> list[str]:
    """Files the guard needs under ``root`` that are not there."""
    return [str(rel) for rel in (HOOK_RELATIVE, PLUGIN_RELATIVE)
            if not (Path(root) / rel).is_file()]


def _load_hook(root: Path) -> Any:
    path = root / HOOK_RELATIVE
    spec = importlib.util.spec_from_file_location("hpipe_claude_hook", path)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _guard_disabled() -> bool:
    return os.environ.get("PIPELINE_GUARD_DISABLE") == "1"  # g0:allow:secrets #311 env var name, not a credential


def _parse_payload(raw: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return None  # the adapter decides what an unreadable payload means


def is_main_thread(payload: dict[str, Any]) -> bool:
    if payload.get("agent_id"):
        return False
    agent_type = payload.get("agent_type")
    return not agent_type or agent_type == "orchestrator"


class _GitUnavailable(Exception):
    """git could not say whether the start directory is in a work tree."""


def _project_toplevel(payload: dict[str, Any]) -> Path | None:
    """The work tree root, None if not in a git work tree, else _GitUnavailable."""
    start = os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd")
    if not isinstance(start, str) or not start:
        return None
    try:
        out = subprocess.run(["git", "-C", start, "rev-parse", "--show-toplevel"],
                             capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError) as exc:
        raise _GitUnavailable(f"{type(exc).__name__}: {exc}"[:200]) from exc
    top = out.stdout.strip()
    if out.returncode != 0:
        err = (out.stderr or "").strip()
        if "not a git repository" in err.lower():
            return None
        raise _GitUnavailable(f"git exit {out.returncode}: {err}"[:200])
    if not top:
        raise _GitUnavailable("git returned no toplevel")
    return Path(top).resolve()


def _fence_opted_out(top: Path) -> bool:
    manifest = top / ".hermes" / "pipeline.yaml"
    if not manifest.is_file():
        return False
    try:
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return False  # unreadable manifest: fence stays on
    claude = data.get("claude") if isinstance(data, dict) else None
    return isinstance(claude, dict) and claude.get("main_thread_writes") == "allow"


def _inside(path: Path, top: Path) -> bool:
    try:
        path.relative_to(top)
    except ValueError:
        return False
    return True


def main_thread_fence(payload: Any) -> str | None:
    """Refusal message for a main-thread call the fence forbids, else None."""
    if _guard_disabled() or not isinstance(payload, dict) or not is_main_thread(payload):
        return None
    tool = payload.get("tool_name")
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}
    if tool in WRITE_TOOLS:
        try:
            top = _project_toplevel(payload)
        except _GitUnavailable as exc:
            return ("pipeline-guard (fail-closed): git could not resolve the repository, "
                    f"so a main-session write cannot be checked ({exc}). "
                    "Delegate the change to a subagent or fix git.")
        if top is not None and _fence_opted_out(top):
            return None
        raw_path = tool_input.get("file_path", tool_input.get("notebook_path"))
        if not isinstance(raw_path, str) or not raw_path:
            return WRITE_REFUSAL
        if top is None:
            return None  # not in a git work tree: nothing to protect
        path = Path(raw_path)
        if not path.is_absolute():
            cwd = payload.get("cwd")
            path = Path(cwd if isinstance(cwd, str) and cwd else top) / path
        try:
            resolved = path.resolve()
        except (OSError, RuntimeError):
            return WRITE_REFUSAL
        return WRITE_REFUSAL if _inside(resolved, top) else None
    if tool in SPAWN_TOOLS:
        try:
            top = _project_toplevel(payload)
        except _GitUnavailable:
            top = None  # opt-out unreadable: the fence stays on
        if top is not None and _fence_opted_out(top):
            return None
        subagent = tool_input.get("subagent_type")
        if isinstance(subagent, str) and (subagent in ALLOWED_SPAWNS
                                          or subagent.startswith("impeccable-")):
            return None
        return (f"pipeline-guard: the main session may only spawn {', '.join(sorted(ALLOWED_SPAWNS))} "
                "or impeccable-* subagents, not "
                f"{subagent or 'general-purpose'!r}. Implementation goes to a "
                "frontend-worker or backend-worker subagent with a concrete plan.")
    return None


class _StderrTee:
    """Write through to the real stderr and keep a bounded copy of the head."""

    LIMIT = 4096

    def __init__(self, real: Any) -> None:
        self._real = real
        self._buf: list[str] = []
        self._size = 0

    def write(self, text: str) -> int:
        if self._size < self.LIMIT:
            chunk = str(text)[: self.LIMIT - self._size]
            self._buf.append(chunk)
            self._size += len(chunk)
        return self._real.write(text)

    def flush(self) -> None:
        self._real.flush()

    def text(self) -> str:
        return "".join(self._buf)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._real, name)


def _record_refusal(raw: str, message: str) -> None:
    """Count one refusal in the activity ledger; never raises, never changes the verdict."""
    try:
        from hermes_pipeline import activity_ledger

        payload = _parse_payload(raw)
        if not isinstance(payload, dict):
            return
        root = activity_ledger.find_root(payload)
        if root is None:
            return
        shape = activity_ledger.command_shape(payload.get("tool_name"), payload.get("tool_input"))
        activity_ledger.record_refusal(
            payload, activity_ledger.refusal_rule_id(message.lstrip()), shape, root)
    except BaseException:  # noqa: BLE001 - telemetry must not alter the guard's verdict
        return


def main() -> int:
    root = pipeline_root()
    absent = missing_parts(root)
    if absent:
        print("pipeline-guard internal error (fail-closed): hermes-pipeline "
              f"checkout {root} lacks {', '.join(absent)}", file=sys.stderr)
        return 2
    try:
        hook = _load_hook(root)
    except Exception as exc:  # fail closed, like the adapter
        print(f"pipeline-guard internal error (fail-closed): {exc!r}", file=sys.stderr)
        return 2
    try:
        raw = sys.stdin.read()
        message = None if _guard_disabled() else main_thread_fence(_parse_payload(raw))
    except Exception as exc:  # fail closed, like the adapter
        print(f"pipeline-guard internal error (fail-closed): {exc!r}", file=sys.stderr)
        return 2
    if message:
        print(message, file=sys.stderr)
        _record_refusal(raw, message)
        return 2
    sys.stdin = io.StringIO(raw)
    real_stderr = sys.stderr
    tee = _StderrTee(real_stderr)
    sys.stderr = tee
    try:
        code = int(hook.main())
    finally:
        sys.stderr = real_stderr
    if code == 2:
        _record_refusal(raw, tee.text())
    return code


if __name__ == "__main__":
    sys.exit(main())
