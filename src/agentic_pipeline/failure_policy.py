"""Controller policy for failed attempts (issue #151, part 2).

Part 1 (`failure_handoff`) builds the bounded artifact. This module decides what
a failed attempt means: it is recorded in an append-only ledger table, then
routed by classification. The functions here are pure except for the ones that
take an sqlite connection; the Controller owns transactions and state changes.

Policy (owner decisions D5 and D6 of the #129 memo; all numbers configurable):

- infrastructure / flaky: retry on the same tier, no budget consumed, never an
  escalation trigger (CI wait, quota timing and rate limits are not evidence).
- oracle (the check itself is wrong): no implementer retry until an independent
  approver has approved a test correction covering the failing cases.
- spec-ambiguity: typed decision for the owner/planner, no retry.
- product: the n-th consecutive failure on the same case retries on the default
  tier while n < N, retries on the strong tier while N <= n < N + E, and is
  blocked (typed decision) once n >= N + E. Defaults N=2, E=1.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, replace
from typing import Any

from .failure_handoff import (
    ACTION_ESCALATE, ACTION_REPAIR, FailureEvidence, HandoffConfig, build_handoff,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS failure_attempts (
    attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
    feature_id TEXT NOT NULL,
    milestone_id TEXT NOT NULL,
    attempt_no INTEGER NOT NULL,
    classification TEXT NOT NULL,
    decision TEXT NOT NULL,
    consumed_budget INTEGER NOT NULL,
    product_streak INTEGER NOT NULL,
    head_sha TEXT NOT NULL,
    contract_hash TEXT NOT NULL,
    failing_ids_json TEXT NOT NULL,
    handoff_json TEXT NOT NULL,
    recorded_by TEXT NOT NULL,
    idempotency_key TEXT NOT NULL,
    created_at TEXT NOT NULL,
    budget_reset INTEGER NOT NULL DEFAULT 0,
    resolved_by TEXT,
    resolved_at TEXT,
    resolution TEXT,
    UNIQUE (feature_id, milestone_id, attempt_no),
    UNIQUE (feature_id, idempotency_key)
);
"""

DECISION_RETRY = "retry"
DECISION_RETRY_STRONG = "retry_strong"
DECISION_TEST_CORRECTION = "test_correction_required"
DECISION_OWNER = "decision_required"
DECISION_EXHAUSTED = "budget_exhausted"
RETRYABLE = frozenset({DECISION_RETRY, DECISION_RETRY_STRONG})
BLOCKING_STATE = frozenset({DECISION_OWNER, DECISION_EXHAUSTED})
STRONG_TIER = "strong"
_SUMMARY_IDS = 5


@dataclass(frozen=True)
class PolicyConfig:
    """`handoff.max_source_repair_attempts` is N; `max_escalated_attempts` is E."""

    handoff: HandoffConfig = HandoffConfig()
    max_escalated_attempts: int = 1

    def __post_init__(self) -> None:
        if self.max_escalated_attempts < 0:
            raise ValueError("max_escalated_attempts must be >= 0")


def clean_case_ids(ids: Any) -> tuple[str, ...]:
    """Failing case ids as stored and as the oracle guard counts them: stripped, non-blank, unique, sorted."""
    return tuple(sorted({s for s in (str(i).strip() for i in ids or ()) if s}))


def decide(classification: str, streak: int, config: PolicyConfig) -> str:
    """Pure routing. `streak` counts this failure when it is a product failure."""
    if classification in ("infrastructure", "flaky"):
        return DECISION_RETRY
    if classification == "oracle":
        return DECISION_TEST_CORRECTION
    if classification == "spec-ambiguity":
        return DECISION_OWNER
    n, e = config.handoff.max_source_repair_attempts, config.max_escalated_attempts
    if streak < n:
        return DECISION_RETRY
    return DECISION_RETRY_STRONG if streak < n + e else DECISION_EXHAUSTED


def _ids_overlap(a: set[str], b: set[str]) -> bool:
    return (not a and not b) or bool(a & b)


def product_streak(conn: sqlite3.Connection, feature_id: str, milestone_id: str, failing_ids: set[str]) -> int:
    """Consecutive earlier product failures on the same case(s), newest first.

    Non-product attempts (infrastructure, flaky) neither count nor break the
    streak. A product failure on disjoint cases ends it. Attempts before an
    owner resolution (`budget_reset`) are ignored.
    """
    rows = conn.execute(
        "SELECT failing_ids_json FROM failure_attempts WHERE feature_id = ? AND milestone_id = ? "
        "AND classification = 'product' AND budget_reset = 0 ORDER BY attempt_no DESC", (feature_id, milestone_id))
    count = 0
    for row in rows:
        if not _ids_overlap(set(json.loads(row["failing_ids_json"])), failing_ids):
            break
        count += 1
    return count


def record(
    conn: sqlite3.Connection, *, feature_id: str, milestone_id: str, recorded_by: str, head_sha: str,
    contract_hash: str, evidence: dict[str, Any], idempotency_key: str, created_at: str, config: PolicyConfig,
) -> sqlite3.Row:
    """Append one failed attempt and return its row. Replays of a key return the first row."""
    prior = conn.execute("SELECT * FROM failure_attempts WHERE feature_id = ? AND idempotency_key = ?",
                         (feature_id, idempotency_key)).fetchone()
    if prior is not None:
        return prior
    attempt_no = conn.execute("SELECT COALESCE(MAX(attempt_no), 0) + 1 FROM failure_attempts "
                              "WHERE feature_id = ? AND milestone_id = ?", (feature_id, milestone_id)).fetchone()[0]
    ids = clean_case_ids(evidence.get("failing_ids", ()))
    probe = build_handoff(FailureEvidence(
        head_sha=head_sha, contract_version=contract_hash, attempt=attempt_no, prior_source_repair_attempts=0,
        failing_ids=ids, output=evidence.get("output", ""),
        infrastructure_error=bool(evidence.get("infrastructure_error")), oracle_invalid=bool(evidence.get("oracle_invalid")),
        spec_ambiguous=bool(evidence.get("spec_ambiguous")), passed_on_rerun=bool(evidence.get("passed_on_rerun"))),
        config.handoff)
    cls = probe.classification
    prior_streak = product_streak(conn, feature_id, milestone_id, set(ids))
    streak = prior_streak + (1 if cls == "product" else 0)
    decision = decide(cls, streak, config)
    handoff = build_handoff(FailureEvidence(
        head_sha=head_sha, contract_version=contract_hash, attempt=attempt_no, prior_source_repair_attempts=prior_streak,
        failing_ids=ids, output=evidence.get("output", ""),
        infrastructure_error=bool(evidence.get("infrastructure_error")), oracle_invalid=bool(evidence.get("oracle_invalid")),
        spec_ambiguous=bool(evidence.get("spec_ambiguous")), passed_on_rerun=bool(evidence.get("passed_on_rerun"))),
        config.handoff)
    # The artifact's own action is the part 1 default; the controller policy is authoritative.
    handoff = replace(handoff, action=ACTION_ESCALATE if decision in (DECISION_RETRY_STRONG, DECISION_EXHAUSTED)
                      else ACTION_REPAIR)
    # journal_seq: the journal position of this attempt (#860), read by the inserting statement itself; the
    # caller holds the write lock, so no approval is journaled in between.
    cur = conn.execute(
        "INSERT INTO failure_attempts (feature_id, milestone_id, attempt_no, classification, decision, consumed_budget, "
        "product_streak, head_sha, contract_hash, failing_ids_json, handoff_json, recorded_by, idempotency_key, created_at, "
        "journal_seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, (SELECT COALESCE(MAX(seq), 0) FROM journal_events))",
        (feature_id, milestone_id, attempt_no, cls, decision, 1 if cls == "product" else 0, streak, head_sha,
         contract_hash, json.dumps(handoff.failing_ids), handoff.to_json(), recorded_by, idempotency_key, created_at))
    return conn.execute("SELECT * FROM failure_attempts WHERE attempt_id = ?", (cur.lastrowid,)).fetchone()


def latest_open(conn: sqlite3.Connection, feature_id: str, milestone_id: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM failure_attempts WHERE feature_id = ? AND milestone_id = ? AND resolved_at IS NULL "
        "ORDER BY attempt_no DESC LIMIT 1", (feature_id, milestone_id)).fetchone()


def open_blocking(conn: sqlite3.Connection, feature_id: str, milestone_id: str) -> list[sqlite3.Row]:
    """Every unresolved non-retryable row, oldest first. A later retryable row never hides one."""
    return conn.execute(
        "SELECT * FROM failure_attempts WHERE feature_id = ? AND milestone_id = ? AND resolved_at IS NULL "
        "AND decision NOT IN (?, ?) ORDER BY attempt_no", (feature_id, milestone_id, *sorted(RETRYABLE))).fetchall()


def _approved_after(conn: sqlite3.Connection, row: sqlite3.Row, correction: sqlite3.Row) -> bool:
    """Was ``correction`` approved after the failure ``row`` was recorded?

    The journal decides, not the clock (#860): the correction's ``TEST_CORRECTION_APPROVED`` event must
    come after the row's ``journal_seq``. No such event (approved before #366) is "no". A row recorded
    before ``journal_seq`` existed (NULL) keeps the comparison by stamps, so an upgrade changes no answer.
    """
    if row["journal_seq"] is None:
        return (correction["approved_at"] or "") >= row["created_at"]
    feature_id, correction_id = row["feature_id"], correction["correction_id"]
    event = conn.execute(  # the exact key ``approve_test_correction`` writes; unique in the journal
        "SELECT seq FROM journal_events WHERE idempotency_key = ? AND feature_id = ? AND event_type = ?",
        (f"approve_test_correction:{feature_id}:{correction_id}", feature_id,
         "TEST_CORRECTION_APPROVED"),  # g0:allow:secrets #366 public event enum, not a credential
    ).fetchone()
    return event is not None and event["seq"] > row["journal_seq"]


def covered_by_correction(conn: sqlite3.Connection, row: sqlite3.Row, corrections: list[sqlite3.Row]) -> bool:
    """An oracle failure is cleared by a still-valid approved correction made after it
    whose case ids include every failing case id. A correction naming no cases covers nothing."""
    failing = set(json.loads(row["failing_ids_json"]))
    for c in corrections:
        wanted = set(json.loads(c["case_ids_json"]))
        if wanted and failing <= wanted and _approved_after(conn, row, c):
            return True
    return False


def summary(row: sqlite3.Row) -> dict[str, Any]:
    ids = json.loads(row["failing_ids_json"])
    return {"attempt": row["attempt_no"], "classification": row["classification"], "decision": row["decision"],
            "consumed_budget": bool(row["consumed_budget"]), "head_sha": row["head_sha"][:12],
            "failing_ids": ids[:_SUMMARY_IDS], "failing_ids_omitted": max(0, len(ids) - _SUMMARY_IDS)}


def resume_context(conn: sqlite3.Connection, feature_id: str, milestone_id: str, latest: sqlite3.Row,
                   cap: int) -> dict[str, Any]:
    """Exactly what a fresh worker receives: the latest artifact plus prior-attempt
    summaries, the summaries limited to `cap` UTF-8 bytes of JSON. Never a transcript."""
    older = conn.execute(
        "SELECT * FROM failure_attempts WHERE feature_id = ? AND milestone_id = ? AND attempt_no < ? "
        "ORDER BY attempt_no DESC", (feature_id, milestone_id, latest["attempt_no"])).fetchall()
    kept: list[dict[str, Any]] = []
    for row in older:
        candidate = [summary(row)] + kept
        if len(json.dumps(candidate, sort_keys=True).encode("utf-8")) > cap:
            break
        kept = candidate
    return {"handoff": json.loads(latest["handoff_json"]), "prior_attempts": kept,
            "prior_attempts_omitted": len(older) - len(kept)}


def row_dict(row: sqlite3.Row) -> dict[str, Any]:
    out = dict(row)
    out.pop("journal_seq", None)  # internal ordering for covered_by_correction; the attempt's output is unchanged
    out["handoff"] = json.loads(out.pop("handoff_json"))
    out["failing_ids"] = json.loads(out.pop("failing_ids_json"))
    return out

