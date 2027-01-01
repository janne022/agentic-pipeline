"""Experimental local board for controller feature cards.

Start explicitly with ``python -m agentic_pipeline.local_board --db PATH``.
The board only creates features and edits card metadata; lifecycle authority
remains with the controller and current CI/review fields are not verified here.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import sys
import tempfile
from urllib.parse import parse_qs, unquote, urlsplit

from .controller import Controller, ControllerError
from .traceability import TraceError, build_ledger

PAGE = Path(__file__).with_name("local_board.html")
WIDGET_PAGE = Path(__file__).with_name("local_widget.html")
MAX_BODY = 65536


def _validate_create(data: dict) -> None:
    """Reject create inputs a token-holding local client could use to point at arbitrary paths."""
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", data["repository"]):
        raise ControllerError("invalid_repository", "$.repository", "owner/name", data["repository"])
    raw = data["worktree_path"]
    if ("\x00" in raw or not os.path.isabs(raw)
            or ".." in raw.replace(chr(92), "/").split("/")):
        raise ControllerError("invalid_worktree_path", "$.worktree_path",
                              "absolute path without '..' segments", raw)
    if not os.path.isdir(raw):
        raise ControllerError("invalid_worktree_path", "$.worktree_path", "existing directory", raw)


#: The only lifecycle requests a human may make from the board. Approve, merge,
#: release and cancel are deliberately absent: they stay with trusted roles.
BOARD_ACTIONS = ("checkpoint", "block", "request-verification")
_ACTION_PATH = re.compile(r"/api/cards/([^/]+)/actions/([^/]+)")
_ACTION_KEYS = {"milestone_id", "expected_revision", "idempotency_key"}


def _request_transition(controller: Controller, feature_id: str, action: str, data: dict) -> dict:
    """Ask the controller for one permitted transition; it stays the authority on whether it happens.

    The lease and head are read from the controller here, so the browser never holds lease ids."""
    keys = _ACTION_KEYS | ({"reason"} if action == "block" else set())
    if set(data) != keys:
        raise ValueError
    milestone_id, revision, key = data["milestone_id"], data["expected_revision"], data["idempotency_key"]
    if not all(isinstance(v, str) and v.strip() for v in (milestone_id, key)):
        raise ValueError
    if type(revision) is not int or (action == "block" and (
            not isinstance(data["reason"], str) or not data["reason"].strip())):
        raise ValueError
    state = controller.get_feature(feature_id)
    leases = [lease for lease in state["active_leases"] if lease["milestone_id"] == milestone_id]
    if len(leases) != 1:
        raise ControllerError("no_active_lease", "$.milestone_id", "milestone with one active run", milestone_id)
    lease_id, head = leases[0]["lease_id"], state["head_sha"]
    if action == "checkpoint":
        return controller.record_checkpoint(
            feature_id, milestone_id, lease_id=lease_id, head_sha=head, changed_paths=[], tests_run=[],
            open_criteria=["checkpoint requested from board"], owned_resources=[], next_command=[],
            expected_revision=revision, idempotency_key=key, actor_role="human-board")
    if action == "block":
        reason = data["reason"].strip()
        return controller.handle_native_compatibility_request(
            feature_id, milestone_id, native_action="kanban_block", lease_id=lease_id, head_sha=head,
            reason=reason, external_prerequisite=reason, expected_revision=revision, idempotency_key=key,
            actor_role="human-board")["state"]
    return controller.request_milestone_verification(
        feature_id, milestone_id, lease_id=lease_id, head_sha=head, summary="Verification requested from board",
        expected_revision=revision, idempotency_key=key, actor_role="human-board")


_ERROR_STATUS = {
    "stale_revision": 409,
    "idempotency_payload_conflict": 409,
    "feature_already_exists": 409,
}
_DEFAULT_ERROR_STATUS = 400


def board_error_reply(exc: ControllerError, *, read: bool) -> tuple[int, dict]:
    """Map a controller error to the board's single (status, body) table.

    Reads hide the cause behind 404 so card ids cannot be probed; writes expose the code."""
    if read:
        return 404, {"error": "not_found"}
    return _ERROR_STATUS.get(exc.code, _DEFAULT_ERROR_STATUS), {"error": exc.code, "message": exc.required_action}


def _traceability_summary(controller, feature_id):
    """Read-only ledger counts per status (verified/missing/stale/unsupported), or None if unreadable."""
    try:
        return build_ledger(controller.db_path, feature_id)["summary"]
    except (TraceError, KeyError, TypeError, ValueError, AttributeError):
        return None


def board_feature(state, controller):
    """Return only controller fields needed by the board, never lease IDs."""
    feature = {key: state[key] for key in (
        "feature_id", "repository", "feature_state", "ci_state", "qa_state", "revision"
    )}
    feature["card"] = {key: state["card"][key] for key in ("title", "description")}
    feature["feature_dependencies"] = state["feature_dependencies"]
    feature["next_safe_action"] = state["next_safe_action"]
    feature["worktree_hold"] = state["worktree_hold"]
    feature["verification_unavailable_reason"] = state["verification_unavailable_reason"]
    direction = controller.get_product_direction(state["feature_id"])
    feature["product_direction"] = {key: direction[key] for key in (
        "required", "state", "current_artifact_hash", "approved_artifact_hash", "approver", "approved_at",
        "approved_for_feature"
    )}
    feature["dependency_editable"] = state["feature_state"] == "DRAFT" and state["counters"]["worker_attempts"] == 0
    feature["dependency_add_blocked"] = controller.dependency_add_blocked(state["feature_id"])
    feature["traceability"] = _traceability_summary(controller, state["feature_id"])
    feature["milestones"] = {
        key: {field: milestone[field] for field in ("id", "ordinal", "state", "depends_on")}
        for key, milestone in state["milestones"].items()
    }
    feature["active_leases"] = [
        {field: lease[field] for field in ("milestone_id", "worker_id", "run_id")}
        for lease in state["active_leases"]
    ]
    return feature


HISTORY_DEFAULT_LIMIT = 200
HISTORY_MAX_LIMIT = 1000
_INVALID = object()


def _query_int(query: dict, name: str, *, default):
    """One non-negative ASCII integer query value; ``_INVALID`` (or None for limit's default path) if malformed."""
    values = query.get(name)
    if values is None:
        return default
    if len(values) != 1 or not re.fullmatch(r"[0-9]{1,18}", values[0]):
        return _INVALID if name != "limit" else None
    return int(values[0])


def board_event(event):
    """Return the read-only history fields; lease ids, idempotency keys and details stay private."""
    return {key: event[key] for key in (
        "seq", "event_type", "occurred_at", "actor_role", "milestone_id", "run_id", "new_revision"
    )}


#: A run with no recorded progress for this long is shown as stalled (#748).
STALL_AFTER_SECONDS = 20 * 60
#: This many schedule requests in a row that selected nothing, with no worker lease, are a stall at once.
EMPTY_SCHEDULES_STALL = 3
WIDGET_EVENT_WINDOW = 1000
WIDGET_EVENTS_SHOWN = 5
WIDGET_OTHERS_SHOWN = 10

WIDGET_STEPS = (("worker", "Worker"), ("verification", "Verification"), ("ci", "CI"),
                ("review", "Review"), ("merge", "Merge"))
_CLOSED_STATES = {"LANDED_VERIFIED": "Merged", "CANCELLED": "Cancelled", "SUPERSEDED": "Superseded"}
_STATE_STEP = {"INTEGRATION_READY": "ci", "CI_WAIT": "ci", "QA_READY": "review", "QA_DEFECTS": "review",
               "QA_APPROVED": "merge", "MERGE_READY": "merge", "MERGING": "merge", "MERGE_RETRY": "merge",
               "LANDED_VERIFIED": "merge"}
_OWNER_STATES = {
    "DRAFT": "The contract is not approved yet.",
    "CONTRACT_APPROVED": "The contract is approved but the feature has not been made ready.",
    "PAUSED": "The feature is paused.",
    "BLOCKED_EXTERNAL": "The feature is blocked on something outside the pipeline.",
    "QA_APPROVED": "Review is recorded as approved and no merge is recorded. Merge it yourself and run apipe run "
                   "again, which records it; with release.auto_merge on, apipe run merges it.",
    "MERGE_READY": "The feature is recorded as ready to merge. The merge is your decision.",
}
#: Events that repeat without moving the run on, so they never reset the stall clock.
_NOT_PROGRESS = ("RUN_TRACE_NOTE", "FEATURE_CARD_UPDATED", "FINAL_QA_REFUSED")
_EVENT_TEXT = {
    "FEATURE_CREATED": "Feature created",
    "FEATURE_CARD_UPDATED": "Title or description edited",
    "CONTRACT_APPROVED": "Contract approved",
    "MODEL_ROUTED": "Model chosen for the worker",
    "MODEL_DISPATCH_ROUTED": "Worker dispatch recorded",  # g0:allow:secrets #748 public event names and test sentinels
    "MILESTONE_SCHEDULED": "Milestone scheduled",
    "MILESTONE_LEASE_ACQUIRED": "Worker took the milestone",  # g0:allow:secrets #748 public event names and test sentinels
    "MILESTONE_LEASE_EXPIRED": "Worker lease expired",  # g0:allow:secrets #748 public event names and test sentinels
    "MILESTONE_CHECKPOINTED": "Worker saved a checkpoint",  # g0:allow:secrets #748 public event names and test sentinels
    "RUN_EXITED_WITHOUT_TERMINAL": "Worker run ended without a result",  # g0:allow:secrets #748 public event names and test sentinels
    "REQUEST_MILESTONE_VERIFICATION": "Verification requested",  # g0:allow:secrets #748 public event names and test sentinels
    "MILESTONE_VERIFIED": "Milestone verified",
    "EVIDENCE_INVALIDATED_BY_MUTATION": "Source changed; earlier evidence dropped",  # g0:allow:secrets #748 public event names and test sentinels
    "CI_NOTIFICATION_PROCESSED": "CI result recorded",  # g0:allow:secrets #748 public event names and test sentinels
    "FINAL_QA_ELIGIBLE": "Ready for review",
    "FINAL_QA_REFUSED": "Review admission refused",
    "REVIEW_APPROVED": "Review approved",
    "REVIEW_INCONCLUSIVE": "Review inconclusive",
    "SUBSTANTIVE_DEFECT_RECORDED": "Review found defects",  # g0:allow:secrets #748 public event names and test sentinels
    "REPAIR_RECORDED": "Repair recorded",
    "TARGETED_VERIFICATION_RECORDED": "Repair approved by review",  # g0:allow:secrets #748 public event names and test sentinels
    "TARGETED_VERIFICATION_FAILED": "Repair rejected by review",  # g0:allow:secrets #748 public event names and test sentinels
    "RELEASE_MERGE_REQUESTED": "Merge requested",
    "RELEASE_MERGED": "Merge recorded",
    "RELEASE_MERGE_REFUSED": "Merge refused",
    "RELEASE_UNMERGED_RESOLVED": "Merge resolved as not done",
    "LANDING_VERIFIED": "Landing verified",
    "BLOCKED_EXTERNAL": "Blocked on an external prerequisite",
}


def _parse_time(value):
    try:
        parsed = datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _hold_fact(hold):
    """The controller's worktree hold as a neutral record. It is set as soon as a worker lease is released (the
    board has no process supervisor), so it is no reason to act and no sign that a process runs."""
    if "active lease" in hold:
        return "The controller records an active lease on an overlapping worktree."
    if "history" in hold:
        return "The controller records a worktree hold because this database has unknown verifier history."
    return "The controller still records the worktree as held by an earlier worker."


def _empty_schedule(event):
    return event["event_type"] == "MILESTONE_SCHEDULED" and not event["milestone_id"]


def _last_progress(events):
    """The newest event that moved the run on (oldest first input), and the empty schedules after it."""
    last, scheduled = None, None
    empty = 0
    for event in events:
        if _empty_schedule(event):
            empty += 1
            continue
        if event["event_type"] in _NOT_PROGRESS or event.get("ignored"):
            continue
        if event["event_type"] == "MILESTONE_SCHEDULED":
            if scheduled == event["milestone_id"]:
                continue  # the same milestone again with nothing in between
            scheduled = event["milestone_id"]
        else:
            scheduled = None
        last, empty = event, 0
    return last, empty


def _duration(seconds):
    minutes = int(seconds // 60)
    if minutes < 60:
        return f"{minutes} min"
    hours, minutes = divmod(minutes, 60)
    if hours < 48:
        return f"{hours} h {minutes} min"
    return f"{hours // 24} days"


def widget_state(feature, events, now):
    """What the widget says about one feature: step, verdict and why. Pure: no database, no clock.

    ``feature`` is a ``board_feature`` result, ``events`` are ``board_event`` results oldest first
    and ``now`` is an aware datetime. Optional: ``feature["lease_expires_at"]`` (epoch seconds, the latest
    active lease) and ``event["ignored"]`` (journaled, but it changed nothing). ``verdict`` is ``moving``, ``waiting``, ``stalled``,
    ``owner`` or ``finished``. It reports records only, never whether a process is alive."""
    state, ci, qa = feature["feature_state"], feature["ci_state"], feature["qa_state"]
    milestones = sorted(feature["milestones"].values(), key=lambda m: m["ordinal"])
    states = [m["state"] for m in milestones]
    leased = bool(feature["active_leases"])

    step = _STATE_STEP.get(state)
    if step is None:
        if "VERIFYING" in states:
            step = "verification"
        elif states and all(s == "VERIFIED" for s in states):
            step = "ci"
        else:
            step = "worker"
    problem = (state in ("QA_DEFECTS", "MERGE_RETRY", "BLOCKED_EXTERNAL")
               or (step == "ci" and ci in ("FAILED", "CANCELLED", "STALE"))
               or (step == "worker" and any(s in ("FAILED_RETRYABLE", "BLOCKED_EXTERNAL") for s in states)))

    progress, empty = _last_progress(events)
    # Nothing but non-progress events in the window: the last progress is older than the oldest of them.
    anchor = progress or (events[0] if events else None)
    since = _parse_time(anchor["occurred_at"]) if anchor else None
    age = max(0.0, (now - since).total_seconds()) if since else None
    if since:
        at = f"{since.astimezone(timezone.utc):%d %b %H:%M} UTC"
        lasted = f"{'at least ' if progress is None else ''}{_duration(age)} (since {at})"
        latest = f"Last progress {_duration(age)} ago, at {at}."
    else:
        lasted, latest = "an unknown time", "The time of the last progress is unknown."
    loop = (f" {empty} schedule requests since then selected no milestone." if empty > 1 else "")

    owner = None
    direction = feature.get("product_direction") or {}
    if state in _CLOSED_STATES:
        pass
    elif direction.get("required") and direction.get("state") != "approved":
        owner = "The product direction is not approved."
    elif state in _OWNER_STATES:
        owner = _OWNER_STATES[state]
    elif feature.get("feature_dependencies"):
        owner = "It depends on another feature that has no trusted completion yet."
    elif "BLOCKED_EXTERNAL" in states:
        owner = "A milestone is blocked on something outside the pipeline."

    # A leased worker records nothing until it ends: quiet is not a stall before the lease's own lifetime is over.
    working = leased and (step == "worker" or state == "QA_DEFECTS")
    expires = feature.get("lease_expires_at")
    in_lifetime = expires is not None and now.timestamp() < expires
    found = ""
    if state == "QA_DEFECTS":
        found = f"The review found defects and {'a' if leased else 'no'} repair lease is recorded. "
    overdue = age is not None and age >= STALL_AFTER_SECONDS

    if state in _CLOSED_STATES:
        verdict, headline, reason = "finished", _CLOSED_STATES[state], f"Nothing left to do. {latest}"
        problem = False
    elif owner:
        verdict, headline, reason = "owner", "Waiting for you", f"{owner} No recorded progress for {lasted}.{loop}"
    elif empty >= EMPTY_SCHEDULES_STALL and not leased:
        verdict, headline = "stalled", "Stalled"
        reason = (f"{found}No recorded progress for {lasted}. {empty} schedule requests since then selected no "
                  "milestone, and repeating them is not progress.")
    elif overdue and working and in_lifetime:
        verdict, headline = "waiting", "Quiet worker step"
        reason = (f"{found or 'A worker lease is recorded. '}A worker records nothing while it runs, so a long "
                  f"quiet time can be normal. No recorded progress for {lasted}.")
    elif overdue:
        verdict, headline = "stalled", "Stalled"
        if found:
            what = found + ("Its lifetime has passed and there has been" if leased and expires is not None
                            else "There has been")
        elif leased and step == "worker":
            what = ("A worker lease is recorded, but " + ("its lifetime has passed and " if expires is not None else "")
                    + "there has been")
        else:
            what = {"worker": "No worker lease is recorded and there has been",
                    "verification": "Verification has had", "ci": "The CI step has had",
                    "review": "The review has had", "merge": "The merge has had"}[step]
        reason = f"{what} no recorded progress for {lasted}. The limit is {_duration(STALL_AFTER_SECONDS)}.{loop}"
    elif step == "ci" and not problem and ci != "SUCCESS":
        verdict, headline = "waiting", "Waiting for CI"
        reason = f"The controller has no passing CI record yet. {latest}"
    else:
        verdict, headline, reason = "moving", "Moving", latest + loop
        if state == "QA_DEFECTS":
            headline = "Review found defects"
        elif state == "MERGE_RETRY":
            headline = "Merge retry"
        elif problem and step == "ci":
            headline = f"CI is recorded as {ci.lower()}"
        elif problem:
            headline = "Moving, after a failed attempt"

    if verdict == "stalled" and feature.get("worktree_hold"):
        reason = f"{reason} {_hold_fact(feature['worktree_hold'])}"

    current = [key for key, _ in WIDGET_STEPS].index(step)
    steps = []
    for index, (key, label) in enumerate(WIDGET_STEPS):
        if state == "LANDED_VERIFIED" or index < current:
            mark = "done"
        elif index > current:
            mark = "todo"
        elif state in ("CANCELLED", "SUPERSEDED"):
            mark = "todo"
        else:
            mark = "problem" if problem or verdict == "stalled" else "current"
        steps.append({"key": key, "label": label, "state": mark})

    return {"verdict": verdict, "headline": headline, "reason": reason, "step": step, "steps": steps,
            "since": anchor["occurred_at"] if anchor else None,
            "age_seconds": None if age is None else int(age), "worker_active": leased,
            "milestones_verified": states.count("VERIFIED"), "milestones_total": len(states),
            "ci_state": ci, "qa_state": qa}


def _event_lines(events):
    """The latest events in plain words, newest first, with repeats folded into one counted line."""
    lines = []
    for event in reversed(events):
        if event.get("ignored"):
            text = "Stale CI result ignored"
        elif _empty_schedule(event):
            text = "Asked for the next milestone; none was ready"
        else:
            text = _EVENT_TEXT.get(event["event_type"], event["event_type"].replace("_", " ").capitalize())
            if event["milestone_id"]:
                text += f" ({event['milestone_id']})"
        if lines and lines[-1]["text"] == text:
            lines[-1]["count"] += 1
        elif len(lines) == WIDGET_EVENTS_SHOWN:
            break
        else:
            lines.append({"text": text, "occurred_at": event["occurred_at"], "count": 1})
    return lines


def _pr_url(repository, number):
    if (type(number) is not int or number <= 0 or not isinstance(repository, str)
            or not re.fullmatch(r"(?!\.)[A-Za-z0-9_.-]+/(?!\.)[A-Za-z0-9_.-]+", repository)):
        return None
    return f"https://github.com/{repository}/pull/{number}"


def _widget_entry(controller, feature_id, now):
    """board_feature plus board_event, so nothing private reaches the widget payload."""
    state = controller.get_feature(feature_id)
    events = [{**board_event(e), "ignored": bool(e["details"].get("ignored"))}
              for e in controller.list_events(feature_id, limit=WIDGET_EVENT_WINDOW)]
    feature = board_feature(state, controller)
    feature["lease_expires_at"] = controller.latest_lease_end(feature_id)
    return state, feature, events, widget_state(feature, events, now)


def widget_payload(controller, now):
    """The bounded, allow-listed answer of ``GET /api/widget``. Run ids are left out: the belt's
    recovered run ids contain the lease id. A feature that cannot be read is listed as ``unreadable``,
    without the error, and the main feature is the newest readable one."""
    cards = {card["feature_id"]: card for card in controller.list_feature_cards()}
    newest = []
    for feature_id in cards:
        try:
            tail = controller.list_events(feature_id, limit=1)
            seq = tail[-1]["seq"] if tail else 0
        except Exception:  # noqa: BLE001 - one bad feature must not fail the rest
            seq = float("inf")  # listed first, so the limit cannot hide it
        newest.append((seq, feature_id))
    ordered = [feature_id for _, feature_id in sorted(newest, reverse=True)]
    main, others = None, []
    for feature_id in ordered:
        if main is not None and len(others) >= WIDGET_OTHERS_SHOWN:
            break
        try:
            state, feature, events, view = _widget_entry(controller, feature_id, now)
            entry = {"feature_id": feature_id, "title": feature["card"]["title"][:200],
                     "verdict": view["verdict"], "headline": view["headline"]}
        except Exception:  # noqa: BLE001 - one bad feature must not fail the rest
            if len(others) < WIDGET_OTHERS_SHOWN:
                others.append({"feature_id": feature_id, "title": str(cards[feature_id]["title"])[:200],
                               "verdict": "unreadable", "headline": "Cannot be read"})
            continue
        if main is None:
            url = _pr_url(feature["repository"], state["pr_number"])
            main = {**entry, **view, "repository": feature["repository"], "pr_url": url,
                    "pr_number": state["pr_number"] if url else None,
                    "workers": [str(lease["worker_id"])[:80] for lease in feature["active_leases"]],
                    "events": _event_lines(events)}
        elif len(others) < WIDGET_OTHERS_SHOWN:
            others.append(entry)
    return {"main": main, "others": others, "more": len(ordered) - len(others) - (main is not None)}


def is_controller_database(path: Path) -> bool:
    """Inspect existing schema without initializing or altering another database."""
    try:
        with tempfile.TemporaryDirectory(prefix="apipe-board-check-") as temp:
            snapshot = Path(temp) / "board.db"
            shutil.copyfile(path, snapshot)
            wal = path.with_name(path.name + "-wal")
            if wal.is_file():
                shutil.copyfile(wal, snapshot.with_name(snapshot.name + "-wal"))
            with closing(sqlite3.connect(snapshot.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                features = {row[1] for row in conn.execute("PRAGMA table_info(features)")}
                journal = {row[1] for row in conn.execute("PRAGMA table_info(journal_events)")}
                return {"feature_id", "repository", "canonical_worktree", "feature_state", "revision"} <= features and {
                    "event_id", "feature_id", "event_type", "expected_revision", "new_revision", "result_snapshot_json"
                } <= journal
    except (OSError, sqlite3.Error):
        return False


def init_controller_database(path: Path) -> Controller:
    """Reserve a new database path atomically; never overwrite an existing file."""
    fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    os.close(fd)
    return Controller(path)


class BoardServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, controller: Controller, port: int = 0):
        super().__init__(("127.0.0.1", port), BoardHandler)
        self.controller = controller
        self.token = secrets.token_urlsafe(32)


class BoardHandler(BaseHTTPRequestHandler):
    server: BoardServer

    def log_message(self, format, *args):
        return

    def _host_ok(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def _send(self, code, body, content_type="application/json; charset=utf-8"):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")  # g0:allow:secrets #133 public HTTP header
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")  # g0:allow:secrets #133 public HTTP policy
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if not self._host_ok():
            return self._send(403, {"error": "invalid_host"})
        path = urlsplit(self.path).path
        if path == "/":
            page = PAGE.read_text(encoding="utf-8").replace("__BOARD_TOKEN__", self.server.token)
            return self._send(200, page.encode("utf-8"), "text/html; charset=utf-8")
        if path == "/widget":
            return self._send(200, WIDGET_PAGE.read_bytes(), "text/html; charset=utf-8")
        if path == "/api/widget":
            return self._send(200, widget_payload(self.server.controller, datetime.now(timezone.utc)))
        if path == "/api/cards":
            return self._send(200, {"cards": self.server.controller.list_feature_cards()})
        if path.startswith("/api/cards/") and path.endswith("/history"):
            feature = unquote(path.removeprefix("/api/cards/").removesuffix("/history"))
            query = parse_qs(urlsplit(self.path).query, keep_blank_values=True)
            limit = _query_int(query, "limit", default=HISTORY_DEFAULT_LIMIT)
            before_seq = _query_int(query, "before_seq", default=None)
            if limit is None or not 1 <= limit <= HISTORY_MAX_LIMIT:
                return self._send(400, {"error": "invalid_limit"})
            if before_seq is _INVALID:
                return self._send(400, {"error": "invalid_before_seq"})
            try:
                self.server.controller.get_feature(feature)
                # One extra row tells whether older events remain.
                events = self.server.controller.list_events(feature, limit=limit + 1, before_seq=before_seq)
            except ControllerError as exc:
                return self._send(*board_error_reply(exc, read=True))
            older = len(events) > limit
            events = events[-limit:]
            return self._send(200, {"events": [board_event(e) for e in events],
                                    "next_before_seq": events[0]["seq"] if older else None})
        if path.startswith("/api/cards/"):
            feature = unquote(path.removeprefix("/api/cards/"))
            try:
                state = self.server.controller.get_feature(feature)
                events = self.server.controller.list_events(feature)
            except ControllerError as exc:
                return self._send(*board_error_reply(exc, read=True))
            return self._send(200, {"feature": board_feature(state, self.server.controller), "events": [
                {"event_type": e["event_type"], "occurred_at": e["occurred_at"]} for e in events
            ]})
        self._send(404, {"error": "not_found"})

    def do_POST(self):
        origin = f"http://127.0.0.1:{self.server.server_port}"
        token = self.headers.get("X-Board-Token", "")
        if (not self._host_ok() or self.headers.get("Origin") != origin
                or not token.isascii() or not secrets.compare_digest(token, self.server.token)):
            return self._send(403, {"error": "forbidden"})
        if self.headers.get_content_type() != "application/json":
            return self._send(415, {"error": "json_required"})
        try:
            size = int(self.headers.get("Content-Length", ""))
            if size <= 0 or size > MAX_BODY:
                raise ValueError
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError
            path = urlsplit(self.path).path
            if path.endswith("/history") or path in ("/widget", "/api/widget"):
                return self._send(405, {"error": "read_only"})
            action_match = _ACTION_PATH.fullmatch(path)
            if action_match:
                feature_id, action = unquote(action_match[1]), action_match[2]
                if action not in BOARD_ACTIONS:
                    return self._send(404, {"error": "not_found"})
                state = _request_transition(self.server.controller, feature_id, action, data)
            elif path == "/api/cards":
                if set(data) != {"feature_id", "repository", "worktree_path", "branch", "base_sha", "idempotency_key"}:
                    raise ValueError
                if not all(isinstance(v, str) and v.strip() for v in data.values()):
                    raise ValueError
                _validate_create(data)
                state = self.server.controller.create_feature(**data)
            elif path.startswith("/api/cards/") and path.endswith("/dependencies"):
                if set(data) != {"dependencies", "expected_revision", "idempotency_key"}:
                    raise ValueError
                feature_id = unquote(path.removeprefix("/api/cards/").removesuffix("/dependencies"))
                state = self.server.controller.set_feature_dependencies(feature_id, **data)
            elif path.startswith("/api/cards/"):
                if set(data) != {"title", "description", "expected_revision", "idempotency_key"}:
                    raise ValueError
                state = self.server.controller.update_feature_card(unquote(path.removeprefix("/api/cards/")), **data)
            else:
                return self._send(404, {"error": "not_found"})
            self._send(200, {"feature": board_feature(state, self.server.controller)})
        except ControllerError as exc:
            self._send(*board_error_reply(exc, read=False))
        except (ValueError, TypeError, UnicodeDecodeError, json.JSONDecodeError):
            self._send(400, {"error": "invalid_request"})


def main(argv: list[str] | None = None):
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--db", type=Path, help="existing initialized controller database path")
    group.add_argument("--init-db", type=Path, help="create a new controller database; never overwrite")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args(argv)
    if args.init_db:
        try:
            controller = init_controller_database(args.init_db)
        except OSError as exc:
            parser.error(f"cannot create new database: {exc}")
    else:
        if not args.db.is_file() or not is_controller_database(args.db):
            parser.error("--db must name an existing initialized controller database")
        controller = Controller(args.db)
    server = BoardServer(controller, args.port)
    print(f"Board: http://127.0.0.1:{server.server_port}/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
