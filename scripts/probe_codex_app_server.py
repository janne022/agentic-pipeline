"""Opt-in Codex app-server delegation probe; a provider call may consume usage.

Uses existing Codex authentication/configuration and creates a normal persisted
Codex session. No credentials are copied or deleted. Run with --run --scratch
DIR, where DIR is an existing writable directory outside a repository. The
probe requests a read-only sandbox and never approves actions. Its synthetic
prompt requests no file or network tools, but inherited configuration is not an
independent OS permission or network-isolation proof. If the server times out,
its process is stopped; termination of any spawned child is unverified.

Success proves only the observed child lifecycle and recorded synthetic result;
it does not establish reviewer independence, CI binding, or crash recovery.
"""
from __future__ import annotations

import argparse
import json
import queue
import secrets
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path


def safe_scratch(path: Path) -> bool:
    """Avoid inheriting repository or project-level agent instructions."""
    root = path.resolve()
    return path.is_dir() and not any(
        (directory / name).exists()
        for directory in (root, *root.parents)
        for name in (".git", "AGENTS.md", "CLAUDE.md", "opencode.json", "opencode.jsonc")
    )


class Evidence:
    """Correlate server lifecycle notifications with a stored child result."""

    def __init__(self, root_id: str, marker: str):
        self.root_id = root_id
        self.marker = marker
        self.started: set[str] = set()
        self.completed: set[str] = set()
        self.paths: dict[str, str] = {}
        self.turn_id: str | None = None
        self.root_completed = False
        self.invalid = False

    def accept(self, event: object) -> None:
        if not isinstance(event, dict):
            self.invalid = True
            return
        method = event.get("method")
        if method is not None and not isinstance(method, str):
            self.invalid = True
            return
        if method not in {"item/completed", "turn/completed"}:
            return
        params = event.get("params")
        if not isinstance(params, dict):
            self.invalid = True
            return
        if params.get("threadId") != self.root_id:
            return
        if method == "turn/completed":
            if self.root_completed:
                self.invalid = True
                return
            turn = params.get("turn")
            self.root_completed = (isinstance(turn, dict) and bool(self.turn_id)
                                   and turn.get("id") == self.turn_id and turn.get("status") == "completed")
            return
        item = params.get("item")
        if not isinstance(item, dict):
            self.invalid = True
            return
        if item.get("type") != "subAgentActivity":
            return
        if self.root_completed:
            self.invalid = True
            return
        if not self.turn_id or params.get("turnId") != self.turn_id:
            self.invalid = True
            return
        child, path, kind = item.get("agentThreadId"), item.get("agentPath"), item.get("kind")
        if (not isinstance(child, str) or not child or child == self.root_id
                or not isinstance(path, str) or not path.startswith("/root/")
                or not path[len("/root/"):] or "/" in path[len("/root/"):]
                or not isinstance(kind, str)
                or kind not in {"started", "completed", "interacted", "interrupted"}
                or (child in self.paths and self.paths[child] != path)):
            self.invalid = True
            return
        if kind == "started":
            self.paths[child] = path
            self.started.add(child)
        elif kind == "completed" and child in self.started:
            self.completed.add(child)
        elif kind == "interrupted":
            self.completed.discard(child)

    def child(self) -> str | None:
        matched = self.started & self.completed
        return next(iter(matched)) if len(matched) == 1 and self.root_completed and not self.invalid else None

    def verify_history(self, child_id: str, response: object) -> bool:
        if child_id != self.child() or not isinstance(response, dict):
            return False
        rows = response.get("data")
        if (not isinstance(rows, list) or len(rows) != 1 or response.get("nextCursor") is not None
                or not isinstance(rows[0], dict) or rows[0].get("status") != "completed"):
            return False
        items = rows[0].get("items")
        if not isinstance(items, list) or not items or not all(isinstance(item, dict) for item in items):
            return False
        final = items[-1]
        return (final.get("type") == "agentMessage" and isinstance(final.get("text"), str)
                and final["text"].strip() == self.marker)


def run_probe(scratch: Path, timeout: int = 120) -> dict:
    executable = shutil.which("codex")
    if not executable:
        return {"status": "unavailable", "reason": "codex_not_found"}
    if not safe_scratch(scratch):
        return {"status": "unavailable", "reason": "scratch_not_isolated"}
    try:
        version_run = subprocess.run([executable, "--version"], stdin=subprocess.DEVNULL,
                                     capture_output=True, text=True, timeout=10, check=False)
        version = version_run.stdout.strip() if version_run.returncode == 0 else "unavailable"
        if not version.startswith("codex-cli ") or len(version) > 100 or "\n" in version:
            version = "unavailable"
    except (OSError, subprocess.TimeoutExpired):
        version = "unavailable"

    if version == "unavailable":
        return {"status": "unavailable", "reason": "codex_version_unavailable"}

    marker = "APP_SERVER_PROBE_" + secrets.token_hex(8)
    report = {"status": "unverified", "version": version, "persisted_session": False,
              "child_started_and_completed": False, "child_history_verified": False,
              "root_turn_completed": False, "workdir_cleanup_ok": True,
              "not_verified": ["permission_enforcement", "reviewer_independence", "ci_binding", "child_recovery"]}
    scratch = scratch.resolve()
    try:
        with tempfile.TemporaryDirectory(prefix="apipe-app-server-", dir=scratch, ignore_cleanup_errors=True) as work:
            work_path = Path(work).resolve()
            if work_path.parent != scratch:
                return {**report, "reason": "invalid_workdir"}
            proc = None
            reader = None
            try:
                proc = subprocess.Popen([executable, "app-server", "--enable", "multi_agent"], cwd=work,
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                        text=True, encoding="utf-8", errors="replace", bufsize=1)
                event_queue: queue.Queue = queue.Queue()

                def read_lines():
                    for line in proc.stdout:
                        try:
                            event_queue.put(json.loads(line))
                        except (ValueError, TypeError):
                            event_queue.put({"_malformed": True})
                    event_queue.put(None)

                reader = threading.Thread(target=read_lines, daemon=True)
                reader.start()

                def send(method, params, request_id=None):
                    obj = {"method": method, "params": params}
                    if request_id is not None:
                        obj["id"] = request_id
                    proc.stdin.write(json.dumps(obj) + "\n")
                    proc.stdin.flush()

                send("initialize", {"clientInfo": {"name": "apipe_probe", "title": "Pipeline delegation probe",
                                                     "version": "0.1.0"},
                                    "capabilities": {"experimentalApi": True}}, 1)
                deadline = time.monotonic() + timeout
                evidence = None
                requested_child = None
                while time.monotonic() < deadline:
                    try:
                        msg = event_queue.get(timeout=min(1.0, max(0.001, deadline - time.monotonic())))
                    except queue.Empty:
                        continue
                    if msg is None or not isinstance(msg, dict) or msg.get("_malformed"):
                        break
                    if "error" in msg:
                        break
                    if msg.get("id") == 1 and "result" in msg:
                        send("initialized", {})
                        send("thread/start", {"cwd": work, "approvalPolicy": "never", "sandbox": "read-only",
                             "ephemeral": False, "developerInstructions": "For this synthetic request, explicitly "  # g0:allow:secrets #130 synthetic instructions
                             "spawn one subagent and wait. Do not use file, network, or other tools."}, 2)
                    elif msg.get("id") == 2 and "result" in msg:
                        report["persisted_session"] = True
                        result = msg["result"]
                        if not isinstance(result, dict) or not isinstance(result.get("thread"), dict):
                            break
                        thread = result["thread"]
                        root_id = thread.get("id")
                        if not isinstance(root_id, str) or not root_id or thread.get("ephemeral") is not False:
                            break
                        evidence = Evidence(root_id, marker)
                        send("turn/start", {"threadId": root_id, "approvalPolicy": "never",
                             "sandboxPolicy": {"type": "readOnly"}, "input": [{"type": "text", "text":
                             f"Delegate to one subagent. Ask it to return exactly {marker}. Wait for its result. "
                             "Do not read or write files or use network tools."}]}, 3)
                    elif msg.get("id") == 3 and "result" in msg:
                        result = msg["result"]
                        turn = result.get("turn") if isinstance(result, dict) else None
                        turn_id = turn.get("id") if isinstance(turn, dict) else None
                        if not evidence or not isinstance(turn_id, str) or not turn_id:
                            break
                        evidence.turn_id = turn_id
                    elif msg.get("id") == 4 and "result" in msg:
                        if evidence and requested_child:
                            report["child_history_verified"] = evidence.verify_history(requested_child, msg["result"])
                        break
                    if evidence:
                        evidence.accept(msg)
                        if (msg.get("method") == "turn/completed" and isinstance(msg.get("params"), dict)
                                and msg["params"].get("threadId") == evidence.root_id):
                            requested_child = evidence.child()
                            report["root_turn_completed"] = evidence.root_completed
                            report["child_started_and_completed"] = requested_child is not None
                            if not requested_child:
                                break
                            send("thread/turns/list", {"threadId": requested_child, "itemsView": "full", "limit": 10}, 4)
                    if "id" in msg and msg.get("method"):
                        proc.stdin.write(json.dumps({"id": msg["id"], "error": {"code": -32000,
                                         "message": "probe does not authorize actions"}}) + "\n")
                        proc.stdin.flush()
                if report["child_history_verified"]:
                    report["status"] = "observed"
            finally:
                if proc is not None:
                    if proc.poll() is None:
                        proc.terminate()
                        try:
                            proc.wait(timeout=5)
                        except subprocess.TimeoutExpired:
                            proc.kill()
                            proc.wait(timeout=5)
                    if proc.stdin:
                        proc.stdin.close()
                    if reader is not None:
                        reader.join(timeout=1)
                    if reader is not None and reader.is_alive():
                        report["status"] = "unverified"
                        report["reason"] = "reader_not_stopped"
                    elif proc.stdout:
                        proc.stdout.close()
        report["workdir_cleanup_ok"] = not work_path.exists()
        if not report["workdir_cleanup_ok"]:
            report["status"] = "unverified"
            report["reason"] = "workdir_cleanup_failed"
    except (OSError, subprocess.SubprocessError, KeyError, TypeError, ValueError):
        report["status"] = "unverified"
        report["workdir_cleanup_ok"] = False
        report["reason"] = "probe_execution_failed"
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="make an opt-in provider call with existing authentication")
    parser.add_argument("--scratch", type=Path, help="existing writable directory outside a repository")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args()
    if not args.run:
        parser.print_help()
        return 0
    if args.scratch is None or args.timeout < 1:
        parser.error("--run requires --scratch and a positive --timeout")
    report = run_probe(args.scratch, args.timeout)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "observed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
