"""Claude Code PreToolUse hook: the pipeline-guard rules, plus diff gates on push.

Claude Code sends one JSON object on stdin (``tool_name``, ``tool_input``,
``cwd``). This adapter maps it onto the Hermes plugin's own entry point,
``plugins/pipeline-guard._on_pre_tool_call``, so the two harnesses enforce one
rule set rather than two copies that drift:

- ``Bash`` / ``PowerShell`` -> the plugin's ``terminal`` rules (default-branch
  push, workspace escape, destructive database names, hand writes to installed
  profile skills).
- ``Write`` / ``Edit`` / ``MultiEdit`` / ``NotebookEdit`` -> the plugin's
  skill-write rule and its guard-configuration rule (G-E).

A ``git push`` additionally runs the cheap diff gates (``secrets``,
``g0-laziness``, ``db-guard``) through the vendored runner against
``origin/<base>...HEAD``, so a push the CI gates would refuse is refused here
first. CI stays authoritative; this only moves the cheapest failures earlier.

Exit 2 blocks the call and shows stderr to the model. The hook fails closed:
an unreadable payload or a rule that raises blocks rather than allows.
``PIPELINE_GUARD_DISABLE=1`` is the plugin's deliberate bypass and is honoured
for both halves.

This is the logic that used to live in ``.claude/hooks/pipeline_guard.py``,
moved into the package so the hook can start without ``uv run``. It is kept lean
on the common path: the plugin is loaded once per process, the work tree is
found by walking up from the cwd (no ``git`` subprocess), and ``subprocess`` is
imported only when a push is checked.

Accepted gap: ``workspace_root`` finds the work tree by looking for ``.git`` (a
directory, or a ``gitdir:`` file as in linked worktrees and submodules). It
gives what ``git rev-parse --show-toplevel`` gives for normal repositories,
linked worktrees and subdirectories, but the ``GIT_DIR`` / ``GIT_WORK_TREE``
environment overrides and bare repositories are not honoured.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugins" / "pipeline-guard" / "__init__.py"
RUN_GATE = Path(".hermes") / "pipeline" / "run_gate.py"  # relative to the pushed repo
PUSH_GATES = ("secrets", "g0-laziness", "db-guard")
# Worst case 30 + 20 + 120 + 3 * 240 = 890 s, inside the 1200 s hook timeout in
# .claude/settings.json: a hook that times out does not block the call.
GATE_TIMEOUT_S = 240
SHELL_TOOLS = {"Bash", "PowerShell"}
WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
_GIT_C_PUSH_RE = re.compile(r"""\bgit\s+-C\s+("[^"]+"|'[^']+'|\S+)\s+push\b""")
_LEADING_CD_RE = re.compile(r"""^\s*cd\s+("[^"]+"|'[^']+'|[^\s;&|]+)\s*(?:&&|;)""")

_plugin: Any = None


def _load_plugin() -> Any:
    """The pipeline-guard plugin, loaded once per process."""
    global _plugin
    if _plugin is not None:
        return _plugin
    spec = importlib.util.spec_from_file_location("hpipe_pipeline_guard", PLUGIN)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {PLUGIN}")
    module = importlib.util.module_from_spec(spec)
    # The plugin logs each block for Hermes; here stderr already carries it.
    logging.getLogger(spec.name).addHandler(logging.NullHandler())
    spec.loader.exec_module(module)
    _plugin = module
    return module


def _block(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


def _is_git_marker(path: Path) -> bool:
    if path.is_dir():
        return True
    if not path.is_file():
        return False
    try:
        with path.open("rb") as handle:
            return handle.read(7) == b"gitdir:"
    except OSError:
        return False


def git_toplevel(start: str | Path) -> Path | None:
    """The work tree containing ``start``: the first ancestor with a ``.git``.

    ``None`` when ``start`` is not an existing directory or no ancestor has one.
    No subprocess: only stat calls.
    """
    try:
        here = Path(start).resolve()
    except (OSError, RuntimeError):
        return None
    if not here.is_dir():
        return None
    for candidate in (here, *here.parents):
        if _is_git_marker(candidate / ".git"):
            return candidate
    return None


def guard_directive(tool_name: str, tool_input: dict[str, Any], cwd: str) -> str | None:
    """Return the plugin's block message for this call, or ``None`` to allow."""
    plugin = _load_plugin()
    # The plugin reads its manifest and workspace from this variable. A Claude
    # Code session's workspace is the work tree its cwd belongs to -- not the
    # cwd itself, which may be a subdirectory the plugin would not recognise as
    # a clone (and would then skip the escape rule).
    os.environ.setdefault("HERMES_KANBAN_WORKSPACE", workspace_root(cwd))  # g0:allow:secrets #146 env var name, not a credential
    if tool_name in SHELL_TOOLS:
        directive = plugin._on_pre_tool_call(
            "terminal", {"command": tool_input.get("command")}
        )
    elif tool_name in WRITE_TOOLS:
        path = tool_input.get("file_path") or tool_input.get("notebook_path")
        directive = (plugin._check_profile_skill_write(path=path)
                     or plugin._check_guard_config_write(path=path))
    else:
        return None
    if directive and directive.get("action") == "block":
        return str(directive.get("message") or "pipeline-guard blocked this call")
    return None


DESIGNER_AGENT = "designer"
DESIGNER_DIRS = ("design",)
DESIGNER_FILES = ("PRODUCT.md", "DESIGN.md")


def designer_scope_violation(payload: dict[str, Any], cwd: str) -> str | None:
    """Block a ``designer`` subagent's write outside ``design/``, PRODUCT.md, DESIGN.md.

    Claude Code adds ``agent_type`` (and ``agent_id``) to the hook input of a
    call made inside a subagent; the main session carries neither, so it is not
    restricted here. A missing or non-matching ``agent_type`` is therefore
    "not the designer", never a block.
    """
    if payload.get("agent_type") != DESIGNER_AGENT:
        return None
    if str(payload.get("tool_name") or "") not in WRITE_TOOLS:
        return None
    tool_input = payload.get("tool_input") or {}
    raw = tool_input.get("file_path") or tool_input.get("notebook_path")
    refusal = (f"pipeline-guard: the designer may write only under {', '.join(d + '/' for d in DESIGNER_DIRS)}"
               f" and {', '.join(DESIGNER_FILES)}")
    if not isinstance(raw, str) or not raw:
        return f"{refusal} (no readable path; fail-closed)"
    root = Path(workspace_root(cwd)).resolve()
    target = Path(raw)
    target = (target if target.is_absolute() else Path(cwd) / target).resolve()
    try:
        rel = target.relative_to(root)
    except ValueError:
        return f"{refusal}: {raw} is outside the workspace"
    if rel.parts and rel.parts[0] in DESIGNER_DIRS and len(rel.parts) > 1:
        return None
    if rel.as_posix() in DESIGNER_FILES:
        return None
    return f"{refusal}: {raw} is not allowed"


def workspace_root(cwd: str) -> str:
    """The work tree containing ``cwd``; else ``CLAUDE_PROJECT_DIR``; else ``cwd``."""
    top = git_toplevel(cwd or os.getcwd())
    if top is not None:
        return str(top)
    return os.environ.get("CLAUDE_PROJECT_DIR") or cwd or str(ROOT)


def is_push(command: str) -> bool:
    """True when the line runs ``git ... push`` anywhere (the plugin's parser)."""
    return bool(_load_plugin()._push_invocations(command))


def pushed_source(command: str) -> str:
    """The local ref a push sends: the first refspec's source, else ``HEAD``.

    ``git push origin other:refs/heads/other`` sends ``other``, so that is what
    the gates must diff; a bare name pushes itself; ``HEAD`` or a deletion
    (``:dst``) falls back to ``HEAD``.
    """
    plugin = _load_plugin()
    for arguments in plugin._push_invocations(command):
        positional, _all = plugin._push_positionals(arguments)
        refspecs = positional[1:2]
        for refspec in refspecs:
            source = refspec.removeprefix("+").split(":", 1)[0]
            if source and source != "HEAD":
                return source
        return "HEAD"
    return "HEAD"


def _push_base(cwd: str) -> str:
    """The diff base for a push: the plugin's ``push_base`` order (#307)."""
    return _load_plugin().push_base(cwd)


def push_directory(command: str, cwd: str) -> str:
    """Where the push runs: ``git -C <dir> push``, a leading ``cd <dir> &&``, or cwd.

    The hook sees the session's cwd from before the command runs, so a push in
    another worktree is located from the command itself. Anything less direct
    (variables, subshells) falls back to cwd. On Windows, Git Bash's ``/c/...``
    drive spelling is converted as G-B3 does (#316). A target that is not an
    existing directory also falls back to cwd: the push cannot run there, and
    crashing on it would be a false refusal.
    """
    for pattern in (_GIT_C_PUSH_RE, _LEADING_CD_RE):
        match = pattern.search(command)
        if match:
            spelled = _load_plugin()._msys_drive_path(match.group(1).strip("\"'"), os.name == "nt")
            target = Path(os.path.expanduser(spelled))
            resolved = target if target.is_absolute() else Path(cwd) / target
            return str(resolved) if resolved.is_dir() else cwd
    return cwd


def push_gate_failures(cwd: str, source: str = "HEAD") -> list[str]:
    """Run the cheap diff gates as CI would; return one report per failing gate.

    The pushed repository's own vendored runner is used, exactly as its CI
    would; a repository without one has no pipeline gates to run.
    """
    import subprocess  # only the push path spawns processes

    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=cwd,
                         capture_output=True, text=True, timeout=30)
    if top.returncode != 0:
        return []
    repo = Path(top.stdout.strip())
    runner = repo / RUN_GATE
    if not runner.is_file():
        return []
    cwd = str(repo)
    base = _push_base(cwd)
    subprocess.run(
        ["git", "fetch", "--quiet", "--no-tags", "origin",
         f"+refs/heads/{base}:refs/remotes/origin/{base}"],
        cwd=cwd, capture_output=True, timeout=120,
    )
    diff = f"refs/remotes/origin/{base}...{source}"
    env = dict(os.environ, HPIPE_DIFF_SOURCE=diff, PYTHONUTF8="1")
    failures = []
    for gate in PUSH_GATES:
        proc = subprocess.run(
            ["uv", "run", "--quiet", "--no-project", "--python", "3.12",
             "--with", "pyyaml==6.0.3", "python", str(runner), gate],
            cwd=cwd, env=env, capture_output=True, text=True, timeout=GATE_TIMEOUT_S,
        )
        if proc.returncode != 0:
            report = (proc.stdout + proc.stderr).strip()[-3000:]
            failures.append(f"[{gate}] against {diff} failed:\n{report}")
    return failures


def main() -> int:
    if os.environ.get("PIPELINE_GUARD_DISABLE") == "1":  # g0:allow:secrets #146 env var name, not a credential
        return 0
    try:
        payload = json.loads(sys.stdin.read() or "{}")
        tool_name = str(payload.get("tool_name") or "")
        tool_input = payload.get("tool_input") or {}
        cwd = str(payload.get("cwd") or os.getcwd())
        if not isinstance(tool_input, dict):
            return _block("pipeline-guard: unreadable tool_input (fail-closed)")
        message = designer_scope_violation(payload, cwd) or guard_directive(tool_name, tool_input, cwd)
        if message:
            return _block(message)
        command = tool_input.get("command") if tool_name in SHELL_TOOLS else None
        if isinstance(command, str) and is_push(command):
            failures = push_gate_failures(push_directory(command, cwd),
                                          pushed_source(command))
            if failures:
                return _block(
                    "pipeline-guard: the diff gates CI runs would refuse this push. "
                    "Fix the findings (or add a reviewed allow marker), then push again.\n\n"
                    + "\n\n".join(failures)
                )
        return 0
    except Exception as exc:  # fail closed, like the plugin
        return _block(f"pipeline-guard internal error (fail-closed): {exc!r}")


if __name__ == "__main__":
    sys.exit(main())
