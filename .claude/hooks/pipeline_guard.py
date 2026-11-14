"""Claude Code PreToolUse hook: the pipeline-guard rules, plus diff gates on push.

Claude Code sends one JSON object on stdin (``tool_name``, ``tool_input``,
``cwd``). This adapter maps it onto the Hermes plugin's own entry point,
``plugins/pipeline-guard._on_pre_tool_call``, so the two harnesses enforce one
rule set rather than two copies that drift:

- ``Bash`` / ``PowerShell`` -> the plugin's ``terminal`` rules (default-branch
  push, workspace escape, destructive database names, hand writes to installed
  profile skills).
- ``Write`` / ``Edit`` / ``NotebookEdit`` -> the plugin's skill-write rule.

A ``git push`` additionally runs the cheap diff gates (``secrets``,
``g0-laziness``, ``db-guard``) through the vendored runner against
``origin/<base>...HEAD``, so a push the CI gates would refuse is refused here
first. CI stays authoritative; this only moves the cheapest failures earlier.

Exit 2 blocks the call and shows stderr to the model. The hook fails closed:
an unreadable payload or a rule that raises blocks rather than allows.
``PIPELINE_GUARD_DISABLE=1`` is the plugin's deliberate bypass and is honoured
for both halves.
"""

from __future__ import annotations

import importlib.util
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugins" / "pipeline-guard" / "__init__.py"
RUN_GATE = Path(".hermes") / "pipeline" / "run_gate.py"  # relative to the pushed repo
PUSH_GATES = ("secrets", "g0-laziness", "db-guard")
SHELL_TOOLS = {"Bash", "PowerShell"}
WRITE_TOOLS = {"Write", "Edit", "NotebookEdit"}
_PUSH_RE = re.compile(r"\bgit\s+(?:-C\s+\S+\s+)?push\b", re.IGNORECASE)
_GIT_C_PUSH_RE = re.compile(r"""\bgit\s+-C\s+("[^"]+"|'[^']+'|\S+)\s+push\b""")
_LEADING_CD_RE = re.compile(r"""^\s*cd\s+("[^"]+"|'[^']+'|[^\s;&|]+)\s*(?:&&|;)""")


def _load_plugin() -> Any:
    spec = importlib.util.spec_from_file_location("hpipe_pipeline_guard", PLUGIN)
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load {PLUGIN}")
    module = importlib.util.module_from_spec(spec)
    # The plugin logs each block for Hermes; here stderr already carries it.
    logging.getLogger(spec.name).addHandler(logging.NullHandler())
    spec.loader.exec_module(module)
    return module


def _block(message: str) -> int:
    print(message, file=sys.stderr)
    return 2


def guard_directive(tool_name: str, tool_input: dict[str, Any], cwd: str) -> str | None:
    """Return the plugin's block message for this call, or ``None`` to allow."""
    plugin = _load_plugin()
    # The plugin reads its manifest and workspace from this variable; a Claude
    # Code session's workspace is the project (or worktree) it runs in.
    os.environ.setdefault("HERMES_KANBAN_WORKSPACE", cwd or str(ROOT))  # g0:allow:secrets #146 env var name, not a credential
    if tool_name in SHELL_TOOLS:
        directive = plugin._on_pre_tool_call(
            "terminal", {"command": tool_input.get("command")}
        )
    elif tool_name in WRITE_TOOLS:
        path = tool_input.get("file_path") or tool_input.get("notebook_path")
        directive = plugin._check_profile_skill_write(path=path)
    else:
        return None
    if directive and directive.get("action") == "block":
        return str(directive.get("message") or "pipeline-guard blocked this call")
    return None


def _push_base(cwd: str) -> str:
    """The diff base for a push: ``HPIPE_PUSH_BASE``, else the PR base, else main."""
    explicit = os.environ.get("HPIPE_PUSH_BASE", "").strip()
    if explicit:
        return explicit
    try:
        out = subprocess.run(
            ["gh", "pr", "view", "--json", "baseRefName", "--jq", ".baseRefName"],
            cwd=cwd, capture_output=True, text=True, timeout=20,
        )
        base = out.stdout.strip()
        if out.returncode == 0 and base:
            return base
    except (OSError, subprocess.SubprocessError):
        pass
    return "main"


def push_directory(command: str, cwd: str) -> str:
    """Where the push runs: ``git -C <dir> push``, a leading ``cd <dir> &&``, or cwd.

    The hook sees the session's cwd from before the command runs, so a push in
    another worktree is located from the command itself. Anything less direct
    (variables, subshells) falls back to cwd.
    """
    for pattern in (_GIT_C_PUSH_RE, _LEADING_CD_RE):
        match = pattern.search(command)
        if match:
            target = Path(os.path.expanduser(match.group(1).strip("\"'")))
            return str(target if target.is_absolute() else Path(cwd) / target)
    return cwd


def push_gate_failures(cwd: str) -> list[str]:
    """Run the cheap diff gates as CI would; return one report per failing gate.

    The pushed repository's own vendored runner is used, exactly as its CI
    would; a repository without one has no pipeline gates to run.
    """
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
    env = dict(os.environ, HPIPE_DIFF_SOURCE=f"refs/remotes/origin/{base}...HEAD",
               PYTHONUTF8="1")
    failures = []
    for gate in PUSH_GATES:
        proc = subprocess.run(
            ["uv", "run", "--quiet", "--no-project", "--python", "3.12",
             "--with", "pyyaml==6.0.3", "python", str(runner), gate],
            cwd=cwd, env=env, capture_output=True, text=True, timeout=300,
        )
        if proc.returncode != 0:
            report = (proc.stdout + proc.stderr).strip()[-3000:]
            failures.append(f"[{gate}] against origin/{base}...HEAD failed:\n{report}")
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
        message = guard_directive(tool_name, tool_input, cwd)
        if message:
            return _block(message)
        command = tool_input.get("command") if tool_name in SHELL_TOOLS else None
        if isinstance(command, str) and _PUSH_RE.search(command):
            failures = push_gate_failures(push_directory(command, cwd))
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
