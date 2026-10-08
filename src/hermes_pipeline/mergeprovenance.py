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
    m = re.search(r"(?:github\.com/)?([\w.-]+/[\w.-]+)(?:/pull/|#)(\d+)", text)
    return bool(m and m.group(1).lower() == repo.lower() and int(m.group(2)) == number)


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
            runs = conn.execute(
                "SELECT id, task_id, profile, metadata FROM task_runs "
                "WHERE status='done' AND outcome='completed' AND ended_at IS NOT NULL"
            ).fetchall()
            events = conn.execute(
                "SELECT task_id, run_id, payload FROM task_events WHERE kind='review_requested'"
            ).fetchall()
    except (sqlite3.Error, OSError) as exc:
        raise ProvenanceError(f"kanban provenance unreadable: {exc}") from exc
    comment_id = str(comment.get("id", ""))
    comment_url = comment.get("html_url")
    if not comment_id and not comment_url:
        return False
    run_index = {}
    for run_id, task_id, profile, raw in runs:
        try:
            metadata = json.loads(raw or "{}")
        except (TypeError, json.JSONDecodeError) as exc:
            raise ProvenanceError("malformed reviewer run metadata") from exc
        if not isinstance(metadata, dict):
            raise ProvenanceError("malformed reviewer run metadata")
        run_index.setdefault(task_id, {})[run_id] = (profile, metadata)
    for task_id, event_run_id, raw in events:
        try:
            payload = json.loads(raw or "{}")
        except (TypeError, json.JSONDecodeError) as exc:
            raise ProvenanceError("malformed review_requested event") from exc
        if not isinstance(payload, dict):
            raise ProvenanceError("malformed review_requested event")
        implementer, reviewer = payload.get("implementer"), payload.get("reviewer")
        if not isinstance(implementer, str) or not isinstance(reviewer, str) or reviewer == implementer:
            continue
        run = run_index.get(task_id, {}).get(event_run_id)
        if run is None:
            continue
        profile, metadata = run
        if profile != reviewer or not _pr_matches(metadata.get("published_pr"), repo, number):
            continue
        if metadata.get("reviewed_head") != head:
            continue
        if comment_url and metadata.get("review_comment_url") == comment_url:
            return True
        if comment_id and str(metadata.get("review_comment_id", "")) == comment_id:
            return True
    return False
