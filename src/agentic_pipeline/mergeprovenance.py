"""Read-only verification of a posted review against kanban run provenance."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from pathlib import Path


class ProvenanceError(Exception):
    """Review provenance is absent, malformed, or unreadable."""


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


def _planner_tail_ok(subsequent, run_index, task_id, planner_claims, index, event) -> bool:
    """True when ``event`` (position ``index`` after the two handoff events) is
    planner retry noise that does not change the completed QA verdict."""
    if event["kind"] == "gave_up" and event["run_id"] is None:
        return index > 0 and subsequent[2:][index - 1]["kind"] == "timed_out"
    run = run_index.get((task_id, event["run_id"]))
    return (run is not None and run[0]["profile"] == "planner" and
            (event["kind"] in {"claimed", "completed", "delivery_refused"} or
             event["kind"] == "timed_out" and event["run_id"] in planner_claims
             and run[0]["outcome"] == "timed_out"))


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
    observations = {"commented", "attached", "attachment_removed", "claim_extended", "reprioritized",
                    "heartbeat", "spawned", "pr_acceptance", "model_override_set", "reasoning_effort_set"}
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
        # The local native reaper only terminates a worker for an already-ended
        # run. Do not generalize this to crashes, timeouts, or other transitions.
        def is_completed_reviewer_reap(event):
            if event["kind"] != "terminal_worker_reaped" or type(event["run_id"]) is not int:
                return False
            prior = run_index.get((task_id, event["run_id"]))
            completions = [e for e in subsequent if e["run_id"] == event["run_id"]
                           and e["kind"] == "completed" and e["id"] < event["id"]]
            if prior is None or len(completions) != 1:
                return False
            run = prior[0]
            if (run["profile"] != reviewer or run["outcome"] != "completed"
                    or run["status"] not in {"done", "review"}
                    or type(run["ended_at"]) is not int or type(event["created_at"]) is not int
                    or type(completions[0]["created_at"]) is not int
                    or event["created_at"] < max(run["ended_at"], completions[0]["created_at"])):
                return False
            try:
                evidence = _object(event["payload"], "terminal worker reap")
            except ProvenanceError:
                return False
            fingerprint = evidence.get("worker_started_at")
            return (type(evidence.get("pid")) is int and evidence["pid"] > 0
                    and type(evidence.get("prev_pid")) is int
                    and evidence.get("prev_pid") == evidence["pid"]
                    and ((isinstance(fingerprint, str) and bool(fingerprint.strip()))
                         or (type(fingerprint) is int and fingerprint > 0))
                    and evidence.get("host_local") is True
                    and evidence.get("termination_attempted") is True
                    and evidence.get("terminated") is True)

        subsequent = [e for e in subsequent if not is_completed_reviewer_reap(e)]
        # A failed attempt cannot contribute a verdict; preserve any other
        # events attached to it so invalidating transitions remain visible.
        failed_ignored = set()
        for event in subsequent:
            if event["kind"] not in {"crashed", "rate_limited", "timed_out", "spawn_failed"}:
                continue
            rid = event["run_id"]
            prior = run_index.get((task_id, rid))
            linked = [e for e in subsequent if e["run_id"] == rid]
            if (prior is None or prior[0]["profile"] != reviewer or prior[0]["outcome"] != event["kind"]
                    or len(linked) != 2 or linked[0]["kind"] != "claimed" or linked[1]["id"] != event["id"]
                    or not any(e["id"] > event["id"] and e["kind"] == "claimed" and e["run_id"] != rid
                               for e in subsequent)):
                continue
            try:
                claim_payload = _object(linked[0]["payload"], "failed review claim")
            except ProvenanceError:
                continue
            if (type(rid) is int and type(claim_payload.get("run_id")) is int
                    and claim_payload["run_id"] == rid and claim_payload.get("source_status") == "review"):
                failed_ignored.update((linked[0]["id"], event["id"]))
        subsequent = [e for e in subsequent if e["id"] not in failed_ignored]
        # A reclaimed review attempt with no verdict is not a review. Discard only
        # its own claim and immediately following scheduler recovery events.
        ignored = set()
        for pos, event in enumerate(subsequent):
            if event["kind"] != "reclaimed":
                continue
            rid = event["run_id"]
            prior = run_index.get((task_id, rid))
            claims = [e for e in subsequent[:pos] if e["run_id"] == rid]
            if (prior is None or prior[0]["profile"] != reviewer or prior[0]["outcome"] != "reclaimed"
                    or len(claims) != 1 or claims[0]["kind"] != "claimed"):
                continue
            ignored.update((claims[0]["id"], event["id"]))
            for recovery in subsequent[pos + 1:]:
                if recovery["kind"] not in {"gave_up", "unblocked"} or recovery["run_id"] is not None:
                    break
                ignored.add(recovery["id"])
        subsequent = [e for e in subsequent if e["id"] not in ignored]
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
            # Planner retries do not change the completed QA verdict; only a
            # planner-owned timeout paired with its claim may be ignored.
            planner_claims = {e["run_id"] for e in subsequent[2:] if e["kind"] == "claimed"
                              and run_index.get((task_id, e["run_id"]), ({"profile": None}, {}))[0]["profile"] == "planner"}
            if not all(_planner_tail_ok(subsequent, run_index, task_id, planner_claims, index, event)
                       for index, event in enumerate(subsequent[2:])):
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
