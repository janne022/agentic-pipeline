"""Claude Code PreToolUse hook entry point for target repositories.

``python -m agentic_pipeline.guard_hook`` runs ``guard_adapter`` and the
pipeline-guard plugin (``agentic_pipeline.guard_plugin``, part of the package),
so a repository installed with ``apipe install claude`` carries no copy of the
guard that can drift: rules, push gates and the ``PIPELINE_GUARD_DISABLE``
bypass are those of ``guard_adapter``. The installed command runs the checkout's
virtualenv interpreter directly, not ``uv run``. The work tree is found by a
walk up to ``.git`` (no ``git`` subprocess) and ``yaml`` is imported only when
the target has a manifest.

The push gates still run the *pushed* repository's ``.apipe/pipeline/run_gate.py``
(written by ``apipe init``); a repository without one has no gates to run.

The guard code ships in the wheel, so an installed package can guard; the hook
fails closed (exit 2) if it cannot load it.

Main-thread fence (#311): before the adapter runs, ``main_thread_fence`` refuses
(exit 2) a main-session ``Write``/``Edit``/``MultiEdit``/``NotebookEdit`` inside
the project work tree (rule W) and a main-session ``Agent``/``Task`` spawn of
anything but the pipeline roles, the read-only built-ins, ``impeccable-*`` and
the roles the target adds under ``roles:`` in ``.apipe/pipeline.yaml``
(rule S). Such a role needs a kebab-case name that is none of Claude Code's own
agents and a mapping without ``remove``; an absent or unreadable manifest adds
none, and so does one with a duplicate role key or a role entry that
``apipe ext validate`` rejects (#827). Rule S also refuses a main-session
``Workflow`` call: its script starts agents (by default the built-in
``workflow-subagent``, and any type it names), and a pattern guard cannot tell
from a script, a saved name or a path which ones. The installed matcher does not
name ``Workflow`` yet, so the hook judges it only where the matcher does.
Accepted gap: other ways to start an agent than ``SPAWN_TOOLS`` and
``Workflow`` (a forked skill, for one) are not judged. Other agents the target
defines are refused. The main session is a call without ``agent_id``; a session started
with ``--agent`` or the ``agent`` setting carries that agent's name as
``agent_type`` and is still the main session. Rule W lets a main session whose
``agent_type`` is a worker role (``WORKER_ROLES``, as the belt starts it with
``--agent backend-worker``, #683) edit: it is a worker; the planner is still
fenced, and rule S is unchanged. Accepted gap: an owner who starts
``claude --agent backend-worker`` by hand can edit, by choice. Subagent calls are never fenced. The target's
``.apipe/pipeline.yaml`` ``claude: {main_thread_writes: allow}`` opts out; an
unreadable manifest keeps the fence on. The fence fails closed when git
cannot answer (missing, timeout, any error other than "not a git repository")
or stdin cannot be read; "not a git work tree" still allows. Rule S needs a hook matcher that
names ``SPAWN_TOOLS``: ``install_claude.HOOK_MATCHER`` does, and ``apipe install doctor``
reports an older entry.

Accepted gap: Bash/PowerShell writes by the main thread (sed, heredocs,
scripts) are not fenced; a pattern guard cannot reliably tell a write from a
read. The fence makes the default path (Edit/Write) delegate; it is not a
sandbox.

Telemetry (#314): every refusal this entry point returns (the fence's, the
adapter's, the push gates') appends a ``guard_refusal`` line (rule id and a
normalised command shape, never arguments) to ``.apipe/runs/<session>.jsonl``;
``apipe report guard`` lists them. Any failure to write it is swallowed. Every
repo that runs ``python -m agentic_pipeline.guard_hook`` records refusals, this
repo included (it runs the installed guard in checkout mode since #484).
"""

from __future__ import annotations

import io
import json
import os
import sys
import tomllib
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from agentic_pipeline import guard_adapter
from agentic_pipeline.role_names import OPTIONAL_ROLES, REQUIRED_ROLES, is_added_role_name

WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
SPAWN_TOOLS = frozenset({"Agent", "Task"})
# Not in SPAWN_TOOLS: install_claude.HOOK_MATCHER names those, and does not name this one yet.
WORKFLOW_TOOL = "Workflow"
ALLOWED_SPAWNS = frozenset(REQUIRED_ROLES + OPTIONAL_ROLES
                           + ("Explore", "Plan", "claude-code-guide", "web-fetch"))
WORKER_ROLES = frozenset({"backend-worker", "frontend-worker"})
WRITE_REFUSAL = (
    "pipeline-guard: the main session orchestrates and does not edit the repository "
    "itself. Delegate this change to a frontend-worker or backend-worker subagent "
    "(Agent tool) with a concrete plan: files, behaviour, tests, verification. "
    "Writes outside the repository (a scratchpad) are allowed. To turn this off, "
    "set claude.main_thread_writes: allow in .apipe/pipeline.yaml."
)
WORKFLOW_REFUSAL = (
    "pipeline-guard: the main session may only spawn agents the guard can check, and a "
    "Workflow script starts agents it cannot (by default the built-in workflow-subagent). "
    "Start each agent with the Agent tool instead. To turn this off, set "
    "claude.main_thread_writes: allow in .apipe/pipeline.yaml."
)
_MANIFEST = Path(".apipe") / "pipeline.yaml"
_MERGE_TAG = "tag:yaml.org,2002:merge"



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
    """The source checkout this package runs from; the install prefix for a wheel."""
    return _checkout_root() or Path(sys.prefix)


def _checkout_root() -> Path | None:
    """The source checkout this module runs from, else None (same identity check as assets)."""
    here = Path(__file__).resolve()
    pkg = here.parent
    if pkg.name != "agentic_pipeline" or pkg.parent.name != "src":
        return None
    cand = here.parents[2]
    try:
        project = tomllib.loads((cand / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if project.get("project", {}).get("name") != "agentic-pipeline":
        return None
    return cand


def _guard_disabled() -> bool:
    return os.environ.get("PIPELINE_GUARD_DISABLE") == "1"  # g0:allow:secrets #311 env var name, not a credential


def _parse_payload(raw: str) -> Any:
    try:
        return json.loads(raw)
    except ValueError:
        return None  # the adapter decides what an unreadable payload means


def is_main_thread(payload: dict[str, Any]) -> bool:
    # Subagent calls always carry agent_id; agent_type is also set on main-session
    # calls when started with --agent / the `agent` setting, so it is not consulted.
    return not payload.get("agent_id")


def _project_toplevel(payload: dict[str, Any]) -> Path | None:
    """The work tree root, None if not in a git work tree."""
    start = os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd")
    if not isinstance(start, str) or not start:
        return None
    top = guard_adapter.git_toplevel(start)
    return top.resolve() if top is not None else None


def _read_manifest(top: Path) -> dict[Any, Any]:
    """The work tree's manifest; empty if absent, unreadable or not a mapping."""
    manifest = top / _MANIFEST
    if not manifest.is_file():
        return {}
    import yaml  # only a target with a manifest pays for it

    try:
        data = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):  # ValueError: bad encoding or date
        return {}  # unreadable manifest: fence stays on, no role is added
    return data if isinstance(data, dict) else {}


def _opts_out(manifest: dict[Any, Any]) -> bool:
    claude = manifest.get("claude")
    return isinstance(claude, dict) and claude.get("main_thread_writes") == "allow"


def _adds_role(manifest: dict[Any, Any], name: str) -> bool:
    """True if `roles:` adds `name`; any other shape, or a `remove` key, adds nothing."""
    roles = manifest.get("roles")
    if not isinstance(roles, dict) or not is_added_role_name(name):
        return False
    entry = roles.get(name)
    return isinstance(entry, dict) and "remove" not in entry


def _mappings(node: Any) -> Iterator[Any]:
    """The yaml mapping node and every mapping merged into it with ``<<``."""
    pending, seen = [node], set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if current.id == "sequence":
            pending.extend(current.value)
        elif current.id == "mapping":
            yield current
            pending.extend(v for k, v in current.value if k.tag == _MERGE_TAG)


def _repeated_keys(node: Any) -> list[str]:
    """Keys written twice in one mapping; yaml.safe_load silently keeps the last."""
    found: list[str] = []
    for mapping in _mappings(node):
        counts = Counter((k.tag, k.value) for k, _ in mapping.value if k.id == "scalar")
        found.extend(value for (_, value), n in counts.items() if n > 1)
    return found


def _duplicate_role_keys(manifest: Path) -> list[str]:
    """Duplicate keys that decide a role: `roles` itself, a role name, a key of an entry."""
    import yaml

    root = yaml.compose(manifest.read_text(encoding="utf-8"), Loader=yaml.SafeLoader)
    found = [key for key in _repeated_keys(root) if key == "roles"]
    for mapping in _mappings(root):
        for key, roles in mapping.value:
            if key.value != "roles":
                continue
            found.extend(_repeated_keys(roles))
            for names in _mappings(roles):
                for _, entry in names.value:
                    found.extend(_repeated_keys(entry))
    return [f"duplicate key {key!r}" for key in dict.fromkeys(found)]


def _role_errors(top: Path) -> str:
    """Why the manifest adds no role at all; empty if its role entries are sound.

    The entries are judged by ``extensions.load``, as ``apipe ext validate`` does;
    its errors outside ``roles`` do not count here. Imported only for a listed
    role, so other calls do not pay for it. A check that cannot run adds none.
    """
    try:
        from agentic_pipeline import extensions

        errors = _duplicate_role_keys(top / _MANIFEST)
        if not errors:
            try:
                extensions.load(top)
            except extensions.ExtensionError as exc:
                errors = [e for e in exc.errors if e.startswith("roles")]
    except Exception as exc:  # noqa: BLE001 - fail closed: the spawn is refused
        return (" No added role is allowed: the guard could not validate the manifest "
                f"({type(exc).__name__}).")
    if not errors:
        return ""
    return (" No added role is allowed while the manifest's role entries are invalid "
            f"(`apipe ext validate`): {'; '.join(errors)[:600]}")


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
        if payload.get("agent_type") in WORKER_ROLES:
            return None  # a session started as a worker role (the belt's --agent) may edit (#683)
        top = _project_toplevel(payload)
        if top is not None and _opts_out(_read_manifest(top)):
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
    if tool == WORKFLOW_TOOL:
        top = _project_toplevel(payload)
        if top is not None and _opts_out(_read_manifest(top)):
            return None
        return WORKFLOW_REFUSAL
    if tool in SPAWN_TOOLS:
        subagent = tool_input.get("subagent_type")
        if isinstance(subagent, str) and (subagent in ALLOWED_SPAWNS
                                          or subagent.startswith("impeccable-")):
            return None
        top = _project_toplevel(payload)
        why = ""
        if top is not None:
            manifest = _read_manifest(top)
            if _opts_out(manifest):
                return None
            roles = manifest.get("roles")
            if (isinstance(subagent, str) and isinstance(roles, dict) and subagent in roles
                    and is_added_role_name(subagent)):
                why = _role_errors(top)
                if not why and _adds_role(manifest, subagent):
                    return None
        return (f"pipeline-guard: the main session may only spawn {', '.join(sorted(ALLOWED_SPAWNS))} "
                "or impeccable-* subagents, not "
                f"{subagent or 'general-purpose'!r}. Implementation goes to a "
                "frontend-worker or backend-worker subagent with a concrete plan. To allow "
                "a role of this repository, list it under `roles:` in `.apipe/pipeline.yaml`."
                f"{why}")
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
        from agentic_pipeline import activity_ledger

        payload = _parse_payload(raw)
        if not isinstance(payload, dict):
            return
        root = activity_ledger.find_root(payload)
        if root is None:
            return
        shape = activity_ledger.command_shape(payload.get("tool_name"), payload.get("tool_input"))
        activity_ledger.record_refusal(
            payload, activity_ledger.refusal_rule_id(message.lstrip()), shape, root)
    except Exception:  # noqa: BLE001 - telemetry must not alter the guard's verdict
        return


def main() -> int:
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
        code = int(guard_adapter.main())
    finally:
        sys.stderr = real_stderr
    if code == 2:
        _record_refusal(raw, tee.text())
    return code


if __name__ == "__main__":
    sys.exit(main())
