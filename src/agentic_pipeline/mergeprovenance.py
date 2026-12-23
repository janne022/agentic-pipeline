"""Read-only verification of a review: a posted comment against kanban run provenance, or the controller's
final QA receipt (#794)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path


class ProvenanceError(Exception):
    """Review provenance is absent, malformed, or unreadable."""


#: Journal events after which an earlier approval no longer stands. Only the first two can BE the approval.
_APPROVALS = ("REVIEW_APPROVED", "TARGETED_VERIFICATION_RECORDED")  # g0:allow:secrets #794 public event enum, not a credential
#: A feature whose latest one of these is not an approval holds a negative verdict that nothing answered.
_VERDICTS = (*_APPROVALS, "SUBSTANTIVE_DEFECT_RECORDED", "TARGETED_VERIFICATION_FAILED")  # g0:allow:secrets #794 public event enum, not a credential
QA_EVENTS = frozenset({
    *_APPROVALS, "REVIEW_INCONCLUSIVE", "SUBSTANTIVE_DEFECT_RECORDED", "TARGETED_VERIFICATION_FAILED",  # g0:allow:secrets #794 public event enum, not a credential
    "REPAIR_RECORDED", "FINAL_QA_ELIGIBLE", "CONTRACT_APPROVED", "EVIDENCE_INVALIDATED_BY_MUTATION"})  # g0:allow:secrets #794 public event enum, not a credential


@dataclass(frozen=True)
class ControllerReview:
    """Names where the review of a controller feature is recorded. It carries no verdict: the database is read
    when the merge decision is taken. ``releasing`` is set only by ``submit_release``, whose feature is
    ``MERGING`` while merge-exec decides. ``root`` is the controller's root, one of the places whose
    ``require_signature`` is read."""

    db: Path
    feature_id: str
    releasing: bool = False
    root: Path | None = None


def controller_receipt(source: ControllerReview, repo: str, number: int, head: str) -> tuple[bool, str]:
    """``(True, evidence)`` when the feature's final QA receipt approves exactly this repository, PR and head
    and nothing later supersedes it; else ``(False, why)``. ``ProvenanceError`` when it cannot be read."""
    from ._controller_base import ControllerError  # here: the controller imports mergedecide, which imports this

    db = Path(source.db).resolve()
    if not db.is_file():
        raise ProvenanceError("controller receipt unreadable: no database file")
    try:
        conn = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("BEGIN")  # the feature, its events and its leases must be one snapshot
            return _receipt(conn, source, repo, number, head)
        finally:
            conn.close()
    except (sqlite3.Error, OSError, KeyError, IndexError, TypeError, ValueError, AttributeError,
            ControllerError) as exc:
        raise ProvenanceError(f"controller receipt unreadable: {type(exc).__name__}: {exc}") from exc


def _receipt(conn: sqlite3.Connection, source: ControllerReview, repo: str, number: int,
             head: str) -> tuple[bool, str]:
    fid = source.feature_id
    f = conn.execute("SELECT * FROM features WHERE feature_id = ?", (fid,)).fetchone()
    if f is None:
        return False, f"the controller database has no feature {fid!r}"
    if f["repository"].lower() != repo.lower():
        return False, f"feature {fid} is for repository {f['repository']!r}, not {repo!r}"
    if f["pr_number"] != number:
        return False, f"feature {fid} is bound to PR {f['pr_number']}, not PR {number}"
    if f["head_sha"] != head:
        return False, f"feature {fid} is at head {f['head_sha']}, not the PR head {head}"
    states = ("MERGING",) if source.releasing else ("QA_APPROVED", "MERGE_READY")
    if f["feature_state"] not in states or f["qa_state"] != "APPROVED" or f["ci_state"] != "SUCCESS":
        return False, (f"feature {fid} has no standing approval: feature_state={f['feature_state']} "
                       f"qa_state={f['qa_state']} ci_state={f['ci_state']}")
    marks = ",".join("?" * len(QA_EVENTS))
    event = conn.execute(
        f"SELECT * FROM journal_events WHERE feature_id = ? AND event_type IN ({marks}) ORDER BY seq DESC LIMIT 1",
        (fid, *sorted(QA_EVENTS))).fetchone()
    if event is None:
        return False, f"feature {fid} has no final QA receipt"
    if event["event_type"] not in _APPROVALS:
        return False, f"feature {fid} has no final QA receipt: the latest QA event is {event['event_type']}"
    details = json.loads(event["details_json"])
    approved = (details.get("verdict") == "APPROVED" if event["event_type"] == "REVIEW_APPROVED"
                else details.get("passed") is True)
    reviewed = json.loads(event["result_snapshot_json"])["state"]
    bound = ("repository", "pr_number", "head_sha", "contract_sha256", "contract_version")
    if (not approved or event["source_head_sha"] != head or not f["contract_sha256"]
            or event["contract_hash"] != f["contract_sha256"] or any(reviewed[k] != f[k] for k in bound)):
        return False, (f"the final QA receipt of feature {fid} does not approve this repository, PR, head "
                       f"and contract")
    reviewer = details.get("reviewer")
    if not isinstance(reviewer, str) or not reviewer.strip():
        return False, f"the final QA receipt of feature {fid} names no reviewer"
    unsigned = _unverified_signature(source, f, event["event_type"], details, reviewer.strip())
    if unsigned:
        return False, unsigned
    negative = _negative_twins(conn, fid, repo, number, head)
    if negative:
        return False, (f"feature {', '.join(negative)} is bound to the same repository, PR and head and its latest "
                       f"QA verdict is negative")
    implementers = {row["worker_id"].strip().lower() for row in
                    conn.execute("SELECT worker_id FROM leases WHERE feature_id = ?", (fid,))}
    if not implementers:
        return False, f"feature {fid} records no implementer, so the reviewer's independence is not shown"
    if reviewer.strip().lower() in implementers:
        return False, f"reviewer {reviewer!r} of feature {fid} was also an implementer"
    return True, (f"controller final QA receipt: feature {fid}, revision {event['new_revision']}, reviewer "
                  f"{reviewer}, head {head}; read from the local controller database, GitHub did not "
                  f"authenticate it")


def _negative_twins(conn: sqlite3.Connection, fid: str, repo: str, number: int, head: str) -> list[str]:
    """Other features on this repository, PR and head whose latest QA verdict is a defect or a failed verification."""
    marks = ",".join("?" * len(_VERDICTS))
    found = []
    for row in conn.execute("SELECT feature_id FROM features WHERE feature_id != ? AND lower(repository) = lower(?) "
                            "AND pr_number = ? AND head_sha = ? ORDER BY feature_id", (fid, repo, number, head)):
        last = conn.execute(f"SELECT event_type FROM journal_events WHERE feature_id = ? AND event_type IN ({marks}) "
                            f"ORDER BY seq DESC LIMIT 1", (row["feature_id"], *_VERDICTS)).fetchone()
        if last is not None and last["event_type"] not in _APPROVALS:
            found.append(row["feature_id"])
    return found


def _unverified_signature(source: ControllerReview, f: sqlite3.Row, event_type: str, details: dict,
                          reviewer: str) -> str | None:
    """Why the approval does not satisfy a demanded signature, or None. It is verified again against every root
    that demands one, so a record made before the setting, or under another root's keys, does not count."""
    from ._controller_approvals import demanding_roots, main_checkout, require_signed_approval
    from ._controller_base import ControllerError

    kind = "review_verdict" if event_type == "REVIEW_APPROVED" else "targeted_verification"
    worktree = f["canonical_worktree"]
    if main_checkout(worktree) is None:
        raise ProvenanceError(f"controller receipt unreadable: git cannot read the worktree {worktree!r}, so it is "
                              f"not known whether approvals.require_signature demands a signature")
    roots = demanding_roots(kind, root=source.root, worktree=worktree)
    if not roots:
        return None
    fid, signature = f["feature_id"], details.get("approval_signature")
    if not isinstance(signature, str) or not signature:
        return (f"approvals.require_signature lists review_verdict, but the {event_type} of feature {fid} was "
                f"recorded without a signature that can be verified")
    fields = {"feature_id": fid, "head_sha": f["head_sha"], "verdict": "APPROVED"}
    if kind == "review_verdict":
        fields["findings"] = details.get("defects") or []
    else:
        fields["contract_sha256"] = f["contract_sha256"]
    for root in roots:
        try:
            require_signed_approval(root, kind, name=reviewer, signature=signature, **fields)
        except ControllerError as exc:
            return f"the signature of the {event_type} of feature {fid} does not verify: {exc.code}"
    return None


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
