"""Module-level constants, tables and pure helpers of the controller.

Moved verbatim from controller.py (issue #278); controller.py re-exports every name.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
from typing import Any, Protocol

from ._controller_git import git_text, run_git
from .process_supervisor import ProcessSupervisor
from . import failure_policy, lease_clock, spec_verification, test_correction
from .acceptance_executor import verify_artifacts
from .testing_contracts import (
    ID,
    SHA,
    ContractError,
    PLANNING_FIELDS,
    validate_contract,
)


FEATURE_STATES = (
    "DRAFT",
    "CONTRACT_APPROVED",
    "READY",
    "ACTIVE",
    "INTEGRATION_READY",
    "CI_WAIT",
    "QA_READY",
    "QA_APPROVED",
    "QA_DEFECTS",
    "MERGE_READY",
    "MERGING",
    "MERGE_RETRY",
    "LANDED_VERIFIED",
    "PAUSED",
    "BLOCKED_EXTERNAL",
    "CANCELLED",
    "SUPERSEDED",
)

MILESTONE_STATES = (
    "QUEUED",
    "LEASED",
    "RUNNING",
    "CHECKPOINTED",
    "VERIFYING",
    "VERIFIED",
    "FAILED_RETRYABLE",
    "BLOCKED_EXTERNAL",
)

QA_STATES = (
    "NOT_REQUESTED",
    "ELIGIBLE",
    "UNDER_REVIEW",
    "APPROVED",
    "DEFECTS_FOUND",
    "INCONCLUSIVE",
    "REPAIRING",
    "TARGETED_REVIEW",
)

CI_STATES = (
    "NOT_STARTED",
    "PENDING",
    "SUCCESS",
    "FAILED",
    "CANCELLED",
    "STALE",
)

ERROR_CATEGORIES = (
    "CI_WAIT",
    "CI_FAILURE",
    "SOURCE_DEFECT",
    "ACCEPTANCE_GAP",
    "TOOL_SCHEMA_ERROR",
    "RUN_PROTOCOL_ERROR",
    "INFRA_WAIT",
    "EXTERNAL_BLOCKER",
    "CONTRACT_CHANGE",
    "SECURITY_INCIDENT",
)

FEATURE_TRANSITIONS: dict[str, frozenset[str]] = {
    "DRAFT": frozenset({"CONTRACT_APPROVED", "CANCELLED"}),
    "CONTRACT_APPROVED": frozenset({"READY", "PAUSED", "CANCELLED", "SUPERSEDED"}),
    "READY": frozenset({"ACTIVE", "PAUSED", "BLOCKED_EXTERNAL", "CANCELLED", "SUPERSEDED"}),
    "ACTIVE": frozenset({"ACTIVE", "READY", "INTEGRATION_READY", "PAUSED", "BLOCKED_EXTERNAL", "CANCELLED", "SUPERSEDED"}),
    "INTEGRATION_READY": frozenset({"CI_WAIT", "QA_READY", "ACTIVE", "PAUSED", "BLOCKED_EXTERNAL", "CANCELLED"}),
    "CI_WAIT": frozenset({"CI_WAIT", "QA_READY", "ACTIVE", "PAUSED", "BLOCKED_EXTERNAL", "CANCELLED"}),
    "QA_READY": frozenset({"QA_APPROVED", "QA_DEFECTS", "CI_WAIT", "ACTIVE", "PAUSED", "BLOCKED_EXTERNAL"}),
    "QA_DEFECTS": frozenset({"ACTIVE", "CI_WAIT", "QA_READY", "PAUSED", "BLOCKED_EXTERNAL", "CANCELLED"}),
    "QA_APPROVED": frozenset({"MERGE_READY", "LANDED_VERIFIED", "ACTIVE", "CI_WAIT", "PAUSED", "BLOCKED_EXTERNAL"}),
    "MERGE_READY": frozenset({"MERGING", "ACTIVE", "CI_WAIT", "PAUSED", "BLOCKED_EXTERNAL"}),
    "MERGING": frozenset({"LANDED_VERIFIED", "MERGE_RETRY", "ACTIVE", "BLOCKED_EXTERNAL"}),
    "MERGE_RETRY": frozenset({"MERGING", "ACTIVE", "CI_WAIT", "BLOCKED_EXTERNAL"}),
    "LANDED_VERIFIED": frozenset(),
    "PAUSED": frozenset({"READY", "ACTIVE", "INTEGRATION_READY", "CI_WAIT", "QA_READY", "CANCELLED"}),
    "BLOCKED_EXTERNAL": frozenset({"READY", "ACTIVE", "CI_WAIT", "QA_READY", "CANCELLED"}),
    "CANCELLED": frozenset(),
    "SUPERSEDED": frozenset(),
}

MILESTONE_TRANSITIONS: dict[str, frozenset[str]] = {
    "QUEUED": frozenset({"LEASED", "BLOCKED_EXTERNAL"}),
    "LEASED": frozenset({"RUNNING", "CHECKPOINTED", "VERIFYING", "FAILED_RETRYABLE", "QUEUED", "BLOCKED_EXTERNAL"}),
    "RUNNING": frozenset({"CHECKPOINTED", "VERIFYING", "FAILED_RETRYABLE", "QUEUED", "BLOCKED_EXTERNAL"}),
    "CHECKPOINTED": frozenset({"LEASED", "RUNNING", "QUEUED", "BLOCKED_EXTERNAL"}),
    "VERIFYING": frozenset({"VERIFIED", "FAILED_RETRYABLE", "QUEUED", "BLOCKED_EXTERNAL"}),
    "VERIFIED": frozenset({"QUEUED"}),
    "FAILED_RETRYABLE": frozenset({"QUEUED", "LEASED", "BLOCKED_EXTERNAL"}),
    "BLOCKED_EXTERNAL": frozenset({"QUEUED"}),
}

QA_TRANSITIONS: dict[str, frozenset[str]] = {
    "NOT_REQUESTED": frozenset({"NOT_REQUESTED", "ELIGIBLE"}),
    "ELIGIBLE": frozenset({"UNDER_REVIEW", "NOT_REQUESTED"}),
    "UNDER_REVIEW": frozenset({"APPROVED", "DEFECTS_FOUND", "INCONCLUSIVE", "ELIGIBLE"}),
    "INCONCLUSIVE": frozenset({"ELIGIBLE", "UNDER_REVIEW", "NOT_REQUESTED"}),
    "DEFECTS_FOUND": frozenset({"REPAIRING", "UNDER_REVIEW"}),
    "REPAIRING": frozenset({"TARGETED_REVIEW", "NOT_REQUESTED"}),
    "TARGETED_REVIEW": frozenset({"APPROVED", "DEFECTS_FOUND", "INCONCLUSIVE"}),
    "APPROVED": frozenset({"NOT_REQUESTED", "ELIGIBLE"}),
}

CI_TRANSITIONS: dict[str, frozenset[str]] = {
    state: frozenset(CI_STATES) for state in CI_STATES
}


def can_transition_feature(current: str, target: str) -> bool:
    return current in FEATURE_TRANSITIONS and target in FEATURE_TRANSITIONS[current]


def can_transition_milestone(current: str, target: str) -> bool:
    return current in MILESTONE_TRANSITIONS and target in MILESTONE_TRANSITIONS[current]


def can_transition_qa(current: str, target: str) -> bool:
    return current in QA_TRANSITIONS and target in QA_TRANSITIONS[current]


def can_transition_ci(current: str, target: str) -> bool:
    return current in CI_TRANSITIONS and target in CI_TRANSITIONS[current]


class TrustedSupervisor(Protocol):
    """Attests the isolation the controller cannot establish by itself (#168).

    The controller only records cooperative leases, so it cannot know that a
    prior worker has stopped writing, that a verifier runs isolated with a
    durable worktree reservation, or that an outbox dispatch is supervised.
    Production constructs ``Controller`` without a supervisor, and every one of
    those operations is refused. A supervisor is the seam a future trusted
    runtime fills; until one exists, only tests pass an implementation.

    Contract (#196). Every method is a pure query: it must be idempotent
    (repeated calls with the same arguments give the same answer unless the
    underlying fact changed), must not signal or spawn processes, and must not
    write to the controller database or its own durable state. The controller
    calls them while it holds an open database transaction, so an
    implementation must also be cheap and must never call back into
    ``Controller``. Only the exact value ``True`` attests; any other answer
    (``False``, ``None``, a truthy non-bool), including a missing supervisor,
    means the operation is refused (fail closed). Implementations that attest
    unconditionally are simulation-only: they live in ``native_adapter`` next
    to the throwaway-database simulations and are never exported or wired into
    the CLI, the board or the verify scripts.
    """

    def attests_writers_terminated(self, worktree: str, lease_id: str) -> bool: ...

    def attests_verifier_isolation(self, feature_id: str, milestone_id: str) -> bool: ...

    def attests_supervised_dispatch(self, feature_id: str) -> bool: ...


class ProcessSupervisorAttestation:
    """``TrustedSupervisor`` over a ``ProcessSupervisor`` (#168).

    Attests writer termination only for leases whose roots the wrapped supervisor
    instance spawned and verified terminated; it never signals and never writes.
    Verifier isolation is attested while the wrapped supervisor is available (#276): it
    runs verification in a separate process group with a scrubbed environment. Supervised
    dispatch is not provided and stays refused.
    """

    def __init__(self, process_supervisor: ProcessSupervisor):
        self._ps = process_supervisor

    def attests_writers_terminated(self, worktree: str, lease_id: str) -> bool:
        # worktree is unused: leases are per worktree.
        return self._ps.attests_writers_terminated(lease_id)

    def attests_verifier_isolation(self, feature_id: str, milestone_id: str) -> bool:
        return getattr(self._ps, "available", False) is True  # fail closed without the capability

    def attests_supervised_dispatch(self, feature_id: str) -> bool:
        return False


#: #823 (ADR-06 amendment): the repairs one contract of a feature can record; the controller and the belt use it.
MAX_REPAIRS = 2

REQUEST_ACTOR_ROLES = frozenset({"worker", "human-board"})


def _require_request_actor(actor_role: str) -> None:
    if actor_role not in REQUEST_ACTOR_ROLES:
        raise ControllerError("invalid_actor_role", "$.actor_role", sorted(REQUEST_ACTOR_ROLES), actor_role)


def _require_valid_findings(defects: Any, field_path: str) -> None:
    """Reject structured defect dicts that break the review_findings schema (legacy entries pass)."""
    from .review_findings import validate_defects
    problems = validate_defects(defects)
    if problems:
        raise ControllerError("invalid_finding", field_path, "list of strings, legacy dicts or structured findings "
                              "(see docs/review-findings.md): " + "; ".join(problems[:5]), defects)


class ControllerError(ValueError):
    """Structured error with RFC 7.4 recovery contract."""

    def __init__(
        self,
        code: str,
        field_path: str,
        expected_schema: str,
        provided: Any,
        *,
        category: str = "TOOL_SCHEMA_ERROR",
        retryable: bool = True,
        required_action: str = "correct the indicated condition and retry with current state",
    ):
        self.code = code
        self.field_path = field_path
        self.expected_schema = expected_schema
        self.provided_type = type(provided).__name__ if provided is not None else "NoneType"
        self.category = category if category in ERROR_CATEGORIES else "TOOL_SCHEMA_ERROR"
        self.retryable = bool(retryable)
        self.required_action = required_action
        super().__init__(
            f"{code} [{self.category}] at {field_path}: expected {expected_schema}; got {self.provided_type}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "category": self.category,
            "field_path": self.field_path,
            "expected_schema": self.expected_schema,
            "provided_type": self.provided_type,
            "retryable": self.retryable,
            "required_action": self.required_action,
        }


def canonical_worktree_path(path: str | Path) -> str:
    raw = str(path).strip()
    if not raw:
        raise ControllerError("invalid_worktree_path", "$.worktree_path", "nonempty path", path)
    resolved = os.path.realpath(os.path.abspath(os.path.expanduser(raw)))
    return resolved


# Default verification subprocess timeout, in seconds.
VERIFICATION_COMMAND_TIMEOUT = 300.0
# Floor for the reservation TTL (the default timeout plus margin for the evidence commit); kept for
# back-compat. The effective TTL is ``verification_reservation_ttl(timeout)``.
VERIFICATION_RESERVATION_TTL = 600.0
# Time the reservation must outlive the verify command: group reaping and the evidence commit.
VERIFICATION_RESERVATION_MARGIN = 300.0


def verification_reservation_ttl(timeout: float) -> float:
    """Reservation TTL that always exceeds the verify command ``timeout`` (#370)."""
    return max(VERIFICATION_RESERVATION_TTL, float(timeout) + VERIFICATION_RESERVATION_MARGIN)


def _worktree_paths_overlap(left: str, right: str) -> bool:
    left = os.path.normcase(os.path.realpath(left))
    right = os.path.normcase(os.path.realpath(right))
    try:
        common = os.path.commonpath((left, right))
    except ValueError:
        return False  # Different Windows drives do not share a lexical root.
    return common in (left, right)


def validate_safe_db_target(name_or_url: str) -> str:
    """Enforce runtime database target isolation before any fixture write."""
    raw = str(name_or_url or "").strip()
    if not raw:
        raise ControllerError(
            "unsafe_database_target",
            "$.database",
            "isolated *_test or *_ci database identifier",
            name_or_url,
            category="SECURITY_INCIDENT",
            retryable=False,
            required_action="supply an isolated disposable *_test or *_ci database target",
        )
    db_name = raw.rsplit("/", 1)[-1].split("?", 1)[0]
    if "55432" in raw or not re.fullmatch(r"[a-z][a-z0-9_]*_(test|ci)", db_name):
        raise ControllerError(
            "unsafe_database_target",
            "$.database",
            "isolated *_test or *_ci database identifier (not shared port 55432 or prod)",
            name_or_url,
            category="SECURITY_INCIDENT",
            retryable=False,
            required_action="refuse write to production or shared database; allocate an isolated *_test/*_ci target",
        )
    return db_name


def validate_milestone_dag(contract: dict[str, Any]) -> list[str]:
    """Validate milestone contract schema + DAG topological ordering."""
    if not isinstance(contract, dict) or not isinstance(contract.get("milestones"), list) or not contract["milestones"]:
        raise ControllerError("invalid_contract", "$.milestones", "nonempty milestone list", contract)

    base_copy = {k: v for k, v in contract.items() if k not in PLANNING_FIELDS}
    if "requires_product_direction" in base_copy:
        if type(base_copy["requires_product_direction"]) is not bool:
            raise ControllerError("invalid_requires_product_direction", "$.requires_product_direction", "boolean",
                                  base_copy["requires_product_direction"])
        del base_copy["requires_product_direction"]

    stripped_milestones = []
    deps_by_id: dict[str, list[str]] = {}
    meta_by_id: dict[str, dict[str, Any]] = {}

    for idx, m in enumerate(contract["milestones"]):
        if not isinstance(m, dict):
            raise ControllerError("invalid_milestone", f"$.milestones[{idx}]", "object", m)
        mid = m.get("id")
        if not isinstance(mid, str) or not re.fullmatch(ID, mid):
            raise ControllerError("invalid_milestone_id", f"$.milestones[{idx}].id", ID, mid)
        if mid in deps_by_id:
            raise ControllerError("duplicate_milestone_id", f"$.milestones[{idx}].id", "unique milestone id", mid)
        if "requires_product_direction" in m and type(m["requires_product_direction"]) is not bool:
            raise ControllerError("invalid_requires_product_direction", f"$.milestones[{idx}].requires_product_direction",
                                  "boolean", m["requires_product_direction"])
        deps = m.get("depends_on", [])
        if type(deps) is not list or any(type(d) is not str or not re.fullmatch(ID, d) for d in deps):
            raise ControllerError("invalid_depends_on", f"$.milestones[{idx}].depends_on", "list of milestone IDs", deps)
        if len(set(deps)) != len(deps):
            raise ControllerError("duplicate_depends_on", f"$.milestones[{idx}].depends_on", "unique dependency IDs", deps)
        deps_by_id[mid] = list(deps)
        meta_by_id[mid] = {
            "surfaces": m.get("surfaces", ["controller"]),
            "risk": m.get("risk", "high"),
            "architecture": m.get("architecture", "controller-sqlite"),
            "visible_behavior": bool(m.get("visible_behavior", False)),
        }
        stripped_milestones.append({
            "id": mid,
            "requirements": m.get("requirements"),
            "case_ids": m.get("case_ids"),
        })

    base_copy["milestones"] = stripped_milestones
    try:
        validate_contract("feature", base_copy)
    except ContractError as exc:
        raise ControllerError(
            exc.code,
            exc.field_path,
            exc.expected_schema,
            None,
            category="TOOL_SCHEMA_ERROR",
            retryable=exc.retryable,
            required_action=exc.required_action,
        ) from exc

    all_ids = set(deps_by_id)
    for mid, deps in deps_by_id.items():
        for dep in deps:
            if dep not in all_ids:
                raise ControllerError(
                    "unknown_milestone_dependency",
                    "$.milestones",
                    f"known milestone id in {sorted(all_ids)}",
                    dep,
                )

    # Kahn's topological sort to detect cycles deterministically
    in_degree = {mid: len(deps_by_id[mid]) for mid in deps_by_id}
    ready = [mid for mid in contract["milestones"] if in_degree[mid["id"]] == 0]
    ready_ids = [m["id"] for m in ready]
    order: list[str] = []
    visited = set()

    while ready_ids:
        curr = ready_ids.pop(0)
        if curr in visited:
            continue
        visited.add(curr)
        order.append(curr)
        for m in contract["milestones"]:
            other = m["id"]
            if curr in deps_by_id[other]:
                in_degree[other] -= 1
                if in_degree[other] == 0 and other not in visited and other not in ready_ids:
                    ready_ids.append(other)

    if len(order) != len(all_ids):
        raise ControllerError(
            "milestone_dag_cycle",
            "$.milestones",
            "acyclic milestone dependency graph",
            deps_by_id,
        )
    return order


def validate_native_review_metadata(metadata: Any, *, phase: str = "comprehensive_review") -> dict[str, Any]:
    """Field-level validator for native request_review / targeted_verification payloads."""
    if type(metadata) is not dict:
        raise ControllerError("invalid_metadata", "$.metadata", "object", metadata)
    for field, rule in (("pr", int), ("head_sha", SHA), ("contract", str)):
        if field not in metadata:
            raise ControllerError("missing_field", f"$.metadata.{field}", repr(rule), None)
        val = metadata[field]
        if rule is int:
            if type(val) is not int or val <= 0:
                raise ControllerError("invalid_field", f"$.metadata.{field}", "positive int", val)
        elif rule == SHA:
            if type(val) is not str or re.fullmatch(SHA, val) is None:
                raise ControllerError("invalid_field", f"$.metadata.{field}", "40-char lowercase hex SHA", val)
        elif rule is str:
            if type(val) is not str or not val.strip():
                raise ControllerError("invalid_field", f"$.metadata.{field}", "nonempty string", val)

    if phase == "targeted_verification":
        if "verification" not in metadata or type(metadata["verification"]) is not dict:
            raise ControllerError(
                "missing_verification_object",
                "$.metadata.verification",
                "object with cited_defects, repair_diff, affected_paths, ci",
                metadata.get("verification"),
            )
        ver = metadata["verification"]
        for list_field in ("cited_defects", "affected_paths", "ci"):
            if type(ver.get(list_field)) is not list or not ver[list_field]:
                raise ControllerError(
                    "invalid_verification_field",
                    f"$.metadata.verification.{list_field}",
                    "nonempty list",
                    ver.get(list_field),
                )
        if type(ver.get("repair_diff")) is not str or not ver["repair_diff"].strip():
            raise ControllerError(
                "invalid_verification_field",
                "$.metadata.verification.repair_diff",
                "nonblank string",
                ver.get("repair_diff"),
            )
    return metadata


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS features (
    feature_id TEXT PRIMARY KEY,
    repository TEXT NOT NULL,
    worktree_path TEXT NOT NULL,
    canonical_worktree TEXT NOT NULL,
    branch TEXT NOT NULL,
    base_sha TEXT NOT NULL,
    head_sha TEXT NOT NULL,
    feature_state TEXT NOT NULL,
    qa_state TEXT NOT NULL,
    ci_state TEXT NOT NULL,
    contract_version INTEGER NOT NULL DEFAULT 0,
    contract_sha256 TEXT NOT NULL DEFAULT '',
    contract_json TEXT NOT NULL DEFAULT '{}',
    harness_baseline_json TEXT NOT NULL DEFAULT '{}',
    harness_sha256 TEXT NOT NULL DEFAULT '',
    pr_number INTEGER,
    revision INTEGER NOT NULL DEFAULT 1,
    substantive_qa_reviews INTEGER NOT NULL DEFAULT 0,
    source_repair_rounds INTEGER NOT NULL DEFAULT 0,
    targeted_qa_verifications INTEGER NOT NULL DEFAULT 0,
    administrative_retries INTEGER NOT NULL DEFAULT 0,
    worker_attempts INTEGER NOT NULL DEFAULT 0,
    runtime_continuations INTEGER NOT NULL DEFAULT 0,
    landing_sha TEXT,
    landing_verified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feature_card_metadata (
    feature_id TEXT PRIMARY KEY REFERENCES features(feature_id),
    title TEXT NOT NULL,
    description TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS feature_dependencies (
    feature_id TEXT NOT NULL REFERENCES features(feature_id),
    depends_on_id TEXT NOT NULL REFERENCES features(feature_id),
    PRIMARY KEY (feature_id, depends_on_id),
    CHECK (feature_id != depends_on_id)
);

CREATE TRIGGER IF NOT EXISTS invalidate_ci_on_identity_change
AFTER UPDATE OF head_sha, pr_number ON features
WHEN (OLD.head_sha IS NOT NEW.head_sha OR OLD.pr_number IS NOT NEW.pr_number)
     AND NEW.ci_state = 'SUCCESS'
BEGIN
    UPDATE features SET ci_state = 'STALE' WHERE feature_id = NEW.feature_id;
END;

CREATE TABLE IF NOT EXISTS milestones (
    feature_id TEXT NOT NULL,
    milestone_id TEXT NOT NULL,
    ordinal INTEGER NOT NULL,
    state TEXT NOT NULL,
    depends_on_json TEXT NOT NULL,
    requirements_json TEXT NOT NULL,
    case_ids_json TEXT NOT NULL,
    surfaces_json TEXT NOT NULL,
    risk TEXT NOT NULL,
    architecture TEXT NOT NULL,
    visible_behavior INTEGER NOT NULL,
    active_lease_id TEXT,
    verified_head_sha TEXT,
    verified_contract_sha256 TEXT,
    verified_evidence_id TEXT,
    checkpoint_json TEXT,
    open_defects_json TEXT NOT NULL DEFAULT '[]',
    PRIMARY KEY (feature_id, milestone_id)
);

CREATE TABLE IF NOT EXISTS leases (
    lease_id TEXT PRIMARY KEY,
    feature_id TEXT NOT NULL,
    milestone_id TEXT NOT NULL,
    canonical_worktree TEXT NOT NULL,
    worker_id TEXT NOT NULL,
    run_id TEXT NOT NULL,
    status TEXT NOT NULL,
    acquired_at REAL NOT NULL,
    expires_at REAL NOT NULL,
    fenced_reason TEXT,
    lease_seq INTEGER NOT NULL DEFAULT 0
);

CREATE UNIQUE INDEX IF NOT EXISTS idx_active_worktree_lease
ON leases (canonical_worktree)
WHERE status = 'ACTIVE';

CREATE TABLE IF NOT EXISTS verification_reservations (
    reservation_id TEXT PRIMARY KEY,
    feature_id TEXT NOT NULL,
    milestone_id TEXT NOT NULL,
    canonical_worktree TEXT NOT NULL,
    reserved_at REAL NOT NULL,
    expires_at REAL NOT NULL
);

-- #817: a verification that was started and not yet recorded as finished. It outlives the reservation,
-- which lapses at its TTL: the lapse is no proof that the verifier ended.
CREATE TABLE IF NOT EXISTS verification_runs (
    reservation_id TEXT PRIMARY KEY,
    feature_id TEXT NOT NULL,
    milestone_id TEXT NOT NULL,
    canonical_worktree TEXT NOT NULL,
    metadata_json TEXT NOT NULL
);

-- #824: a lease taken without starting a worker (a take-over of a finished one). holder_json identifies the
-- controller process that took it. A lease without a row here, as every lease from before, is never read as
-- one under which nothing was started.
CREATE TABLE IF NOT EXISTS takeover_leases (
    lease_id TEXT PRIMARY KEY,
    holder_json TEXT NOT NULL
);

-- #824: a process start that was announced and whose process is not recorded. Committed before the process
-- exists; removed in the transaction that records it, or when it is certain that nothing of the start runs.
CREATE TABLE IF NOT EXISTS spawn_intents (
    intent_id TEXT PRIMARY KEY,
    lease_id TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS owned_resources (
    resource_key TEXT PRIMARY KEY,
    lease_id TEXT NOT NULL,
    feature_id TEXT NOT NULL,
    milestone_id TEXT NOT NULL,
    resource_type TEXT NOT NULL,
    resource_id TEXT NOT NULL,
    metadata_json TEXT NOT NULL,
    status TEXT NOT NULL,
    created_at REAL NOT NULL,
    cleaned_at REAL
);

CREATE TABLE IF NOT EXISTS evidence_records (
    evidence_id TEXT PRIMARY KEY,
    feature_id TEXT NOT NULL,
    milestone_id TEXT NOT NULL,
    repository TEXT NOT NULL,
    head_sha TEXT NOT NULL,
    dirty INTEGER NOT NULL,
    contract_sha256 TEXT NOT NULL,
    harness_sha256 TEXT NOT NULL,
    fixture_sha256 TEXT NOT NULL,
    runner_sha256 TEXT NOT NULL,
    skill_sha256 TEXT NOT NULL,
    run_id TEXT NOT NULL,
    layer TEXT NOT NULL,
    environment TEXT NOT NULL,
    command_argv_json TEXT NOT NULL,
    case_ids_json TEXT NOT NULL,
    exit_code INTEGER NOT NULL,
    artifacts_json TEXT NOT NULL,
    valid INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS refusals (
    refusal_id INTEGER PRIMARY KEY AUTOINCREMENT,
    occurred_at TEXT NOT NULL,
    code TEXT NOT NULL,
    field_path TEXT NOT NULL,
    category TEXT NOT NULL,
    retryable INTEGER NOT NULL,
    method TEXT NOT NULL,
    feature_id TEXT,
    milestone_id TEXT,
    actor TEXT
);

CREATE TABLE IF NOT EXISTS journal_events (
    seq INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id TEXT UNIQUE NOT NULL,
    feature_id TEXT NOT NULL,
    milestone_id TEXT,
    event_type TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    actor_role TEXT NOT NULL,
    run_id TEXT,
    lease_id TEXT,
    expected_revision INTEGER NOT NULL,
    new_revision INTEGER NOT NULL,
    source_head_sha TEXT,
    contract_hash TEXT,
    evidence_ids_json TEXT NOT NULL,
    idempotency_key TEXT UNIQUE NOT NULL,
    payload_sha256 TEXT NOT NULL,
    details_json TEXT NOT NULL,
    result_snapshot_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS outbox (
    outbox_id TEXT PRIMARY KEY,
    feature_id TEXT NOT NULL,
    action_type TEXT NOT NULL,
    target_id TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    idempotency_key TEXT UNIQUE NOT NULL,
    status TEXT NOT NULL,
    receipt_json TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_selections (
    selection_id TEXT PRIMARY KEY,
    feature_id TEXT NOT NULL,
    milestone_id TEXT NOT NULL,
    routing_policy_version INTEGER NOT NULL DEFAULT 1,
    risk_json TEXT NOT NULL DEFAULT '{}',
    requested_tier TEXT NOT NULL,
    requested_model TEXT NOT NULL,
    requested_provider TEXT NOT NULL,
    resolved_model TEXT NOT NULL,
    resolved_provider TEXT NOT NULL,
    rationale TEXT NOT NULL,
    user_override INTEGER NOT NULL DEFAULT 0,
    retry_policy_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS telemetry_events (
    event_id TEXT PRIMARY KEY,
    feature_id TEXT NOT NULL,
    milestone_id TEXT,
    model TEXT NOT NULL,
    provider TEXT NOT NULL,
    calls INTEGER NOT NULL DEFAULT 1,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    total_tokens INTEGER NOT NULL DEFAULT 0,
    wall_time_seconds REAL NOT NULL DEFAULT 0.0,
    cost TEXT NOT NULL DEFAULT 'NOT_MEASURED',
    retries_administrative INTEGER NOT NULL DEFAULT 0,
    retries_substantive INTEGER NOT NULL DEFAULT 0,
    human_interventions INTEGER NOT NULL DEFAULT 0,
    first_pass_verified INTEGER,
    first_pass_qa INTEGER,
    escaped_defects INTEGER NOT NULL DEFAULT 0,
    landed_outcome INTEGER NOT NULL DEFAULT 0,
    dedup_key TEXT UNIQUE NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS product_direction_approvals (
    artifact_hash TEXT NOT NULL,
    approver TEXT NOT NULL,
    requester TEXT NOT NULL,
    approved_at TEXT NOT NULL,
    feature_id TEXT,
    PRIMARY KEY (artifact_hash, approver)
);
""" + spec_verification.SCHEMA + test_correction.SCHEMA + failure_policy.SCHEMA + lease_clock.SCHEMA

PRODUCT_DIRECTION_FILES = ("PRODUCT.md", "DESIGN.md", "design/APPROVED.md")


def product_direction_hash(root: str | Path) -> str:
    """Hash of the product-direction artifact set under ``root`` (#152).

    Scheme v1: SHA-256 over, for each of ``PRODUCT_DIRECTION_FILES`` in that
    fixed order, ``<path> NUL <sha256 hex of the file bytes with CRLF folded to
    LF> LF``. A missing or unreadable file raises ``product_direction_artifacts_missing``.
    """
    base = Path(root)
    outer = hashlib.sha256()
    for rel in PRODUCT_DIRECTION_FILES:
        path = base / rel
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise ControllerError("product_direction_artifacts_missing", f"$.{rel}", "readable artifact file", rel,
                                  required_action="create the file, then record a product-direction approval") from exc
        inner = hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()
        outer.update(rel.encode() + b"\0" + inner.encode() + b"\n")
    return outer.hexdigest()


def _contract_requires_product_direction(contract_json: str | None, milestone_id: str) -> bool:
    """True when the contract or this milestone sets ``requires_product_direction``."""
    try:
        contract = json.loads(contract_json or "{}")
    except ValueError:
        return False
    # Fail closed: any truthy value gates, not only a literal True.
    if contract.get("requires_product_direction"):
        return True
    for m in contract.get("milestones", []):
        if isinstance(m, dict) and m.get("id") == milestone_id:
            return bool(m.get("requires_product_direction"))
    return False


def product_direction_projection(conn: sqlite3.Connection, feature_id: str, contract_json: str | None,
                                worktree: str | Path) -> dict[str, Any]:
    """Read-only product-direction checkpoint state for one feature (#152).

    ``state`` is ``not_required`` (no flag in the contract or any milestone),
    ``approved`` (an approval exists for the CURRENT artifact hash), ``stale``
    (an approval recorded for THIS feature, but only for an older hash; another
    feature's or a legacy NULL-feature row for an older hash cannot be attributed, so it shows ``pending``) or ``pending``
    (no approval; also when the artifact files are missing, then the current
    hash is None). ``approver`` is a name string and is NOT authenticated.
    """
    try:
        contract = json.loads(contract_json or "{}")
    except ValueError:
        contract = {}
    if not isinstance(contract, dict):
        contract = {}
    required = bool(contract.get("requires_product_direction")) or any(
        isinstance(m, dict) and m.get("requires_product_direction") for m in contract.get("milestones", []))
    out: dict[str, Any] = {"required": required, "state": "not_required", "current_artifact_hash": None,
                           "approved_artifact_hash": None, "approver": None, "requester": None,
                           "approved_at": None, "approver_authenticated": False, "approved_for_feature": None}
    if not required:
        return out
    try:
        current: str | None = product_direction_hash(worktree)
    except ControllerError:
        current = None
    out["current_artifact_hash"] = current
    out["state"] = "pending"
    # Approval is per artifact hash (the dispatch gate is too), so a row recorded for another feature with
    # the same hash counts; this feature's own row is shown first and ``approved_for_feature`` names the
    # feature the shown approval was recorded for (None for rows that predate the column).
    row = conn.execute("SELECT * FROM product_direction_approvals WHERE artifact_hash = ? "
                       "ORDER BY (feature_id IS ?) DESC, approved_at DESC, approver LIMIT 1",
                       (current, feature_id)).fetchone() if current else None
    if row is None:
        row = conn.execute("SELECT * FROM product_direction_approvals WHERE feature_id = ? "
                           "ORDER BY approved_at DESC, approver LIMIT 1", (feature_id,)).fetchone()
        if row is not None:
            out["state"] = "stale"
    else:
        out["state"] = "approved"
    if row is not None:
        out.update(approved_artifact_hash=row["artifact_hash"], approver=row["approver"],
                   requester=row["requester"], approved_at=row["approved_at"],
                   approved_for_feature=row["feature_id"])
    return out


def format_product_direction(pd: dict[str, Any]) -> str:
    """Deterministic text form of ``product_direction_projection`` output."""
    def show(value: Any) -> str:
        return "-" if value is None else str(value)
    return "\n".join([
        f"feature: {pd['feature_id']}",
        f"required: {'yes' if pd['required'] else 'no'}",
        f"state: {pd['state']}",
        f"current artifact hash: {show(pd['current_artifact_hash'])}",
        f"approved artifact hash: {show(pd['approved_artifact_hash'])}",
        f"approver (name only, not authenticated): {show(pd['approver'])}",
        f"requester: {show(pd['requester'])}",
        f"approved at: {show(pd['approved_at'])}",
    ])


DEFAULT_CODEX_ALLOWLIST: dict[str, Any] = {
    "provider": "openai-codex",
    "allowed_providers": ["openai-codex", "codex"],
    "allowed_models": ["gpt-6-luna", "gpt-6.1-sol", "gpt-6", "gpt-6-mini"],
    "tier_defaults": {
        "economy": "gpt-6-luna",
        "standard": "gpt-6-luna",
        "strong": "gpt-6.1-sol",
    },
}


def evaluate_risk_rubric(
    scores: dict[str, Any],
    surfaces: list[str] | None = None,
) -> dict[str, Any]:
    surfaces = surfaces or []
    norm_scores = {str(k): int(v) for k, v in scores.items()}
    red_flags: list[str] = []

    sec_keys = {"security_isolation", "auth", "security", "tenancy", "rls", "state_data"}
    if any(norm_scores.get(k, 0) >= 3 for k in sec_keys) or any(s in ("auth", "security", "rls", "tenancy") for s in surfaces):
        red_flags.append("high_risk_security_isolation")

    if norm_scores.get("state_data", 0) >= 3 or norm_scores.get("reversibility", 0) >= 3 or "migration" in surfaces:
        red_flags.append("high_risk_state_data_integrity")

    if norm_scores.get("ui_complexity", 0) >= 3 or ("ui" in surfaces and norm_scores.get("evidence_complexity", 0) >= 3):
        red_flags.append("high_risk_complex_ux")

    if norm_scores.get("cross_system", 0) >= 3 or norm_scores.get("scope", 0) >= 3:
        red_flags.append("high_risk_cross_system_scope")

    composite_score = sum(norm_scores.values())
    max_val = max(norm_scores.values()) if norm_scores else 0

    if red_flags:
        requested_tier = "strong"
        rationale = f"Strong tier selected due to high-risk override: {', '.join(red_flags)}"
    elif composite_score <= 3 and max_val <= 1:
        requested_tier = "economy"
        rationale = f"Economy tier selected (composite score {composite_score})"
    elif composite_score <= 7 and max_val <= 2:
        requested_tier = "standard"
        rationale = f"Standard tier selected (composite score {composite_score})"
    else:
        requested_tier = "strong"
        rationale = f"Strong tier selected (composite score {composite_score})"

    return {
        "routing_policy_version": 1,
        "scores": norm_scores,
        "composite_score": composite_score,
        "red_flags": red_flags,
        "requested_tier": requested_tier,
        "rationale": rationale,
    }


def read_observed_model_configuration(config_path: Path | None = None) -> dict[str, Any]:
    target = config_path or (Path.home() / ".hermes/config.yaml")
    cfg: dict[str, Any] = {
        "read_only": True,
        "config_path": str(target),
        "provider": DEFAULT_CODEX_ALLOWLIST["provider"],
        "allowed_providers": list(DEFAULT_CODEX_ALLOWLIST["allowed_providers"]),
        "allowed_models": list(DEFAULT_CODEX_ALLOWLIST["allowed_models"]),
    }
    if target.is_file():
        try:
            import yaml
            parsed = yaml.safe_load(target.read_text(encoding="utf-8"))
            if isinstance(parsed, dict):
                delegation = parsed.get("delegation", {})
                if isinstance(delegation, dict):
                    cfg["delegation_model"] = delegation.get("model")
                    cfg["delegation_provider"] = delegation.get("provider")
        except Exception:
            pass
    return cfg


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


def _is_supervised_metadata(metadata_json: str | None) -> bool:
    try:
        meta = json.loads(metadata_json or "{}")
    except ValueError:
        return False
    return isinstance(meta, dict) and meta.get("supervised") is True


def _stranded_release_recorded(meta: dict[str, Any]) -> bool:
    """True when ``release_stranded_worker_holds`` recorded its proof for this root (#735, #817).

    A root that was stranded while ACTIVE carries the proof as its termination; one that its own run had already
    verified carries it beside that record, as ``stranded_release``.
    """
    termination = meta.get("termination")
    if not isinstance(termination, dict):
        return False
    if termination.get("outcome") == "foreign_proven_ended":
        return True
    release = meta.get("stranded_release")
    return (termination.get("outcome") == "terminated_verified" and isinstance(release, dict)
            and release.get("outcome") == "foreign_proven_ended")


def _verified_end_recorded(meta: dict[str, Any]) -> bool:
    """True when the supervisor that spawned this root recorded that it verified its end, completely (#817).

    This only says the root may be proven again now; it never releases a hold by itself.
    """
    termination, instance = meta.get("termination"), meta.get("supervisor_instance")
    return (isinstance(termination, dict) and isinstance(instance, str) and bool(instance)
            and termination.get("outcome") == "terminated_verified"
            and termination.get("supervisor_instance") == instance
            and termination.get("surviving_pids") == [] and termination.get("unattributed_pids") == [])


def _payload_digest(payload: Any) -> str:
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest()


def _require_current_review_receipt(feature: sqlite3.Row, cached: dict[str, Any]) -> None:
    previous = cached.get("state") or {}
    fields = ("head_sha", "pr_number", "contract_sha256", "contract_version", "feature_state", "qa_state")
    if feature["ci_state"] != "SUCCESS" or any(feature[field] != previous.get(field) for field in fields):
        raise ControllerError("stale_review_receipt", "$.idempotency_key", "current reviewed state", None,
                              category="ACCEPTANCE_GAP", retryable=False)


def _milestone_evidence_current(conn: sqlite3.Connection, feature: sqlite3.Row, head_sha: str,
                                milestone_id: str | None = None) -> bool:
    rows = conn.execute(
        "SELECT m.state, m.verified_head_sha, m.verified_contract_sha256, "
        "e.head_sha AS evidence_head, e.contract_sha256 AS evidence_contract, e.repository, "
        "e.valid, e.dirty, e.exit_code, e.artifacts_json FROM milestones m LEFT JOIN evidence_records e "
        "ON e.evidence_id = m.verified_evidence_id AND e.feature_id = m.feature_id "
        "AND e.milestone_id = m.milestone_id WHERE m.feature_id = ? AND (? IS NULL OR m.milestone_id = ?)",
        (feature["feature_id"], milestone_id, milestone_id),
    ).fetchall()
    current = bool(rows) and all(
        m["state"] == "VERIFIED" and m["verified_head_sha"] == head_sha
        and m["verified_contract_sha256"] == feature["contract_sha256"]
        and m["evidence_head"] == head_sha and m["evidence_contract"] == feature["contract_sha256"]
        and m["repository"] == feature["repository"] and m["valid"] == 1
        and m["dirty"] == 0 and m["exit_code"] == 0 for m in rows
    )
    if not current:
        return False
    try:
        for row in rows:
            artifacts = json.loads(row["artifacts_json"])
            if not isinstance(artifacts, list) or not artifacts:
                return False
            verify_artifacts(Path(feature["canonical_worktree"]), artifacts)
    except (OSError, ValueError, KeyError, TypeError):
        return False
    return True


def _traceability_reason(conn: sqlite3.Connection, feature_id: str) -> str | None:
    """Refusal reason unless every contract requirement is ``verified`` for the feature's
    current head and contract hash (#150); lists at most 20 offending requirement ids."""
    from .traceability import TraceError, ledger_from_connection, unverified_requirements
    try:
        bad = unverified_requirements(ledger_from_connection(conn, feature_id))
    except (TraceError, KeyError, TypeError, ValueError) as exc:
        return f"TRACEABILITY_UNREADABLE:{type(exc).__name__}"
    return "TRACEABILITY_INCOMPLETE:" + ",".join(bad) if bad else None


def _invalidate_stale_milestones(conn: sqlite3.Connection, feature_id: str, head_sha: str,
                                 contract_sha256: str | None) -> list[str]:
    """Invalidate evidence of another head or contract and return the VERIFIED milestones sent back to QUEUED, so a
    caller can journal them (#669): QUEUED with no verified head is the explicit "re-verify on the new head" state."""
    invalidated = [r[0] for r in conn.execute(
        "SELECT milestone_id FROM milestones WHERE feature_id = ? AND state = 'VERIFIED' "
        "AND (verified_head_sha IS NOT ? OR verified_contract_sha256 IS NOT ?) ORDER BY ordinal",
        (feature_id, head_sha, contract_sha256))]
    conn.execute(
        "UPDATE evidence_records SET valid = 0 WHERE feature_id = ? AND (head_sha IS NOT ? OR contract_sha256 IS NOT ?)",
        (feature_id, head_sha, contract_sha256),
    )
    conn.execute(
        "UPDATE milestones SET state = 'QUEUED', verified_head_sha = NULL, verified_contract_sha256 = NULL, "
        "verified_evidence_id = NULL WHERE feature_id = ? AND state = 'VERIFIED' "
        "AND (verified_head_sha IS NOT ? OR verified_contract_sha256 IS NOT ?)",
        (feature_id, head_sha, contract_sha256),
    )
    return invalidated


def _git_source_is_current(worktree: Path, expected_head: str, allowed_untracked: set[str] | None = None) -> bool:
    try:
        head = git_text(worktree, ["rev-parse", "HEAD"]).strip()
        if head != expected_head or any(run_git(worktree, ["diff", *options, "--quiet", "--"]).returncode != 0
                                        for options in ([], ["--cached"])):
            return False
        untracked = git_text(worktree, ["ls-files", "--others", "--exclude-standard", "-z"]).split("\0")
        return set(filter(None, untracked)).issubset(allowed_untracked or set())
    except (OSError, UnicodeError, subprocess.SubprocessError):  # UnicodeError: a name that is not UTF-8 is dirty
        return False


# ``git diff-tree`` is plumbing: it does not read diff.noprefix, diff.mnemonicPrefix, diff.orderFile, diff.algorithm,
# diff.context or diff.relative, which only the porcelain ``git diff`` reads. The flags and ``-c`` below pin the
# rest (diff.ignoreSubmodules, indent heuristic) so neither user nor repository settings change the paths or hash.
_REPAIR_DIFF_FLAGS = ("-r", "--no-renames", "--no-ext-diff", "--no-textconv", "--no-color", "--no-relative",
                      "--ignore-submodules=none",  # g0:allow:secrets git flag, not a credential (false positive)
                      "--indent-heuristic", "-U3",
                      "--diff-algorithm=myers",  # g0:allow:secrets git flag, not a credential (false positive)
                      "--src-prefix=a/", "--dst-prefix=b/",
                      "--text")  # every file as text whatever its attributes (-diff, binary, diff=driver)
# ``core.attributesFile`` is pinned to nothing; ``info/attributes`` and ``.gitattributes`` cannot be turned off, so the
# hash does not read what they select: ``--text`` above, and the function name of a hunk header (a ``diff=`` driver
# picks it) is cut by ``_without_hunk_functions``.
_REPAIR_GIT_CONFIG = ("-c", "diff.ignoreSubmodules=none", "-c", "core.quotePath=false",
                      "-c", f"core.attributesFile={os.devnull}")
REPAIR_PATH_LIST_LIMIT = 10
_REPAIR_GIT_TIMEOUT_S = 120
_HUNK_HEADER = re.compile(rb"^(@@ [^\n]*? @@)[^\n]*", re.MULTILINE)


def _without_hunk_functions(patch: bytes) -> bytes:
    """``patch`` with the text after the closing ``@@`` of each hunk header removed. Content lines begin with
    ``+``, ``-``, a space or a backslash, so only a header begins with ``@@ ``."""
    return _HUNK_HEADER.sub(rb"\1", patch)


def _repair_git(worktree: Path, args: list[str]) -> subprocess.CompletedProcess[bytes]:
    """Run git in ``worktree`` through the shared hardened helper (``_controller_git``); any failure to run
    is ``repair_commits_unreadable``."""
    try:
        return run_git(worktree, args, config=_REPAIR_GIT_CONFIG, timeout=_REPAIR_GIT_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ControllerError("repair_commits_unreadable", "$.old_head_sha", "readable commits in the feature worktree",
                              str(exc), category="ACCEPTANCE_GAP", retryable=False) from exc


def validate_claimed_repair_paths(paths: Any) -> list[str]:
    """The claimed ``affected_paths`` if each is a plain repo-relative POSIX path, else ``invalid_affected_paths``.

    Nothing is normalised: duplicates, ``./``, ``..``, empty segments, backslashes and absolute paths are refused."""
    if not isinstance(paths, list) or not paths:
        raise ControllerError("invalid_affected_paths", "$.affected_paths", "nonempty list", paths)
    for index, path in enumerate(paths):
        bad = (not isinstance(path, str) or not path or "\\" in path or "\0" in path or path.startswith("/")
               or re.match(r"[A-Za-z]:", path) is not None
               or any(part in ("", ".", "..") for part in path.split("/")))
        if bad:
            raise ControllerError("invalid_affected_paths", f"$.affected_paths[{index}]",
                                  "repo-relative POSIX path without ./, .., empty segments, backslashes or a drive",
                                  path)
    if len(set(paths)) != len(paths):
        raise ControllerError("invalid_affected_paths", "$.affected_paths", "no duplicate paths", paths)
    return list(paths)


def read_repair_change(worktree: Path, old_head: str, new_head: str, claimed: list[str]) -> tuple[list[str], str]:
    """What the repair really changed, read from git in the feature's worktree: ``(sorted paths, sha256 of the diff)``.

    Refuses (``ACCEPTANCE_GAP``, not retryable): ``repair_commits_unreadable`` (a commit is missing or git fails),
    ``repair_not_descendant``, ``repair_change_empty`` and ``repair_paths_mismatch`` (claim differs from the change)."""
    policy: dict[str, Any] = {"category": "ACCEPTANCE_GAP", "retryable": False}
    for sha in (old_head, new_head):
        got = _repair_git(worktree, ["rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}"])
        if got.returncode != 0:
            raise ControllerError("repair_commits_unreadable", "$.new_head_sha",
                                  f"commit {sha} in the feature worktree", sha, **policy)
    ancestry = _repair_git(worktree, ["merge-base", "--is-ancestor", old_head, new_head])
    if ancestry.returncode == 1:
        raise ControllerError("repair_not_descendant", "$.new_head_sha",
                              "new_head_sha is a descendant of old_head_sha", new_head, **policy)
    if ancestry.returncode != 0:
        raise ControllerError("repair_commits_unreadable", "$.new_head_sha", "readable commit history",
                              ancestry.returncode, **policy)
    names = _repair_git(worktree, ["diff-tree", *_REPAIR_DIFF_FLAGS, "--name-only", "-z", old_head, new_head, "--"])
    if names.returncode != 0:
        raise ControllerError("repair_commits_unreadable", "$.new_head_sha", "git diff of the repair succeeds",
                              names.returncode, **policy)
    changed = sorted({os.fsdecode(item) for item in names.stdout.split(b"\0") if item})
    if not changed:
        raise ControllerError("repair_change_empty", "$.new_head_sha", "a repair that changes at least one path",
                              old_head, **policy)
    claimed_set = set(claimed)
    undeclared = sorted(set(changed) - claimed_set)
    unchanged = sorted(claimed_set - set(changed))
    if undeclared or unchanged:
        def shown(items: list[str]) -> str:
            more = len(items) - REPAIR_PATH_LIST_LIMIT
            return json.dumps(items[:REPAIR_PATH_LIST_LIMIT], ensure_ascii=False) + (f" and {more} more" if more > 0 else "")
        raise ControllerError(
            "repair_paths_mismatch", "$.affected_paths",
            f"affected_paths equal to the changed paths; changed but not declared: {shown(undeclared)}; "
            f"declared but not changed: {shown(unchanged)}", claimed, **policy)
    full = _repair_git(worktree, ["diff-tree", *_REPAIR_DIFF_FLAGS, "-p", "--binary", "--full-index", old_head, new_head, "--"])
    if full.returncode != 0:
        raise ControllerError("repair_commits_unreadable", "$.new_head_sha", "git diff of the repair succeeds",
                              full.returncode, **policy)
    return changed, hashlib.sha256(_without_hunk_functions(full.stdout)).hexdigest()


def _generated_receipt_paths(milestone_id: str, artifact_rows: list[dict[str, str]],
                             supplied_artifacts: list[dict[str, str]] | None) -> set[str]:
    if supplied_artifacts or len(artifact_rows) != 1:
        return set()
    path = artifact_rows[0].get("path")
    if os.name == "nt" and isinstance(path, str):
        path = path.replace("\\", "/")
    if isinstance(path, str) and re.fullmatch(
        r"\.apipe/artifacts/controller/" + re.escape(milestone_id) + r"-[0-9a-f-]{36}\.json", path
    ):
        return {path}
    return set()


def _require_safe_receipt_path(worktree: Path, rec_path: Path) -> None:
    """Refuse a receipt path that escapes the worktree or crosses a symlink."""
    if (not rec_path.resolve().is_relative_to(worktree.resolve())
            or any(p.is_symlink() for p in [rec_path, *rec_path.parents] if p != worktree.parent)):
        raise ControllerError("artifact_verification_failed", "$.artifacts", "safe controller receipt path",
                              None, category="SECURITY_INCIDENT", retryable=False)


class _ClosingConnection(sqlite3.Connection):
    """Close after the transaction context commits or rolls back."""

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> Any:
        try:
            return super().__exit__(exc_type, exc, traceback)
        finally:
            self.close()
