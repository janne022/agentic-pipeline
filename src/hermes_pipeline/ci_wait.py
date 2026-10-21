"""Opt-in CI wait transitions backed by Hermes' public scheduled-wait API."""
from __future__ import annotations

import json
import os
import re
import time
from urllib.parse import urlparse

from .ci_verdict import verdict


def _native():
    from hermes_cli import kanban_db_connect as connect
    from hermes_cli import kanban_db_scheduled_wait as waits
    return connect, waits


def begin(task_id: str, pr_url: str, reviewer: str, *, delay: int = 300) -> dict:
    match = re.fullmatch(r"https://github\.com/([^/]+/[^/]+)/pull/(\d+)/?", pr_url)
    if not match:
        raise ValueError("PR URL must be https://github.com/OWNER/REPO/pull/NUMBER")
    repo, number = match.group(1), int(match.group(2))
    current = verdict(repo, number)
    if current["state"] == "auth_error" or current["state"] == "transient_error":
        return current
    connect, waits = _native()
    conn = connect.connect()
    try:
        task = conn.execute("SELECT current_run_id, assignee FROM tasks WHERE id=?", (task_id,)).fetchone()
        if not task or not task["current_run_id"]:
            raise ValueError("CI wait must begin from the task's active owned run")
        event_id = waits.begin_scheduled_wait(
            conn, task_id, expected_run_id=int(task["current_run_id"]), caller=task["assignee"],
            consumer={"pr": number, "repo": repo, "url": pr_url,
                      "head": current["head"], "base": current["base"]},
            due_at=int(time.time()) + max(60, delay), reviewer=reviewer,
        )
        return {"started": event_id is not None, "event_id": event_id, "state": current["state"]}
    finally:
        conn.close()


def tick(*, limit: int = 20) -> dict:
    limit = max(1, min(int(limit), 20))
    connect, waits = _native()
    conn = connect.connect()
    results = []
    try:
        now = int(time.time())
        tasks = conn.execute(
            "SELECT t.* FROM tasks AS t "
            "WHERE t.status='scheduled' AND EXISTS ("
            "SELECT 1 FROM task_events AS e WHERE e.task_id=t.id "
            "AND e.kind='scheduled_wait' AND e.id=("
            "SELECT MAX(latest.id) FROM task_events AS latest "
            "WHERE latest.task_id=t.id AND latest.kind='scheduled_wait')"
            ") ORDER BY t.id LIMIT ?", (limit,)
        ).fetchall()
        for task in tasks:
            event = conn.execute("SELECT * FROM task_events WHERE task_id=? AND kind='scheduled_wait' ORDER BY id DESC LIMIT 1", (task["id"],)).fetchone()
            if event is None:
                continue
            try:
                payload = json.loads(event["payload"])
                if not isinstance(payload, dict) or payload.get("version") != 1 or int(payload.get("due_at", 0)) > now:
                    continue
                consumer = payload["consumer"]
                if not isinstance(consumer, dict):
                    continue
                repo, number = consumer["repo"], int(consumer["pr"])
                receipt = verdict(repo, number)
                if receipt["head"] != consumer["head"] or receipt["base"] != consumer["base"]:
                    receipt = {"state": "pending", "diagnostic": "PR head/base changed; fresh wait required"}
                state = receipt["state"]
                applied = waits.apply_scheduled_wait_result(
                    conn, task["id"], expected_event_id=int(event["id"]),
                    generation=int(payload["generation"]),
                    verdict={"pending": "pending", "transient_error": "transient",
                             "failed": "failed", "passed": "passed",
                             "auth_error": "auth_error"}.get(state, "pending"),
                    expected_snapshot=dict(task), caller=task["assignee"],
                    retry_at=now + int(receipt.get("retry_after") or 60),
                    reviewer=payload.get("reviewer"),
                    error=json.dumps({"diagnostic": receipt.get("diagnostic"),
                                      "failed_jobs": receipt.get("failed_jobs", []),
                                      "runs": receipt.get("runs", []), "checks": receipt.get("checks", [])},
                                     sort_keys=True)[:4000] if state == "failed" else receipt.get("diagnostic"),
                )
                if applied:
                    results.append({"task": task["id"], "state": state})
            except (AttributeError, KeyError, TypeError, ValueError, json.JSONDecodeError):
                continue
    finally:
        conn.close()
    return {"processed": len(results), "results": results}


def main(argv=None) -> int:
    import argparse
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="operation", required=True)
    start = sub.add_parser("begin")
    start.add_argument("task_id")
    start.add_argument("pr_url")
    start.add_argument("--reviewer", required=True)
    start.add_argument("--delay", type=int, default=300)
    run = sub.add_parser("tick")
    run.add_argument("--limit", type=int, default=20)
    run.add_argument("--json", action="store_true")
    run.add_argument("--quiet", action="store_true")
    observe = sub.add_parser("observe")
    observe.add_argument("repo")
    observe.add_argument("number", type=int)
    args = parser.parse_args(argv)
    if args.operation == "observe":
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo) or args.number < 1:
            parser.error("observe requires OWNER/REPO and a positive PR number")
        print(json.dumps(verdict(args.repo, args.number), sort_keys=True))
        return 0
    result = begin(args.task_id, args.pr_url, args.reviewer, delay=args.delay) if args.operation == "begin" else tick(limit=args.limit)
    if not (args.operation == "tick" and args.quiet and result["processed"] == 0):
        print(json.dumps(result, sort_keys=True))
    return 0
