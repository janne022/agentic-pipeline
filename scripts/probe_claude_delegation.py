"""Opt-in Claude Code subagent probe; a provider call may consume usage.

Uses the existing Claude authentication without copying it. The command requests
restricted mode, only the Agent tool, no MCP tools, no permission prompts and no
session persistence. Managed settings, including managed hooks, can still run.
The report omits raw
output, messages and IDs. A timeout stops the CLI; child termination is not
verified. This probe does not establish reviewer independence, permission
enforcement, restart recovery, or suitability for pipeline authorization.

Requires a Claude Code version supporting --restricted and
--forward-subagent-text. Unexpected stream formats remain unverified.
"""
from __future__ import annotations

import argparse
import json
import re
import secrets
import shutil
import subprocess
import tempfile


def _result_contains_marker(content: object, marker: str) -> bool:
    if isinstance(content, str):
        return marker in content
    if not isinstance(content, list) or not content:
        return False
    if not all(isinstance(block, dict) and block.get("type") == "text"
               and isinstance(block.get("text"), str) for block in content):
        return False
    return any(marker in block["text"] for block in content)


def summarize(stdout: str, returncode: int | None, marker: str) -> dict:
    """Require a native Agent call, child message, matching return and success."""
    calls: set[str] = set()
    children: set[str] = set()
    returned: set[str] = set()
    completed = False
    malformed = False
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            malformed = True
            continue
        if not isinstance(event, dict) or not isinstance(event.get("type"), str) or completed:
            malformed = True
            continue
        kind = event["type"]
        if kind in {"assistant", "user"}:
            message = event.get("message")
            if "parent_tool_use_id" not in event or not isinstance(message, dict):
                malformed = True
                continue
            if kind == "user" and isinstance(message.get("content"), str):
                continue
            if not isinstance(message.get("content"), list):
                malformed = True
                continue
            parent = event.get("parent_tool_use_id")
            for block in message["content"]:
                if not isinstance(block, dict):
                    malformed = True
                    continue
                if (kind == "assistant" and parent is None and block.get("type") == "tool_use"
                        and block.get("name") == "Agent" and isinstance(block.get("id"), str)
                        and block["id"]):
                    calls.add(block["id"])
                if (kind == "assistant" and isinstance(parent, str) and parent in calls
                        and block.get("type") == "text" and block.get("text") == marker):
                    children.add(parent)
                if (kind == "user" and parent is None and block.get("type") == "tool_result"
                        and isinstance(block.get("tool_use_id"), str)
                        and block["tool_use_id"] in children):
                    if (("is_error" not in block or block["is_error"] is False)
                            and _result_contains_marker(block.get("content"), marker)):
                        returned.add(block["tool_use_id"])
                    else:
                        malformed = True
        elif kind == "result":
            completed = True
            successful = (event.get("subtype") == "success" and event.get("is_error") is False
                          and event.get("result") == marker)
        elif kind not in {"system", "stream_event"}:
            malformed = True
    matched = bool(calls & children & returned)
    return {"status": "observed" if returncode == 0 and completed and successful and matched and not malformed else "unverified",
            "process_exit_code": returncode, "native_agent_call": bool(calls),
            "matching_child_message": bool(children), "matching_tool_return": matched,
            "turn_completed": completed, "malformed_event_stream": malformed}


def run_probe(timeout: int = 120) -> dict:
    executable = shutil.which("claude")
    if not executable:
        return {"status": "unavailable", "reason": "claude executable not found"}
    try:
        result = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=10, check=False)
        version = result.stdout.strip()
        if result.returncode != 0 or not re.fullmatch(r"[0-9A-Za-z.+ -]{1,100}\(Claude Code\)", version):
            version = "unavailable"
    except (OSError, subprocess.TimeoutExpired):
        version = "unavailable"

    marker = "CLAUDE_PROBE_" + secrets.token_hex(12)
    prompt = ("Use the Agent tool to delegate a read-only task to a subagent. Ask it to respond "
              f"with exactly {marker} and nothing else. Wait for the result and respond with "
              "exactly that same text. Do not read or write files or use any other tools.")
    command = [executable, "-p", "--restricted", "--tools", "Agent", "--allowedTools", "Agent",
               "--disallowedTools", "mcp__*", "--strict-mcp-config", "--mcp-config", '{"mcpServers":{}}',
               "--permission-prompts", "none", "--no-session-persistence", "--max-turns", "6",
               "--output-format", "stream-json", "--verbose", "--forward-subagent-text", prompt]  # g0:allow:secrets #130 public CLI flags
    try:
        with tempfile.TemporaryDirectory(prefix="apipe-claude-probe-") as directory:
            process = subprocess.run(command, cwd=directory, stdin=subprocess.DEVNULL, capture_output=True,
                                     text=True, errors="replace", timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return {"status": "unverified", "reason": "probe timed out", "version": version}
    except OSError:
        return {"status": "unavailable", "reason": "probe could not run", "version": version}
    report = summarize(process.stdout, process.returncode, marker)
    report.update(version=version, not_verified=["permission_enforcement", "concurrency", "child_recovery", "reviewer_independence"])
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="make an opt-in provider call using existing authentication")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    if not args.run:
        parser.print_help()
        return 0
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    report = run_probe(args.timeout)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "observed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
