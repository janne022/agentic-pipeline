"""Read-only verification of a posted review against kanban run provenance."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path


class ProvenanceError(Exception):
    """Review provenance is absent, malformed, or unreadable."""


# Run outcomes that end a run without producing any verdict on the card.
DEAD_RUN_OUTCOMES = frozenset({"rate_limited", "crashed", "timed_out", "spawn_failed",
                               "gave_up", "reclaimed"})


def _pr_matches(value: object, repo: str, number: int) -> bool:
    text = str(value or "")
    if text.isdigit():
        return int(text) == number
    m = re.fullmatch(r"(?:https://github\.com/|github\.com/)?([\w.-]+/[\w.-]+)(?:/pull/|#)(\d+)", text)
    return bool(m and m.group(1).lower() == repo.lower() and int(m.group(2)) == number)


def _object(raw: str | None, label: str) -> dict:
    try:
        value = json.loads(raw or "{}")
    except (TypeError, json.JSONDecodeError) as exc:
        raise ProvenanceError(f"malformed {label}") from exc
    if not isinstance(value, dict):
        raise ProvenanceError(f"malformed {label}")
    return value


def trusted_review(repo: str, number: int, head: str, comment: dict) -> bool:
    """Require a completed independent reviewer run bound to this comment/head/PR."""
    path = os.environ.get("HERMES_KANBAN_DB")
    if not path:
        raise ProvenanceError("HERMES_KANBAN_DB is unset")
    db = Path(path).resolve()
    if not db.is_file():
        raise ProvenanceError("HERMES_KANBAN_DB does not name a readable database")
    try:
        with sqlite3.connect(db.as_uri() + "?mode=ro", uri=True) as conn:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")  # Runs and events must describe the same snapshot.
            runs = conn.execute(
                "SELECT id, task_id, profile, status, outcome, started_at, ended_at, metadata FROM task_runs"
            ).fetchall()
            events = conn.execute(
                "SELECT id, task_id, run_id, kind, payload, created_at FROM task_events ORDER BY id"
            ).fetchall()
    except (sqlite3.Error, OSError) as exc:
        raise ProvenanceError(f"kanban provenance unreadable: {exc}") from exc
    comment_id = str(comment.get("id") or "")
    comment_url = comment.get("html_url")
    if not re.fullmatch(r"[0-9a-f]{40}", head) or (not comment_id and not comment_url):
        return False
    run_index = {}
    for run in runs:
        metadata = _object(run["metadata"], "reviewer run metadata")
        run_index[(run["task_id"], run["id"])] = (run, metadata)
    task_events = {}
    requests = {}
    for event in events:
        task_events.setdefault(event["task_id"], []).append(event)
        if event["kind"] == "review_requested":
            payload = _object(event["payload"], "review_requested event")
            if payload.get("phase") != "planner_approval":
                requests[event["task_id"]] = (event, payload)
    # Only non-lifecycle observations may intervene; unknown transitions fail closed.
    # A run that dies without a verdict (quota, crash, timeout, spawn failure) is an
    # observation, not a transition: it never says anything about the review itself.
    observations = {"commented", "attached", "attachment_removed", "claim_extended", "reprioritized",
                    "heartbeat", "spawned", "pr_acceptance", "respawn_guarded", "crashed",
                    "rate_limited", "timed_out", "spawn_failed", "terminal_worker_reaped",
                    "delivery_refused"}
    for task_id, (request, payload) in requests.items():
        implementer, reviewer = payload.get("implementer"), payload.get("reviewer")
        if (not isinstance(implementer, str) or not implementer.strip()
                or not isinstance(reviewer, str) or not reviewer.strip() or reviewer == implementer):
            continue
        origin = run_index.get((task_id, request["run_id"]))
        if origin is None:
            continue
        origin_run, _ = origin
        if (origin_run["profile"] != implementer
                or origin_run["status"] not in {"review", "review_requested"}
                or origin_run["outcome"] != "review_requested"):
            continue
        subsequent = [e for e in task_events[task_id]
                      if e["id"] > request["id"] and e["kind"] not in observations]

        def _died_without_verdict(run_id):
            # Dropping a dead run's events removes noise; it can never manufacture
            # evidence, because the accepted run still needs its own completed row.
            if run_id is None:
                return False
            candidate = run_index.get((task_id, run_id))
            return candidate is not None and candidate[0]["outcome"] in DEAD_RUN_OUTCOMES

        aborted = {e["run_id"] for e in subsequent
                   if e["kind"] in {"reclaimed", "gave_up", "unblocked"} or _died_without_verdict(e["run_id"])}
        subsequent = [e for e in subsequent if e["run_id"] not in aborted and e["kind"] not in {"reclaimed", "gave_up", "unblocked"}]
        edits = [e for e in subsequent if e["kind"] == "edited"]
        subsequent = [e for e in subsequent if e["kind"] != "edited"]
        planner_handoff = (
            len(subsequent) >= 2 and subsequent[1]["kind"] == "review_requested"
            and _object(subsequent[1]["payload"], "planner handoff").get("phase") == "planner_approval"
        )
        if planner_handoff:
            final = _object(subsequent[1]["payload"], "planner handoff")
            if final.get("reviewer") != "planner" or final.get("implementer") != implementer:
                continue
            # The QA receipt remains valid during its explicit planner-only successor.
            if any(e["kind"] not in {"claimed", "completed", "delivery_refused", "timed_out"}
                   or run_index.get((task_id, e["run_id"]), ({"profile": None}, {}))[0]["profile"] != "planner"
                   for e in subsequent[2:]):
                continue
            subsequent = subsequent[:2]
        expected = ["claimed", "review_requested"] if planner_handoff else ["claimed", "completed"]
        if [e["kind"] for e in subsequent] != expected:
            continue
        claim, completion = subsequent
        try:
            valid_edits = all(
                e["run_id"] == completion["run_id"] and e["id"] > completion["id"]
                and type(e["created_at"]) is int and e["created_at"] >= completion["created_at"]
                and isinstance(fields := _object(e["payload"], "receipt edit").get("fields"), list)
                and all(isinstance(field, str) for field in fields)
                and "metadata" in fields and set(fields) <= {"metadata", "summary", "result"}
                for e in edits
            )
        except ProvenanceError:
            valid_edits = False
        if not valid_edits:
            continue
        claimed = _object(claim["payload"], "review claimed event")
        _object(completion["payload"], "review completed event")
        run_id = claim["run_id"]
        if (type(run_id) is not int or type(claimed.get("run_id")) is not int
                or claimed["run_id"] != run_id or claimed.get("source_status") != "review"
                or run_id == request["run_id"] or completion["run_id"] != run_id):
            continue
        linked = [e for e in task_events[task_id]
                  if e["run_id"] == run_id and e["kind"] in {"claimed", "completed", "review_requested"}]
        if len(linked) != 2:
            continue
        candidate = run_index.get((task_id, run_id))
        if candidate is None:
            continue
        run, metadata = candidate
        if run["profile"] != reviewer or run["status"] != ("review" if planner_handoff else "done") or run["outcome"] != "completed":
            continue
        times = (origin_run["started_at"], origin_run["ended_at"], request["created_at"],
                 run["started_at"], claim["created_at"], run["ended_at"], completion["created_at"])
        if any(type(t) is not int for t in times) or list(times) != sorted(times):
            continue
        if not _pr_matches(metadata.get("published_pr"), repo, number) or metadata.get("reviewed_head") != head:
            continue
        if comment_url and metadata.get("review_comment_url") != comment_url:
            continue
        if comment_id and str(metadata.get("review_comment_id", "")) != comment_id:
            continue
        return True
    return False
