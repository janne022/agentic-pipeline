"""Opt-in, read-only Codex CLI delegation probe.

The probe uses the existing Codex home, authentication and configuration. It
sends a fixed synthetic request to the configured provider and may consume
usage. By default the session is ephemeral; --persistent saves a normal Codex
session. Neither mode deletes sessions or touches credentials. The generated
report contains no prompts, responses, session identifiers or raw stderr.
On timeout the CLI is stopped; termination of any spawned child is unverified.

This is a diagnostic, not an authorization or proof of reviewer independence.
"""
from __future__ import annotations

import argparse
import json
import re
import secrets
import shutil
import subprocess
import tempfile
from pathlib import Path


def summarize(stdout: str, returncode: int | None, marker: str) -> dict:
    """Require a completed spawn and matching completed child message in events."""
    spawned: set[str] = set()
    completed: set[str] = set()
    turn_completed = False
    turn_failed = False
    completion_after_child = False
    malformed = 0
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except (ValueError, TypeError):
            malformed += 1
            continue
        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
            malformed += 1
            continue
        if event.get("type") == "turn.completed":
            turn_completed = True
            completion_after_child = bool(spawned & completed)
        turn_failed |= event.get("type") in {"turn.failed", "error"}
        item = event.get("item")
        if turn_completed or event.get("type") != "item.completed" or not isinstance(item, dict):
            continue
        if item.get("type") != "collab_tool_call" or item.get("status") != "completed":
            continue
        receivers = item.get("receiver_thread_ids")
        receivers = {x for x in receivers if isinstance(x, str) and x} if isinstance(receivers, list) else set()
        if item.get("tool") == "spawn_agent":
            spawned.update(receivers)
        if item.get("tool") == "wait" and isinstance(item.get("agents_states"), dict):
            for child_id, state in item["agents_states"].items():
                if (child_id in spawned and child_id in receivers and isinstance(state, dict)
                        and state.get("status") == "completed" and state.get("message") == marker):
                    completed.add(child_id)
    matched = bool(spawned & completed)
    return {
        "status": "observed" if returncode == 0 and completion_after_child and not turn_failed and not malformed and matched else "unverified",
        "process_exit_code": returncode,
        "turn_completed": turn_completed,
        "turn_failed_or_error": turn_failed,
        "spawn_event_with_child": bool(spawned),
        "matching_child_completion": matched,
        "malformed_event_lines": malformed,
    }


def run_probe(*, persistent: bool = False, timeout: int = 120) -> dict:
    executable = shutil.which("codex")
    if not executable:
        return {"status": "unavailable", "reason": "codex executable not found"}
    try:
        version = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=10, check=False)
        version_text = version.stdout.strip()
        if version.returncode != 0 or not re.fullmatch(r"codex-cli [0-9A-Za-z.+-]{1,64}", version_text):
            version_text = "unavailable"
    except (OSError, subprocess.TimeoutExpired):
        version_text = "unavailable"

    marker = "CODEX_PROBE_" + secrets.token_hex(12)
    prompt = ("Delegate a read-only task to one subagent. Ask it to reply with exactly "
              f"{marker} and nothing else. Wait for its result. Report if delegation fails. "
              "Do not read or write files or use network tools.")
    with tempfile.TemporaryDirectory(prefix="apipe-codex-probe-") as directory:
        command = [executable, "-s", "read-only", "-a", "never", "exec", "--skip-git-repo-check", "--json"]
        if not persistent:
            command.append("--ephemeral")
        command.extend(["-C", str(Path(directory)), prompt])
        try:
            process = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired:
            return {"status": "unverified", "reason": "probe timed out", "version": version_text, "persistent_session": persistent}
        except OSError:
            return {"status": "unavailable", "reason": "codex could not be started", "version": version_text, "persistent_session": persistent}
    result = summarize(process.stdout, process.returncode, marker)
    result.update(version=version_text, persistent_session=persistent)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="run the opt-in probe with existing Codex authentication and configuration")
    parser.add_argument("--persistent", action="store_true", help="save a normal Codex session instead of using an ephemeral session")
    parser.add_argument("--timeout", type=int, default=120, help="maximum probe time in seconds (default: 120)")
    args = parser.parse_args()
    if not args.run:
        parser.print_help()
        return 0
    if args.timeout < 1:
        parser.error("--timeout must be positive")
    report = run_probe(persistent=args.persistent, timeout=args.timeout)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "observed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
