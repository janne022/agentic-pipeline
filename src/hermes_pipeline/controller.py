"""Pipeline 2.0 durable controller, milestone leases, DAG scheduling, and recovery.

Uses stdlib sqlite3 with an append-only event journal, materialized state,
optimistic revision compare-and-swap, idempotency payload binding, canonical
worktree writer leases, independent executor reproduction, and atomic outbox.
Model text and worker-supplied verified flags are never transition authorities.
"""
from __future__ import annotations

import datetime as dt
import functools
import hashlib
import inspect
import json
import logging
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import threading
import time
from typing import Any, Callable, Protocol
import uuid
import warnings

from . import ci_admission
from .model_routing import narrow_allowlist, trusted_allowlist
from .process_supervisor import ProcessSupervisor
from . import failure_policy, spec_verification, test_correction
from .protected_set import diff_findings
from .acceptance_executor import digest, freeze, verify_artifacts, verify_frozen, rebaseline
from .landing import verify_github_landing
from .mergeauth import SourceError
from .testing_contracts import (
    CASE_ID,
    HASH,
    ID,
    LAYERS,
    SHA,
    ContractError,
    admit_check,
    require_boundary,
    resolve_strategy,
    PLANNING_FIELDS,
    validate_contract,
    validate_planning_outputs,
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
    "QA_APPROVED": frozenset({"MERGE_READY", "ACTIVE", "CI_WAIT", "PAUSED", "BLOCKED_EXTERNAL"}),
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
    Verifier isolation and supervised dispatch are not provided, so both stay refused.
    """

    def __init__(self, process_supervisor: ProcessSupervisor):
        self._ps = process_supervisor

    def attests_writers_terminated(self, worktree: str, lease_id: str) -> bool:
        # worktree is unused: leases are per worktree.
        return self._ps.attests_writers_terminated(lease_id)

    def attests_verifier_isolation(self, feature_id: str, milestone_id: str) -> bool:
        return False

    def attests_supervised_dispatch(self, feature_id: str) -> bool:
        return False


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


# Verification subprocess timeout (300 s) plus margin for the evidence commit.
VERIFICATION_RESERVATION_TTL = 600.0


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
""" + spec_verification.SCHEMA + test_correction.SCHEMA + failure_policy.SCHEMA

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
    (this feature has an approval, but only for an older hash) or ``pending``
    (no approval; also when the artifact files are missing, then the current
    hash is None). ``approver`` is a name string and is NOT authenticated.
    """
    try:
        contract = json.loads(contract_json or "{}")
    except ValueError:
        contract = {}
    required = bool(contract.get("requires_product_direction")) or any(
        isinstance(m, dict) and m.get("requires_product_direction") for m in contract.get("milestones", []))
    out: dict[str, Any] = {"required": required, "state": "not_required", "current_artifact_hash": None,
                           "approved_artifact_hash": None, "approver": None, "requester": None,
                           "approved_at": None, "approver_authenticated": False}
    if not required:
        return out
    try:
        current: str | None = product_direction_hash(worktree)
    except ControllerError:
        current = None
    out["current_artifact_hash"] = current
    out["state"] = "pending"
    row = conn.execute("SELECT * FROM product_direction_approvals WHERE artifact_hash = ? "
                       "ORDER BY approved_at DESC, approver LIMIT 1", (current,)).fetchone() if current else None
    if row is None:
        row = conn.execute("SELECT * FROM product_direction_approvals WHERE feature_id = ? "
                           "ORDER BY approved_at DESC, approver LIMIT 1", (feature_id,)).fetchone()
        if row is not None:
            out["state"] = "stale"
    else:
        out["state"] = "approved"
    if row is not None:
        out.update(approved_artifact_hash=row["artifact_hash"], approver=row["approver"],
                   requester=row["requester"], approved_at=row["approved_at"])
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
    except (TraceError, KeyError, TypeError) as exc:
        return f"TRACEABILITY_UNREADABLE:{type(exc).__name__}"
    return "TRACEABILITY_INCOMPLETE:" + ",".join(bad) if bad else None


def _invalidate_stale_milestones(conn: sqlite3.Connection, feature_id: str, head_sha: str,
                                 contract_sha256: str | None) -> None:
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


def _git_source_is_current(worktree: Path, expected_head: str, allowed_untracked: set[str] | None = None) -> bool:
    try:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=worktree, text=True).strip()
        if head != expected_head or any(subprocess.run(["git", "diff", *options, "--quiet", "--"], cwd=worktree,
                                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0
                                        for options in ([], ["--cached"])):
            return False
        untracked = subprocess.check_output(["git", "ls-files", "--others", "--exclude-standard", "-z"],
                                            cwd=worktree, text=True).split("\0")
        return set(filter(None, untracked)).issubset(allowed_untracked or set())
    except (OSError, subprocess.SubprocessError):
        return False


def _generated_receipt_paths(milestone_id: str, artifact_rows: list[dict[str, str]],
                             supplied_artifacts: list[dict[str, str]] | None) -> set[str]:
    if supplied_artifacts or len(artifact_rows) != 1:
        return set()
    path = artifact_rows[0].get("path")
    if os.name == "nt" and isinstance(path, str):
        path = path.replace("\\", "/")
    if isinstance(path, str) and re.fullmatch(
        r"\.hermes/artifacts/controller/" + re.escape(milestone_id) + r"-[0-9a-f-]{36}\.json", path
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


class Controller:
    """Transactional SQLite workflow controller for Pipeline 2.0."""

    def __init__(self, db_path: str | Path, *, root: Path | None = None,
                 process_supervisor: ProcessSupervisor | None = None,
                 supervisor: TrustedSupervisor | None = None,
                 ci_admission_authority: ci_admission.CIAdmissionAuthority | None = None):
        self.ci_admission_authority = ci_admission_authority
        self.process_supervisor = process_supervisor
        if supervisor is None and process_supervisor is not None:
            supervisor = ProcessSupervisorAttestation(process_supervisor)
        self.supervisor = supervisor
        self.db_path = Path(db_path).expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.root = (root or Path(__file__).resolve().parents[2]).resolve()
        with self._connect() as conn:
            conn.executescript("""
                BEGIN IMMEDIATE;
                CREATE TEMP TABLE _hpipe_preexisting_schema AS
                    SELECT EXISTS (SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%') AS present;
                CREATE TABLE IF NOT EXISTS controller_verifier_history (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    initialized_without_legacy_schema INTEGER NOT NULL
                );
                INSERT OR IGNORE INTO controller_verifier_history
                    SELECT 1, CASE WHEN present THEN 0 ELSE 1 END FROM _hpipe_preexisting_schema;
                DROP TABLE _hpipe_preexisting_schema;  -- db-guard:allow:db-name-guard #168 temp table created in this transaction
            """ + SCHEMA_SQL + "\nCOMMIT;")
            self._migrate_lease_sequence(conn)
            self._migrate_product_direction_feature(conn)

    @staticmethod
    def _migrate_product_direction_feature(conn: sqlite3.Connection) -> None:
        """Add the display-only ``feature_id`` column to older approval tables (#152).

        Dispatch authorization still keys on the artifact hash alone; the column
        only lets the read model tell a stale approval from none. Old rows stay NULL.
        """
        conn.execute("BEGIN IMMEDIATE")
        try:
            if not any(r[1] == "feature_id" for r in conn.execute("PRAGMA table_info(product_direction_approvals)")):
                conn.execute("ALTER TABLE product_direction_approvals ADD COLUMN feature_id TEXT")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    @staticmethod
    def _migrate_lease_sequence(conn: sqlite3.Connection) -> None:
        """Give DBs created before ``lease_seq`` an explicit acquisition order (#194).

        Backfill follows current rowid order, the order leases were ordered by
        before, so existing fencing decisions are unchanged.
        """
        conn.execute("BEGIN IMMEDIATE")
        try:
            if not any(r[1] == "lease_seq" for r in conn.execute("PRAGMA table_info(leases)")):
                conn.execute("ALTER TABLE leases ADD COLUMN lease_seq INTEGER NOT NULL DEFAULT 0")
            conn.execute("UPDATE leases SET lease_seq = rowid WHERE lease_seq = 0")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, isolation_level=None,
                               factory=_ClosingConnection)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA busy_timeout=30000")
            deadline = time.monotonic() + 30
            while True:
                try:
                    conn.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError as exc:
                    if getattr(exc, "sqlite_errorcode", None) not in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED} or time.monotonic() >= deadline:
                        raise
                    time.sleep(.02)
            conn.execute("PRAGMA foreign_keys=ON")
        except Exception:
            conn.close()
            raise
        return conn

    def _check_idempotency(
        self, conn: sqlite3.Connection, idempotency_key: str, payload: dict[str, Any]
    ) -> dict[str, Any] | None:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ControllerError("missing_idempotency_key", "$.idempotency_key", "nonempty string", idempotency_key)
        p_hash = _payload_digest(payload)
        row = conn.execute(
            "SELECT payload_sha256, result_snapshot_json FROM journal_events WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if row is None:
            return None
        if row["payload_sha256"] != p_hash:
            raise ControllerError(
                "idempotency_payload_conflict",
                "$.idempotency_key",
                f"payload matching sha256 {row['payload_sha256']}",
                payload,
                category="TOOL_SCHEMA_ERROR",
                retryable=False,
                required_action="use a fresh idempotency_key for a new transition payload",
            )
        return json.loads(row["result_snapshot_json"])

    def _require_feature_row(self, conn: sqlite3.Connection, feature_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM features WHERE feature_id = ?", (feature_id,)).fetchone()
        if row is None:
            raise ControllerError("feature_not_found", "$.feature_id", "existing feature_id", feature_id)
        return row

    def _require_ci_admission(self, head_sha: str, receipt: dict[str, Any] | None,
                              run_id: str | None, credential: str | None) -> None:
        """Refuse a SUCCESS claim unless a launcher-credentialed ci_verdict receipt covers this exact head."""
        def refuse(code: str, expected: str, actual: Any) -> ControllerError:
            return ControllerError(code, "$.ci_receipt", expected, actual,
                                   category="ACCEPTANCE_GAP", retryable=False)
        if not ci_admission.platform_supported():
            raise refuse(ci_admission.UNSUPPORTED_CODE, "Linux launcher-issued credential", "unsupported platform")
        authority = self.ci_admission_authority
        if authority is None:
            raise refuse("ci_admission_not_configured", "controller with a CI admission authority", None)
        if not isinstance(receipt, dict):
            raise refuse("ci_receipt_required", "ci_verdict receipt for the exact head", None)
        if receipt.get("state") != "passed":
            raise refuse("ci_receipt_not_passed", "receipt state passed", receipt.get("state"))
        if receipt.get("head") != head_sha:
            raise refuse("ci_receipt_head_mismatch", head_sha, receipt.get("head"))
        if not authority.verify(run_id or "", head_sha, credential):
            raise refuse("ci_credential_invalid", "unexpired credential for this run and head", run_id)

    def _require_revision(self, row: sqlite3.Row, expected_revision: int) -> None:
        if type(expected_revision) is not int or int(row["revision"]) != expected_revision:
            raise ControllerError(
                "stale_revision",
                "$.expected_revision",
                f"current revision {row['revision']}",
                expected_revision,
                category="TOOL_SCHEMA_ERROR",
                retryable=True,
                required_action="re-read feature state and retry with current expected_revision",
            )

    def _require_feature_dependencies(self, conn: sqlite3.Connection, feature_id: str) -> None:
        # Dependencies can only be set while DRAFT with zero worker attempts, and every
        # approval path calls this gate, so a feature with dependencies never reaches
        # milestone verification, checkpoints, recovery or landing. Those methods are
        # deliberately ungated; add the gate there if dependency edits after approval
        # are ever allowed.
        dependencies = [r[0] for r in conn.execute(
            "SELECT depends_on_id FROM feature_dependencies WHERE feature_id = ? ORDER BY depends_on_id", (feature_id,)
        )]
        if dependencies:
            raise ControllerError("feature_dependencies_unverified", "$.feature_dependencies",
                                  "authenticated predecessor completion", dependencies,
                                  category="ACCEPTANCE_GAP", retryable=False,
                                  required_action="wait for a trusted predecessor completion boundary")

    def _worktree_conflict(self, conn: sqlite3.Connection, worktree: str,
                           *, excluding_lease: str | None = None, owner: str | None = None) -> sqlite3.Row | None:
        # ``owner``'s own ACTIVE lease is its tracked writer, fenced by lease
        # identity elsewhere; only other leases, or its own ended ones whose
        # writer may linger, hold the worktree. This scans every lease row and
        # calls realpath on each, so cost grows linearly with the lease count
        # (#169); deliberately unindexed at current scale, ACTIVE rows sort first.
        for lease in conn.execute("SELECT lease_id, feature_id, canonical_worktree, status FROM leases ORDER BY status = 'ACTIVE' DESC"):
            if lease["status"] == "ACTIVE" and owner is not None and lease["feature_id"] == owner:
                continue
            if (lease["lease_id"] != excluding_lease and _worktree_paths_overlap(lease["canonical_worktree"], worktree)
                    and not self._writers_terminated(lease)):
                return lease
        return None

    def _legacy_verifier_history_unknown(self, conn: sqlite3.Connection) -> bool:
        marker = conn.execute("SELECT initialized_without_legacy_schema FROM controller_verifier_history WHERE id = 1").fetchone()
        return marker is None or marker[0] != 1

    def _require_known_verifier_history(self, conn: sqlite3.Connection) -> None:
        if self._legacy_verifier_history_unknown(conn):
            raise ControllerError("worktree_history_unknown", "$.canonical_worktree", "known verifier history", None,
                                  category="ACCEPTANCE_GAP", retryable=False,
                                  required_action="legacy verifier history is unknown; trusted supervision is not yet supported")

    def _require_worktree_available(self, conn: sqlite3.Connection, worktree: str,
                                    *, excluding_lease: str | None = None, owner: str | None = None) -> None:
        self._require_known_verifier_history(conn)
        lease = self._worktree_conflict(conn, worktree, excluding_lease=excluding_lease, owner=owner)
        if lease is None:
            return
        if lease["status"] == "ACTIVE":
            raise ControllerError("worktree_lease_busy", "$.canonical_worktree", "no overlapping active lease",
                                  worktree, category="INFRA_WAIT", retryable=True,
                                  required_action="an active lease exists; termination must also be verified before reuse")
        raise ControllerError("worktree_writer_unverified", "$.canonical_worktree", "verified termination of prior writers",
                              worktree, category="ACCEPTANCE_GAP", retryable=False,
                              required_action="trusted worker supervision is not yet supported; do not reuse this worktree")

    def _require_no_verification_reservation(self, conn: sqlite3.Connection, worktree: str) -> None:
        """Refuse while a verification holds the worktree. Call inside BEGIN IMMEDIATE (#168).

        A reservation past ``expires_at`` is stale (its verifier crashed) and is dropped, the
        same way an ACTIVE lease past its TTL is expired.
        """
        conn.execute("DELETE FROM verification_reservations WHERE expires_at <= ?", (time.time(),))
        for held in conn.execute("SELECT canonical_worktree FROM verification_reservations"):
            if _worktree_paths_overlap(held["canonical_worktree"], worktree):
                raise ControllerError("worktree_verification_in_progress", "$.canonical_worktree",
                                      "no verification reservation on the worktree", worktree,
                                      category="INFRA_WAIT", retryable=True,
                                      required_action="a milestone verification holds this worktree; retry after it ends")

    def _reserve_verification(self, feature_id: str, milestone_id: str, worktree: str) -> str:
        """Atomically reserve ``worktree`` for a verification run, or raise a typed refusal.

        One BEGIN IMMEDIATE transaction checks writer leases and other reservations and inserts,
        so of a concurrent claim and verification exactly one succeeds.
        """
        self.expire_leases()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_no_verification_reservation(conn, worktree)
                for lease in conn.execute("SELECT canonical_worktree FROM leases WHERE status = 'ACTIVE'"):
                    if _worktree_paths_overlap(lease["canonical_worktree"], worktree):
                        raise ControllerError("verification_writer_active", "$.canonical_worktree",
                                              "no active writer lease on the worktree", worktree,
                                              category="INFRA_WAIT", retryable=True,
                                              required_action="release or expire the worker lease before verifying")
                reservation_id = "vres-" + str(uuid.uuid4())
                now = time.time()
                conn.execute(
                    "INSERT INTO verification_reservations VALUES (?, ?, ?, ?, ?, ?)",
                    (reservation_id, feature_id, milestone_id, worktree, now, now + VERIFICATION_RESERVATION_TTL),
                )
                conn.execute("COMMIT")
                return reservation_id
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def _release_verification(self, reservation_id: str) -> None:
        with self._connect() as conn:
            conn.execute("DELETE FROM verification_reservations WHERE reservation_id = ?", (reservation_id,))

    def _writers_terminated(self, lease: dict[str, Any] | sqlite3.Row) -> bool:
        return (self.supervisor is not None and lease["status"] != "ACTIVE"
                and self.supervisor.attests_writers_terminated(lease["canonical_worktree"], lease["lease_id"]) is True)

    def _require_verifier_supervision(self, feature_id: str, milestone_id: str) -> None:
        if self.supervisor is not None and self.supervisor.attests_verifier_isolation(feature_id, milestone_id) is True:
            return
        raise ControllerError("verification_supervision_unsupported", "$.command_argv",
                              "trusted isolated verifier with durable worktree reservation", None,
                              category="ACCEPTANCE_GAP", retryable=False,
                              required_action="verification requires a trusted supervisor; do not execute this command")

    def _require_outbox_supervision(self, feature_id: str) -> None:
        if self.supervisor is not None and self.supervisor.attests_supervised_dispatch(feature_id) is True:
            return
        raise ControllerError("outbox_supervision_unsupported", "$.executor_fn",
                              "supervised dispatch with durable reconciliation", None,
                              category="ACCEPTANCE_GAP", retryable=False,
                              required_action="pending actions cannot execute until supervised dispatch is supported")

    def _require_verified_dependencies(self, conn: sqlite3.Connection, feature_id: str, milestone: sqlite3.Row) -> None:
        feature = self._require_feature_row(conn, feature_id)
        for dep in json.loads(milestone["depends_on_json"]):
            if not _milestone_evidence_current(conn, feature, feature["head_sha"], dep):
                raise ControllerError("milestone_dependency_unsatisfied", "$.depends_on",
                                      f"dependency {dep} verified on current head and contract", dep)

    def _owned_receipt_paths(self, conn: sqlite3.Connection, feature: sqlite3.Row) -> set[str]:
        entries = conn.execute(
            "SELECT j.milestone_id AS milestone_id, j.details_json AS details_json, e.artifacts_json AS artifacts_json "
            "FROM journal_events j LEFT JOIN evidence_records e ON e.feature_id = j.feature_id "
            "AND e.milestone_id = j.milestone_id AND e.evidence_id = "
            "CASE WHEN json_valid(j.details_json) THEN json_extract(j.details_json, '$.evidence_id') END "
            "WHERE j.feature_id = ? AND j.event_type = 'MILESTONE_VERIFIED' ORDER BY j.seq",
            (feature["feature_id"],),
        ).fetchall()
        paths: set[str] = set()
        for entry in entries:
            try:
                details = json.loads(entry["details_json"])
                marker = details.get("controller_generated_artifacts")
                if entry["artifacts_json"] is None or not isinstance(marker, list) or marker != json.loads(entry["artifacts_json"]):
                    continue
                generated = _generated_receipt_paths(entry["milestone_id"], marker, None)
                if generated:
                    verify_artifacts(Path(feature["canonical_worktree"]), marker)
                    paths.update(generated)
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                continue
        return paths

    def _require_dependency_worktree_current(self, conn: sqlite3.Connection, feature: sqlite3.Row, milestone: sqlite3.Row) -> None:
        if json.loads(milestone["depends_on_json"]) and not _git_source_is_current(
            Path(feature["canonical_worktree"]), feature["head_sha"], self._owned_receipt_paths(conn, feature)
        ):
            raise ControllerError("stale_dependency_worktree", "$.canonical_worktree",
                                  "clean worktree on the recorded prerequisite head", feature["canonical_worktree"],
                                  category="ACCEPTANCE_GAP", retryable=False)

    def _append_journal(
        self,
        conn: sqlite3.Connection,
        *,
        feature_id: str,
        milestone_id: str | None,
        event_type: str,
        actor_role: str,
        run_id: str | None,
        lease_id: str | None,
        expected_revision: int,
        new_revision: int,
        source_head_sha: str | None,
        contract_hash: str | None,
        evidence_ids: list[str],
        idempotency_key: str,
        payload_for_idempotency: dict[str, Any],
        details: dict[str, Any],
        result_snapshot: dict[str, Any],
    ) -> str:
        event_id = "evt-" + str(uuid.uuid4())
        conn.execute(
            """
            INSERT INTO journal_events (
                event_id, feature_id, milestone_id, event_type, occurred_at,
                actor_role, run_id, lease_id, expected_revision, new_revision,
                source_head_sha, contract_hash, evidence_ids_json,
                idempotency_key, payload_sha256, details_json, result_snapshot_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                feature_id,
                milestone_id,
                event_type,
                _now_iso(),
                actor_role,
                run_id,
                lease_id,
                expected_revision,
                new_revision,
                source_head_sha,
                contract_hash,
                json.dumps(evidence_ids),
                idempotency_key,
                _payload_digest(payload_for_idempotency),
                json.dumps(details, sort_keys=True),
                json.dumps(result_snapshot, sort_keys=True),
            ),
        )
        return event_id

    def _serialize_feature(self, conn: sqlite3.Connection, feature_id: str) -> dict[str, Any]:
        row = self._require_feature_row(conn, feature_id)
        card = conn.execute(
            "SELECT title, description FROM feature_card_metadata WHERE feature_id = ?", (feature_id,)
        ).fetchone()
        feature_dependencies = [r[0] for r in conn.execute(
            "SELECT depends_on_id FROM feature_dependencies WHERE feature_id = ? ORDER BY depends_on_id", (feature_id,)
        )]
        m_rows = conn.execute(
            "SELECT * FROM milestones WHERE feature_id = ? ORDER BY ordinal ASC",
            (feature_id,),
        ).fetchall()
        milestones: dict[str, Any] = {}
        for m in m_rows:
            milestones[m["milestone_id"]] = {
                "id": m["milestone_id"],
                "ordinal": m["ordinal"],
                "state": m["state"],
                "depends_on": json.loads(m["depends_on_json"]),
                "requirements": json.loads(m["requirements_json"]),
                "case_ids": json.loads(m["case_ids_json"]),
                "surfaces": json.loads(m["surfaces_json"]),
                "risk": m["risk"],
                "architecture": m["architecture"],
                "visible_behavior": bool(m["visible_behavior"]),
                "active_lease_id": m["active_lease_id"],
                "verified_head_sha": m["verified_head_sha"],
                "verified_contract_sha256": m["verified_contract_sha256"],
                "verified_evidence_id": m["verified_evidence_id"],
                "checkpoint": json.loads(m["checkpoint_json"]) if m["checkpoint_json"] else None,
                "open_defects": json.loads(m["open_defects_json"]),
            }
        active_leases = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM leases WHERE feature_id = ? AND status = 'ACTIVE'",
                (feature_id,),
            ).fetchall()
        ]
        own_lease = active_leases[0]["lease_id"] if len(active_leases) == 1 else None
        worktree_conflict = self._worktree_conflict(conn, row["canonical_worktree"], excluding_lease=own_lease,
                                                    owner=row["feature_id"])
        worktree_hold = None
        if self._legacy_verifier_history_unknown(conn):
            worktree_hold = "This database has unknown legacy verifier history; trusted supervision is not yet supported."
        elif worktree_conflict is not None:
            worktree_hold = ("An overlapping worktree has an active lease." if worktree_conflict["status"] == "ACTIVE"
                             else "A previous worker may still write here; trusted worker supervision is not yet supported.")

        missing_requirements: list[str] = []
        if row["contract_json"] and row["contract_json"] != "{}":
            try:
                c_data = json.loads(row["contract_json"])
                req_list = c_data.get("requirements", [])
                verified_reqs = set()
                for m in milestones.values():
                    if m["state"] == "VERIFIED":
                        verified_reqs.update(m.get("requirements", []))
                for r in req_list:
                    rid = r.get("id")
                    if rid and rid not in verified_reqs:
                        missing_requirements.append(rid)
            except Exception:
                pass

        feat_state = row["feature_state"]
        ci_state = row["ci_state"]
        qa_state = row["qa_state"]
        all_milestones_verified = bool(milestones) and all(m["state"] == "VERIFIED" for m in milestones.values())

        if feat_state in ("INIT", "DEFINED", "DRAFT"):
            next_action = "APPROVE_CONTRACT"
        elif not all_milestones_verified:
            if active_leases:
                next_action = "EXECUTE_MILESTONE"
            else:
                next_action = "SCHEDULE_OR_LEASE_MILESTONE"  # g0:allow:secrets docs/pipeline-v2/program.md public action label, not a credential
        elif row["pr_number"] is None:
            next_action = "PUBLISH_PR"
        elif ci_state in ("PENDING", "RUNNING", "QUEUED"):
            next_action = "WAIT_FOR_CI"
        elif ci_state == "FAILED":
            next_action = "FIX_CI_FAILURE"
        elif ci_state == "SUCCESS" and qa_state in ("PENDING", "NONE", "UNREVIEWED"):
            next_action = "REQUEST_FINAL_QA"
        elif qa_state == "DEFECTS_FOUND":
            next_action = "BOUNDED_REPAIR"
        elif qa_state == "APPROVED" and not bool(row["landing_verified"]):
            if feat_state == "MERGING":
                next_action = "VERIFY_LANDING"
            else:
                next_action = "EVALUATE_AND_SUBMIT_RELEASE"  # g0:allow:secrets docs/pipeline-v2/program.md public action label, not a credential
        elif bool(row["landing_verified"]):
            next_action = "FEATURE_COMPLETE"
        else:
            next_action = "CHECK_DECISION"

        if worktree_hold:
            next_action = "WAIT_FOR_WORKTREE_SUPERVISION"  # g0:allow:secrets public state label
        if feature_dependencies:
            next_action = "WAIT_FOR_DEPENDENCIES"  # g0:allow:secrets docs/portable-lifecycle-contract.md public state label

        t_rows = conn.execute(
            "SELECT cost FROM telemetry_events WHERE feature_id = ?",
            (feature_id,),
        ).fetchall()
        if t_rows and all(r["cost"] != "NOT_MEASURED" for r in t_rows):
            cost_val = f"{sum(float(r['cost']) for r in t_rows):.4f}"
        else:
            cost_val = "NOT_MEASURED"

        return {
            "feature_id": row["feature_id"],
            "feature_dependencies": feature_dependencies,
            "card": dict(card) if card else {"title": feature_id, "description": ""},
            "repository": row["repository"],
            "worktree_path": row["worktree_path"],
            "canonical_worktree": row["canonical_worktree"],
            "branch": row["branch"],
            "base_sha": row["base_sha"],
            "head_sha": row["head_sha"],
            "feature_state": row["feature_state"],
            "qa_state": row["qa_state"],
            "ci_state": row["ci_state"],
            "contract_version": row["contract_version"],
            "contract_sha256": row["contract_sha256"],
            "harness_sha256": row["harness_sha256"],
            "pr_number": row["pr_number"],
            "revision": row["revision"],
            "landing_sha": row["landing_sha"] if "landing_sha" in row.keys() else None,
            "landing_verified": bool(row["landing_verified"]) if "landing_verified" in row.keys() else False,
            "source": {
                "repository": row["repository"],
                "worktree_path": row["worktree_path"],
                "canonical_worktree": row["canonical_worktree"],
                "branch": row["branch"],
                "base_sha": row["base_sha"],
                "head_sha": row["head_sha"],
                "landing_sha": row["landing_sha"] if "landing_sha" in row.keys() else None,
                "landing_verified": bool(row["landing_verified"]) if "landing_verified" in row.keys() else False,
            },
            "contract": {
                "version": row["contract_version"],
                "contract_sha256": row["contract_sha256"],
                "harness_sha256": row["harness_sha256"],
            },
            "missing_requirements": missing_requirements,
            "next_safe_action": next_action,
            "worktree_hold": worktree_hold,
            "verification_unavailable_reason": (
                "Independent verification requires trusted worktree supervision, which is not yet supported."
                if not (self.supervisor is not None and any(
                    self.supervisor.attests_verifier_isolation(feature_id, mid) is True for mid in milestones))
                else "Available only where the attached supervisor attests isolation."),
            "cost": cost_val,
            "counters": {
                "substantive_qa_reviews": row["substantive_qa_reviews"],
                "source_repair_rounds": row["source_repair_rounds"],
                "targeted_qa_verifications": row["targeted_qa_verifications"],
                "administrative_retries": row["administrative_retries"],
                "worker_attempts": row["worker_attempts"],
                "runtime_continuations": row["runtime_continuations"],
            },
            "milestones": milestones,
            "active_leases": active_leases,
        }

    def get_feature(self, feature_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            return self._serialize_feature(conn, feature_id)

    def _product_direction_state(self, conn: sqlite3.Connection, feature_id: str) -> dict[str, Any]:
        row = self._require_feature_row(conn, feature_id)
        return product_direction_projection(conn, feature_id, row["contract_json"], row["canonical_worktree"])

    def get_product_direction(self, feature_id: str) -> dict[str, Any]:
        """Read-only checkpoint state (#152): required, state, hashes, approver (not authenticated).

        Kept out of ``get_feature``/``_serialize_feature``: it is derived live from the
        files, so it must not enter journal snapshots or idempotent receipts.
        """
        with self._connect() as conn:
            return {"feature_id": feature_id, **self._product_direction_state(conn, feature_id)}

    def list_feature_cards(self) -> list[dict[str, Any]]:
        """List existing controller features and their presentation metadata."""
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT f.feature_id, f.repository, f.feature_state, f.ci_state, f.qa_state, f.revision, "
                "COALESCE(c.title, f.feature_id) AS title, COALESCE(c.description, '') AS description "
                "FROM features f LEFT JOIN feature_card_metadata c ON c.feature_id = f.feature_id "
                "ORDER BY f.feature_id"
            ).fetchall()
            return [dict(row) for row in rows]

    def update_feature_card(
        self, feature_id: str, *, title: str, description: str,
        expected_revision: int, idempotency_key: str,
    ) -> dict[str, Any]:
        """Update presentation metadata without changing lifecycle state."""
        if not isinstance(title, str) or not title.strip():
            raise ControllerError("invalid_title", "$.title", "nonempty string", title)
        if not isinstance(description, str):
            raise ControllerError("invalid_description", "$.description", "string", description)
        payload = {"op": "update_feature_card", "feature_id": feature_id,
                   "title": title.strip(), "description": description}
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cached = self._check_idempotency(conn, idempotency_key, payload)
                if cached is not None:
                    conn.execute("COMMIT")
                    return cached
                row = self._require_feature_row(conn, feature_id)
                self._require_revision(row, expected_revision)
                conn.execute(
                    "INSERT INTO feature_card_metadata (feature_id, title, description) VALUES (?, ?, ?) "
                    "ON CONFLICT(feature_id) DO UPDATE SET title = excluded.title, description = excluded.description",
                    (feature_id, payload["title"], description),
                )
                revision = expected_revision + 1
                conn.execute("UPDATE features SET revision = ?, updated_at = ? WHERE feature_id = ?",
                             (revision, _now_iso(), feature_id))
                snapshot = self._serialize_feature(conn, feature_id)
                self._append_journal(
                    conn, feature_id=feature_id, milestone_id=None, event_type="FEATURE_CARD_UPDATED",
                    actor_role="controller", run_id=None, lease_id=None,
                    expected_revision=expected_revision, new_revision=revision,
                    source_head_sha=row["head_sha"], contract_hash=row["contract_sha256"],
                    evidence_ids=[], idempotency_key=idempotency_key, payload_for_idempotency=payload,
                    details={"title": payload["title"], "description": description}, result_snapshot=snapshot,
                )
                conn.execute("COMMIT")
                return snapshot
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def dependency_add_blocked(self, feature_id: str) -> bool:
        """True when prior outbox actions forbid adding dependencies to this feature."""
        with self._connect() as conn:
            return self._has_outbox_rows(conn, feature_id)

    @staticmethod
    def _has_outbox_rows(conn: sqlite3.Connection, feature_id: str) -> bool:
        return conn.execute("SELECT 1 FROM outbox WHERE feature_id = ? LIMIT 1", (feature_id,)).fetchone() is not None

    def set_feature_dependencies(self, feature_id: str, *, dependencies: list[str],
                                 expected_revision: int, idempotency_key: str) -> dict[str, Any]:
        """Set acyclic predecessors before work starts; completion trust is not yet available."""
        if (not isinstance(dependencies, list) or any(not isinstance(x, str) or not re.fullmatch(ID, x) for x in dependencies)
                or len(set(dependencies)) != len(dependencies)):
            raise ControllerError("invalid_feature_dependencies", "$.dependencies", "unique feature IDs", dependencies)
        wanted = sorted(dependencies)
        payload = {"op": "set_feature_dependencies", "feature_id": feature_id, "dependencies": wanted}
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                row = self._require_feature_row(conn, feature_id)
                cached = self._check_idempotency(conn, idempotency_key, payload)
                if cached is not None:
                    if row["revision"] != cached.get("revision"):
                        raise ControllerError("stale_dependency_receipt", "$.idempotency_key", "current dependency receipt",
                                              idempotency_key, category="ACCEPTANCE_GAP", retryable=False)
                    conn.execute("COMMIT")
                    return cached
                self._require_revision(row, expected_revision)
                if row["feature_state"] != "DRAFT" or row["worker_attempts"] != 0:
                    raise ControllerError("dependency_edit_not_allowed", "$.feature_state", "draft before contract approval",
                                          row["feature_state"], category="ACCEPTANCE_GAP", retryable=False)
                if wanted and self._has_outbox_rows(conn, feature_id):
                    raise ControllerError("dependency_outbox_exists", "$.dependencies", "no prior outbox actions",
                                          wanted, category="ACCEPTANCE_GAP", retryable=False)
                for dep in wanted:
                    self._require_feature_row(conn, dep)
                adjacency: dict[str, set[str]] = {}
                for edge in conn.execute("SELECT feature_id, depends_on_id FROM feature_dependencies"):
                    if edge["feature_id"] != feature_id:
                        adjacency.setdefault(edge["feature_id"], set()).add(edge["depends_on_id"])
                adjacency[feature_id] = set(wanted)
                pending = list(wanted)
                visited: set[str] = set()
                while pending:
                    candidate = pending.pop()
                    if candidate == feature_id:
                        raise ControllerError("feature_dependency_cycle", "$.dependencies", "acyclic dependencies",
                                              wanted, category="ACCEPTANCE_GAP", retryable=False)
                    if candidate not in visited:
                        visited.add(candidate)
                        pending.extend(adjacency.get(candidate, ()))
                conn.execute("DELETE FROM feature_dependencies WHERE feature_id = ?", (feature_id,))
                conn.executemany("INSERT INTO feature_dependencies (feature_id, depends_on_id) VALUES (?, ?)",
                                 [(feature_id, dep) for dep in wanted])
                revision = int(row["revision"]) + 1
                conn.execute("UPDATE features SET revision = ?, updated_at = ? WHERE feature_id = ?",
                             (revision, _now_iso(), feature_id))
                state = self._serialize_feature(conn, feature_id)
                self._append_journal(
                    conn, feature_id=feature_id, milestone_id=None, event_type="FEATURE_DEPENDENCIES_UPDATED",
                    actor_role="controller", run_id=None, lease_id=None, expected_revision=row["revision"],
                    new_revision=revision, source_head_sha=row["head_sha"], contract_hash=row["contract_sha256"],
                    evidence_ids=[], idempotency_key=idempotency_key, payload_for_idempotency=payload,
                    details={"dependencies": wanted}, result_snapshot=state,
                )
                conn.execute("COMMIT")
                return state
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def list_events(self, feature_id: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM journal_events WHERE feature_id = ? ORDER BY seq ASC",
                (feature_id,),
            ).fetchall()
            return [
                {
                    "seq": r["seq"],
                    "event_id": r["event_id"],
                    "feature_id": r["feature_id"],
                    "milestone_id": r["milestone_id"],
                    "event_type": r["event_type"],
                    "occurred_at": r["occurred_at"],
                    "actor_role": r["actor_role"],
                    "run_id": r["run_id"],
                    "lease_id": r["lease_id"],
                    "expected_revision": r["expected_revision"],
                    "new_revision": r["new_revision"],
                    "source_head_sha": r["source_head_sha"],
                    "contract_hash": r["contract_hash"],
                    "evidence_ids": json.loads(r["evidence_ids_json"]),
                    "idempotency_key": r["idempotency_key"],
                    "details": json.loads(r["details_json"]),
                }
                for r in rows
            ]

    def record_run_trace_note(self, feature_id: str, *, note: dict[str, Any], idempotency_key: str) -> dict[str, Any]:
        """Append one run-trace note (#265) to the journal without changing feature state or revision.

        The event carries expected_revision == new_revision, so concurrent callers' expected
        revisions stay valid and journal replay still chains. A replayed key returns the first result.
        """
        payload = {"op": "run_trace_note", "feature_id": feature_id, "note": note}
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cached = self._check_idempotency(conn, idempotency_key, payload)
                if cached is not None:
                    conn.execute("COMMIT")
                    return cached
                row = self._require_feature_row(conn, feature_id)
                result = {"feature_id": feature_id, "recorded": True, "note": note}
                self._append_journal(
                    conn, feature_id=feature_id, milestone_id=None, event_type="RUN_TRACE_NOTE",
                    actor_role=note["recorded_by"], run_id=None, lease_id=None,
                    expected_revision=row["revision"], new_revision=row["revision"],
                    source_head_sha=row["head_sha"], contract_hash=row["contract_sha256"], evidence_ids=[],
                    idempotency_key=idempotency_key, payload_for_idempotency=payload,
                    details=note, result_snapshot=result)
                conn.execute("COMMIT")
                return result
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def verify_journal_replay(self, feature_id: str) -> bool:
        """Verify materialized revision and state match the append-only journal tail."""
        with self._connect() as conn:
            conn.execute("BEGIN")
            state = self._serialize_feature(conn, feature_id)
            events = conn.execute(
                "SELECT expected_revision, new_revision, event_type, details_json "
                "FROM journal_events WHERE feature_id = ? ORDER BY seq ASC", (feature_id,)
            ).fetchall()
            if not events:
                return False
            for idx, ev in enumerate(events):
                if idx == 0 and ev["expected_revision"] != 0:
                    return False
                if idx > 0 and ev["expected_revision"] != events[idx - 1]["new_revision"]:
                    return False
            card_events = [ev for ev in events if ev["event_type"] == "FEATURE_CARD_UPDATED"]
            expected_card = json.loads(card_events[-1]["details_json"]) if card_events else {"title": feature_id, "description": ""}
            dep_events = [ev for ev in events if ev["event_type"] == "FEATURE_DEPENDENCIES_UPDATED"]
            expected_deps = json.loads(dep_events[-1]["details_json"])["dependencies"] if dep_events else []
            return (events[-1]["new_revision"] == state["revision"] and state["card"] == expected_card
                    and state["feature_dependencies"] == expected_deps)

    def create_feature(
        self,
        feature_id: str,
        *,
        repository: str,
        worktree_path: str,
        branch: str,
        base_sha: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        if not isinstance(feature_id, str) or not re.fullmatch(ID, feature_id):
            raise ControllerError("invalid_feature_id", "$.feature_id", ID, feature_id)
        if not isinstance(base_sha, str) or not re.fullmatch(SHA, base_sha):
            raise ControllerError("invalid_base_sha", "$.base_sha", SHA, base_sha)
        canon = canonical_worktree_path(worktree_path)
        idem_payload = {
            "op": "create_feature",
            "feature_id": feature_id,
            "repository": repository,
            "canonical_worktree": canon,
            "branch": branch,
            "base_sha": base_sha,
        }
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    conn.execute("COMMIT")
                    return cached
                existing = conn.execute("SELECT 1 FROM features WHERE feature_id = ?", (feature_id,)).fetchone()
                if existing is not None:
                    raise ControllerError("feature_already_exists", "$.feature_id", "new feature_id", feature_id)
                now = _now_iso()
                conn.execute(
                    """
                    INSERT INTO features (
                        feature_id, repository, worktree_path, canonical_worktree,
                        branch, base_sha, head_sha, feature_state, qa_state, ci_state,
                        revision, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'DRAFT', 'NOT_REQUESTED', 'NOT_STARTED', 1, ?, ?)
                    """,
                    (feature_id, repository, str(worktree_path), canon, branch, base_sha, base_sha, now, now),
                )
                snapshot = self._serialize_feature(conn, feature_id)
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=None,
                    event_type="FEATURE_CREATED",
                    actor_role="controller",
                    run_id=None,
                    lease_id=None,
                    expected_revision=0,
                    new_revision=1,
                    source_head_sha=base_sha,
                    contract_hash=None,
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details={"repository": repository, "branch": branch, "canonical_worktree": canon},
                    result_snapshot=snapshot,
                )
                conn.execute("COMMIT")
                return snapshot
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def approve_contract(
        self,
        feature_id: str,
        *,
        contract: dict[str, Any],
        expected_revision: int,
        approver: str,
        idempotency_key: str,
    ) -> dict[str, Any]:
        if not isinstance(approver, str) or not approver.strip():
            raise ControllerError("invalid_approver", "$.approver", "nonempty approver string", approver)
        topo_order = validate_milestone_dag(contract)
        try:
            validate_planning_outputs(contract)
        except ContractError as exc:
            raise ControllerError(
                exc.code, exc.field_path, exc.expected_schema, None,
                category="TOOL_SCHEMA_ERROR", retryable=exc.retryable, required_action=exc.required_action,
            ) from exc
        idem_payload = {
            "op": "approve_contract",
            "feature_id": feature_id,
            "contract": contract,
            "approver": approver.strip(),
        }
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_feature_dependencies(conn, feature_id)
                row = self._require_feature_row(conn, feature_id)
                self._require_worktree_available(conn, row["canonical_worktree"], owner=feature_id)
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    conn.execute("COMMIT")
                    return cached
                self._require_revision(row, expected_revision)
                if not can_transition_feature(row["feature_state"], "CONTRACT_APPROVED") and row["feature_state"] not in {
                    "READY",
                    "ACTIVE",
                    "QA_DEFECTS",
                }:
                    raise ControllerError(
                        "illegal_feature_transition",
                        "$.feature_state",
                        "DRAFT or re-approval state",
                        row["feature_state"],
                    )
                worktree = Path(row["canonical_worktree"])
                baseline = freeze(worktree) if worktree.is_dir() else {}
                baseline_sha = digest(baseline)
                new_rev = int(row["revision"]) + 1
                conn.execute("DELETE FROM milestones WHERE feature_id = ?", (feature_id,))
                for idx, m in enumerate(contract["milestones"]):
                    conn.execute(
                        """
                        INSERT INTO milestones (
                            feature_id, milestone_id, ordinal, state,
                            depends_on_json, requirements_json, case_ids_json,
                            surfaces_json, risk, architecture, visible_behavior
                        ) VALUES (?, ?, ?, 'QUEUED', ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            feature_id,
                            m["id"],
                            idx,
                            json.dumps(m.get("depends_on", [])),
                            json.dumps(m["requirements"]),
                            json.dumps(m["case_ids"]),
                            json.dumps(m.get("surfaces", ["controller"])),
                            m.get("risk", "high"),
                            m.get("architecture", "controller-sqlite"),
                            1 if m.get("visible_behavior", False) else 0,
                        ),
                    )
                conn.execute(
                    """
                    UPDATE features
                       SET feature_state = 'READY',
                           contract_version = ?,
                           contract_sha256 = ?,
                           contract_json = ?,
                           harness_baseline_json = ?,
                           harness_sha256 = ?,
                           revision = ?,
                           updated_at = ?
                     WHERE feature_id = ? AND revision = ?
                    """,
                    (
                        int(contract["version"]),
                        contract["contract_sha256"],
                        json.dumps(contract, sort_keys=True),
                        json.dumps(baseline, sort_keys=True),
                        baseline_sha,
                        new_rev,
                        _now_iso(),
                        feature_id,
                        expected_revision,
                    ),
                )
                snapshot = self._serialize_feature(conn, feature_id)
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=None,
                    event_type="CONTRACT_APPROVED",
                    actor_role=approver.strip(),
                    run_id=None,
                    lease_id=None,
                    expected_revision=expected_revision,
                    new_revision=new_rev,
                    source_head_sha=row["head_sha"],
                    contract_hash=contract["contract_sha256"],
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details={"topological_order": topo_order, "harness_sha256": baseline_sha},
                    result_snapshot=snapshot,
                )
                conn.execute("COMMIT")
                return snapshot
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def _require_product_direction(self, conn: sqlite3.Connection, feature: sqlite3.Row, milestone_id: str) -> None:
        """Refuse dispatch of flagged UI work without approval of the CURRENT artifact hash (#152)."""
        if not _contract_requires_product_direction(feature["contract_json"], milestone_id):
            return
        current = product_direction_hash(feature["canonical_worktree"])
        row = conn.execute("SELECT 1 FROM product_direction_approvals WHERE artifact_hash = ?", (current,)).fetchone()
        if row is None:
            raise ControllerError(
                "product_direction_unapproved", "$.product_direction", f"approval for artifact hash {current}", None,
                category="RUN_PROTOCOL_ERROR", retryable=False,
                required_action="record an independent product-direction approval for the current artifact hash",
            )

    def approve_product_direction(
        self, feature_id: str, *, approver: str, requester: str, artifact_hash: str
    ) -> dict[str, Any]:
        """Record a product-direction approval (name string, NOT authenticated).

        ``requester`` is the session/worker that produced the artifacts. The
        approver must differ from it and from every worker that held a lease on
        this feature, and must name the hash it reviewed; a hash that no longer
        matches the files is refused, so changed artifacts need re-approval.
        """
        for label, value in (("approver", approver), ("requester", requester)):
            if not isinstance(value, str) or not value.strip():
                raise ControllerError(f"invalid_{label}", f"$.{label}", "nonempty string", value)
        approver, requester = approver.strip(), requester.strip()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                feature = self._require_feature_row(conn, feature_id)
                workers = {r["worker_id"].casefold() for r in conn.execute(
                    "SELECT worker_id FROM leases WHERE feature_id = ?", (feature_id,))}
                if approver.casefold() == requester.casefold() or approver.casefold() in workers:
                    raise ControllerError("self_approval_refused", "$.approver", "approver independent of requester and workers",
                                          approver, category="RUN_PROTOCOL_ERROR", retryable=False)
                current = product_direction_hash(feature["canonical_worktree"])
                if artifact_hash != current:
                    raise ControllerError("product_direction_hash_mismatch", "$.artifact_hash", current, artifact_hash,
                                          category="RUN_PROTOCOL_ERROR", required_action="review the current artifacts and approve their hash")
                now = _now_iso()
                conn.execute("INSERT OR IGNORE INTO product_direction_approvals "
                             "(artifact_hash, approver, requester, approved_at, feature_id) VALUES (?, ?, ?, ?, ?)",
                             (current, approver, requester, now, feature_id))
                conn.execute("COMMIT")
                return {"artifact_hash": current, "approver": approver, "requester": requester, "approved_at": now}
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def _require_spec_verification(self, conn: sqlite3.Connection, feature: sqlite3.Row, worker_id: str) -> None:
        """Refuse dispatch of a v2 contract without an ACCEPTED verdict for its CURRENT hash (#148)."""
        if not spec_verification.requires_verdict(feature["contract_json"]):
            return
        latest = conn.execute(
            "SELECT verdict, verifier FROM spec_verifications WHERE feature_id = ? AND contract_hash = ? "
            "AND contract_version = ? ORDER BY verification_id DESC LIMIT 1",
            (feature["feature_id"], feature["contract_sha256"], feature["contract_version"]),
        ).fetchone()
        found = latest["verdict"] if latest else None
        if found != "ACCEPTED":
            raise ControllerError(
                "spec_verification_required", "$.spec_verification", "ACCEPTED verdict for the current contract hash",
                found or "missing", category="RUN_PROTOCOL_ERROR", retryable=False,
                required_action="record an independent ACCEPTED spec-verification verdict for the current contract hash",
            )
        if worker_id.casefold() == latest["verifier"].casefold():
            raise ControllerError(
                "spec_verifier_not_independent", "$.worker_id", "implementer other than the spec verifier", worker_id,
                category="RUN_PROTOCOL_ERROR", retryable=False)

    def record_spec_verification(
        self, feature_id: str, *, verifier: str, planner: str, contract_hash: str, verdict: str, findings: list[str],
    ) -> dict[str, Any]:
        """Record a spec-verification verdict (verifier name is NOT authenticated, owner decision D1).

        ``contract_hash`` is the hash the verifier reviewed; if it is no longer the
        feature's current hash the record is refused as stale. The verifier must
        differ from the planner, the session that approved the contract and every
        worker that has held a lease on the feature.
        """
        for label, value in (("verifier", verifier), ("planner", planner)):
            if spec_verification.clean_name(value) is None:
                raise ControllerError(f"invalid_{label}", f"$.{label}", "nonempty string", value)
        verifier, planner = verifier.strip(), planner.strip()
        problem = spec_verification.validate_verdict(verdict, findings)
        if problem is not None:
            raise ControllerError(problem, "$.verdict", "ACCEPTED|REJECTED|INCONCLUSIVE with findings list of strings",
                                  {"verdict": verdict, "findings": findings})
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                feature = self._require_feature_row(conn, feature_id)
                if not feature["contract_sha256"]:
                    raise ControllerError("contract_not_approved", "$.contract_hash", "approved contract", None,
                                          category="RUN_PROTOCOL_ERROR", retryable=False)
                if contract_hash != feature["contract_sha256"]:
                    raise ControllerError("stale_spec_verification", "$.contract_hash", feature["contract_sha256"], contract_hash,
                                          category="RUN_PROTOCOL_ERROR", retryable=False,
                                          required_action="review the current contract and record the verdict against its hash")
                version = spec_verification.contract_schema_version(feature["contract_json"])
                if version != spec_verification.GATED_SCHEMA_VERSION:
                    raise ControllerError("spec_verification_not_applicable", "$.schema_version",
                                          spec_verification.GATED_SCHEMA_VERSION, version,
                                          category="RUN_PROTOCOL_ERROR", retryable=False)
                approver_row = conn.execute(
                    "SELECT actor_role FROM journal_events WHERE feature_id = ? AND event_type = 'CONTRACT_APPROVED' "
                    "AND contract_hash = ? ORDER BY seq DESC LIMIT 1", (feature_id, contract_hash)).fetchone()
                workers = {r["worker_id"] for r in conn.execute("SELECT worker_id FROM leases WHERE feature_id = ?", (feature_id,))}
                roles = spec_verification.conflicting_roles(
                    verifier, planner=planner, approver=approver_row["actor_role"] if approver_row else None, workers=workers)
                if roles:
                    raise ControllerError("spec_verifier_not_independent", "$.verifier", "verifier independent of planner, "
                                          "contract approver and implementers", {"verifier": verifier, "also": roles},
                                          category="RUN_PROTOCOL_ERROR", retryable=False)
                scope = spec_verification.asvs_evidence(feature["contract_json"])
                if scope is not None:
                    findings = [*findings, scope["note"]]
                now = _now_iso()
                conn.execute(
                    "INSERT INTO spec_verifications (feature_id, contract_hash, schema_version, contract_version, verifier, "
                    "planner, verdict, findings_json, recorded_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (feature_id, contract_hash, version, feature["contract_version"], verifier, planner, verdict,
                     json.dumps(findings), now))
                conn.execute("COMMIT")
                return {"feature_id": feature_id, "contract_hash": contract_hash, "schema_version": version,
                        "contract_version": feature["contract_version"], "verifier": verifier, "planner": planner,
                        "verdict": verdict, "findings": list(findings), "recorded_at": now,
                        **({"asvs": scope} if scope is not None else {})}
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def _valid_corrections(self, conn: sqlite3.Connection, feature: sqlite3.Row, worktree: Path) -> list[sqlite3.Row]:
        """Approved corrections still bound to the current contract hash and diff hash."""
        out = []
        for row in conn.execute("SELECT * FROM test_corrections WHERE feature_id = ? AND status = 'APPROVED' "
                                "AND contract_hash = ?", (feature["feature_id"], feature["contract_sha256"])):
            try:
                current = test_correction.correction_diff_hash(worktree, feature["base_sha"], json.loads(row["paths_json"]))
            except (OSError, ValueError, subprocess.SubprocessError):
                continue
            if current == row["diff_hash"]:
                out.append(row)
        return out

    @staticmethod
    def _correction_hash(feature: sqlite3.Row, paths: list[str]) -> str:
        try:
            return test_correction.correction_diff_hash(Path(feature["canonical_worktree"]), feature["base_sha"], paths)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            raise ControllerError("invalid_correction_scope", "$.paths", "diffable paths", str(exc)) from exc

    def request_test_correction(
        self, feature_id: str, *, requester: str, reason: str, paths: list[str], case_ids: list[str] | None = None,
        diff_hash: str,
    ) -> dict[str, Any]:
        """File a correction request for protected tests (requester name is NOT authenticated).

        ``diff_hash`` must be the hash of the current diff of ``paths`` (see
        ``test_correction.correction_diff_hash``), so the approver reviews exactly it.
        """
        for label, value in (("requester", requester), ("reason", reason)):
            if spec_verification.clean_name(value) is None:
                raise ControllerError(f"invalid_{label}", f"$.{label}", "nonempty string", value)
        clean_paths, clean_cases = test_correction.clean_strings(paths), test_correction.clean_strings(case_ids or [])
        if not clean_paths or clean_cases is None:
            raise ControllerError("invalid_correction_scope", "$.paths", "nonempty list of paths, list of case ids",
                                  {"paths": paths, "case_ids": case_ids})
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                feature = self._require_feature_row(conn, feature_id)
                if not feature["contract_sha256"]:
                    raise ControllerError("contract_not_approved", "$.contract_hash", "approved contract", None,
                                          category="RUN_PROTOCOL_ERROR", retryable=False)
                current = self._correction_hash(feature, clean_paths)
                if diff_hash != current:
                    raise ControllerError("stale_test_correction", "$.diff_hash", current, diff_hash,
                                          category="RUN_PROTOCOL_ERROR", retryable=False)
                cur = conn.execute(
                    "INSERT INTO test_corrections (feature_id, requester, reason, paths_json, case_ids_json, diff_hash, "
                    "contract_hash, status, requested_at) VALUES (?, ?, ?, ?, ?, ?, ?, 'REQUESTED', ?)",
                    (feature_id, requester.strip(), reason.strip(), json.dumps(clean_paths), json.dumps(clean_cases),
                     current, feature["contract_sha256"], _now_iso()))
                conn.execute("COMMIT")
                return {"correction_id": cur.lastrowid, "status": "REQUESTED", "paths": clean_paths, "case_ids": clean_cases,
                        "diff_hash": current, "contract_hash": feature["contract_sha256"]}
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def approve_test_correction(
        self, feature_id: str, correction_id: int, *, approver: str, diff_hash: str, contract_hash: str,
    ) -> dict[str, Any]:
        """Approve a correction (approver name is NOT authenticated, owner decision D1).

        The approver must differ from the requester, the session that approved
        the contract and every worker that leased the feature, and must name the
        diff hash and contract hash it reviewed; either no longer matching is
        refused as stale. Approval invalidates evidence of the affected milestones.
        """
        if spec_verification.clean_name(approver) is None:
            raise ControllerError("invalid_approver", "$.approver", "nonempty string", approver)
        approver = approver.strip()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                feature = self._require_feature_row(conn, feature_id)
                row = conn.execute("SELECT * FROM test_corrections WHERE correction_id = ? AND feature_id = ?",
                                   (correction_id, feature_id)).fetchone()
                if row is None or row["status"] != "REQUESTED":
                    raise ControllerError("correction_not_pending", "$.correction_id", "pending correction request",
                                          row["status"] if row else None, category="RUN_PROTOCOL_ERROR", retryable=False)
                current = self._correction_hash(feature, json.loads(row["paths_json"]))
                if (contract_hash != feature["contract_sha256"] or row["contract_hash"] != feature["contract_sha256"]
                        or diff_hash != current or row["diff_hash"] != current):
                    raise ControllerError("stale_test_correction", "$.diff_hash", [current, feature["contract_sha256"]],
                                          [diff_hash, contract_hash], category="RUN_PROTOCOL_ERROR", retryable=False,
                                          required_action="review the current diff and contract and approve their hashes")
                approver_row = conn.execute(
                    "SELECT actor_role FROM journal_events WHERE feature_id = ? AND event_type = 'CONTRACT_APPROVED' "
                    "AND contract_hash = ? ORDER BY seq DESC LIMIT 1", (feature_id, contract_hash)).fetchone()
                workers = {r["worker_id"] for r in conn.execute("SELECT worker_id FROM leases WHERE feature_id = ?", (feature_id,))}
                roles = spec_verification.conflicting_roles(
                    approver, planner=row["requester"], approver=approver_row["actor_role"] if approver_row else None,
                    workers=workers)
                if roles:
                    raise ControllerError("self_approval_refused", "$.approver", "approver independent of requester, "
                                          "contract approver and workers", {"approver": approver, "also": roles},
                                          category="RUN_PROTOCOL_ERROR", retryable=False)
                now = _now_iso()
                conn.execute("UPDATE test_corrections SET status = 'APPROVED', approver = ?, approved_at = ? "
                             "WHERE correction_id = ?", (approver, now, correction_id))
                wanted = set(json.loads(row["case_ids_json"]))
                affected = [m["milestone_id"] for m in conn.execute(
                    "SELECT milestone_id, case_ids_json FROM milestones WHERE feature_id = ?", (feature_id,)).fetchall()
                    if not wanted or wanted & set(json.loads(m["case_ids_json"]))]
                for mid in affected:
                    conn.execute("UPDATE evidence_records SET valid = 0 WHERE feature_id = ? AND milestone_id = ?",
                                 (feature_id, mid))
                    conn.execute(
                        "UPDATE milestones SET state = 'QUEUED', verified_head_sha = NULL, verified_contract_sha256 = NULL, "
                        "verified_evidence_id = NULL WHERE feature_id = ? AND milestone_id = ? AND state = 'VERIFIED'",
                        (feature_id, mid))
                conn.execute("COMMIT")
                return {"correction_id": correction_id, "status": "APPROVED", "approver": approver,
                        "invalidated_milestones": affected, "approved_at": now}
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def _uncleared_failure(self, conn: sqlite3.Connection, feature: sqlite3.Row, milestone_id: str) -> sqlite3.Row | None:
        """First unresolved owner decision or oracle failure without a covering approved correction."""
        corrections = None
        for row in failure_policy.open_blocking(conn, feature["feature_id"], milestone_id):
            if row["decision"] != failure_policy.DECISION_TEST_CORRECTION:
                return row
            if corrections is None:
                corrections = self._valid_corrections(conn, feature, Path(feature["canonical_worktree"]))
            if not failure_policy.covered_by_correction(row, corrections):
                return row
        return None

    def _require_failure_decision_clear(self, conn: sqlite3.Connection, feature: sqlite3.Row, milestone_id: str) -> None:
        """Refuse an implementer retry while a typed failure decision is open (#151)."""
        row = self._uncleared_failure(conn, feature, milestone_id)
        if row is None:
            return
        raise ControllerError(
            "failure_decision_open", "$.milestone_id", "no open failure decision", row["decision"],
            category="ACCEPTANCE_GAP", retryable=False,
            required_action={
                failure_policy.DECISION_TEST_CORRECTION: "request_test_correction and obtain an independent approval; "
                                                         "an implementer may not rewrite the test",
                failure_policy.DECISION_OWNER: "owner/planner resolves the specification ambiguity",
                failure_policy.DECISION_EXHAUSTED: "owner decides: resolve_failure_decision to grant a new budget",
            }[row["decision"]])

    def record_failed_attempt(
        self, feature_id: str, milestone_id: str, *, recorder: str, idempotency_key: str, failing_ids: list[str],
        output: str = "", infrastructure_error: bool = False, oracle_invalid: bool = False,
        spec_ambiguous: bool = False, passed_on_rerun: bool = False,
        config: failure_policy.PolicyConfig | None = None,
    ) -> dict[str, Any]:
        """Append a failed attempt with its bounded handoff artifact and routing decision (#151).

        The ledger row is never rewritten (only resolved), so attempt counts and
        escalation decisions survive retries. Budget-exhausted and ambiguous-spec
        decisions move the milestone to BLOCKED_EXTERNAL; others to FAILED_RETRYABLE.
        """
        for label, value in (("recorder", recorder), ("idempotency_key", idempotency_key)):
            if spec_verification.clean_name(value) is None:
                raise ControllerError(f"invalid_{label}", f"$.{label}", "nonempty string", value)
        cfg = config or failure_policy.PolicyConfig()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                feature = self._require_feature_row(conn, feature_id)
                m_row = conn.execute("SELECT * FROM milestones WHERE feature_id = ? AND milestone_id = ?",
                                     (feature_id, milestone_id)).fetchone()
                if m_row is None:
                    raise ControllerError("milestone_not_found", "$.milestone_id", "existing milestone", milestone_id)
                if m_row["active_lease_id"] is not None:
                    raise ControllerError("failure_lease_active", "$.milestone.active_lease_id", "released lease",
                                          m_row["active_lease_id"], category="RUN_PROTOCOL_ERROR", retryable=True)
                row = failure_policy.record(
                    conn, feature_id=feature_id, milestone_id=milestone_id, recorded_by=recorder.strip(),
                    head_sha=feature["head_sha"] or "", contract_hash=feature["contract_sha256"] or "",
                    evidence={"failing_ids": failing_ids, "output": output, "infrastructure_error": infrastructure_error,
                              "oracle_invalid": oracle_invalid, "spec_ambiguous": spec_ambiguous,
                              "passed_on_rerun": passed_on_rerun},
                    idempotency_key=idempotency_key.strip(), created_at=_now_iso(), config=cfg)
                target = "BLOCKED_EXTERNAL" if row["decision"] in failure_policy.BLOCKING_STATE else "FAILED_RETRYABLE"
                if m_row["state"] != target and can_transition_milestone(m_row["state"], target):
                    conn.execute("UPDATE milestones SET state = ? WHERE feature_id = ? AND milestone_id = ?",
                                 (target, feature_id, milestone_id))
                conn.execute("COMMIT")
                return failure_policy.row_dict(row)
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def plan_retry(
        self, feature_id: str, milestone_id: str, *, router: Any = None, role: str = "backend-worker",
        config: failure_policy.PolicyConfig | None = None,
    ) -> dict[str, Any]:
        """Dispatch decision for the next attempt: action, resume context and model route.

        ``router`` is a ``DispatchRouter``. An escalated retry asks it for the strong tier
        (``run_override={"tier": "strong"}``); an unavailable model raises, with no fallback.
        The context is the latest bounded artifact plus prior-attempt summaries, never a transcript.
        """
        cfg = config or failure_policy.PolicyConfig()
        with self._connect() as conn:
            feature = self._require_feature_row(conn, feature_id)
            blocked = self._uncleared_failure(conn, feature, milestone_id)
            row = blocked or failure_policy.latest_open(conn, feature_id, milestone_id)
            if row is None:
                return {"action": "none", "retry": False}
            decision = row["decision"]
            if blocked is None and decision not in failure_policy.RETRYABLE:
                decision = failure_policy.DECISION_RETRY  # oracle row cleared by a covering correction
            out: dict[str, Any] = {"action": decision, "attempt": row["attempt_no"],
                                   "classification": row["classification"],
                                   "retry": decision in failure_policy.RETRYABLE}
            if not out["retry"]:
                return out
            out["context"] = failure_policy.resume_context(conn, feature_id, milestone_id, row, cfg.handoff.max_excerpt_bytes)
        if router is not None:
            override = {"tier": failure_policy.STRONG_TIER} if decision == failure_policy.DECISION_RETRY_STRONG else None
            out["route"] = router.route("implement", role, run_override=override)
        return out

    def resolve_failure_decision(self, feature_id: str, milestone_id: str, *, decider: str, resolution: str) -> dict[str, Any]:
        """Owner/planner resolves a blocked or ambiguity decision; the milestone is requeued
        and the product-failure budget restarts. Earlier attempts stay in the ledger."""
        for label, value in (("decider", decider), ("resolution", resolution)):
            if spec_verification.clean_name(value) is None:
                raise ControllerError(f"invalid_{label}", f"$.{label}", "nonempty string", value)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_feature_row(conn, feature_id)
                row = next((r for r in reversed(failure_policy.open_blocking(conn, feature_id, milestone_id))
                            if r["decision"] in failure_policy.BLOCKING_STATE), None)
                if row is None:
                    raise ControllerError("no_failure_decision_open", "$.milestone_id", "open owner decision",
                                          None, category="RUN_PROTOCOL_ERROR", retryable=False)
                workers = {r["worker_id"] for r in conn.execute("SELECT worker_id FROM leases WHERE feature_id = ?", (feature_id,))}
                if decider.strip().casefold() in {w.casefold() for w in workers} | {row["recorded_by"].casefold()}:
                    raise ControllerError("self_resolution_refused", "$.decider", "decider independent of workers and recorder",
                                          decider, category="RUN_PROTOCOL_ERROR", retryable=False)
                now = _now_iso()
                conn.execute("UPDATE failure_attempts SET budget_reset = 1 WHERE feature_id = ? AND milestone_id = ?",
                             (feature_id, milestone_id))
                conn.execute("UPDATE failure_attempts SET resolved_by = ?, resolved_at = ?, resolution = ? "
                             "WHERE feature_id = ? AND milestone_id = ? AND resolved_at IS NULL AND decision IN (?, ?)",
                             (decider.strip(), now, resolution.strip(), feature_id, milestone_id,
                              *sorted(failure_policy.BLOCKING_STATE)))
                conn.execute("UPDATE milestones SET state = 'QUEUED' WHERE feature_id = ? AND milestone_id = ? "
                             "AND state = 'BLOCKED_EXTERNAL'", (feature_id, milestone_id))
                conn.execute("COMMIT")
                return {"feature_id": feature_id, "milestone_id": milestone_id, "resolved_by": decider.strip(), "resolved_at": now}
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def failure_attempts(self, feature_id: str, milestone_id: str | None = None) -> list[dict[str, Any]]:
        """Audit view: every recorded failed attempt, oldest first."""
        sql, args = "SELECT * FROM failure_attempts WHERE feature_id = ?", [feature_id]
        if milestone_id is not None:
            sql, args = sql + " AND milestone_id = ?", args + [milestone_id]
        with self._connect() as conn:
            return [failure_policy.row_dict(r) for r in conn.execute(sql + " ORDER BY attempt_id", args)]

    def _earliest_ready_milestone(self,conn: sqlite3.Connection, feature_id: str) -> str | None:
        feature = self._require_feature_row(conn, feature_id)
        rows = conn.execute(
            "SELECT * FROM milestones WHERE feature_id = ? ORDER BY ordinal ASC",
            (feature_id,),
        ).fetchall()
        by_id = {r["milestone_id"]: r for r in rows}
        for r in rows:
            if r["state"] in {"QUEUED", "CHECKPOINTED", "FAILED_RETRYABLE"}:
                deps = json.loads(r["depends_on_json"])
                if all(d in by_id and _milestone_evidence_current(conn, feature, feature["head_sha"], d) for d in deps):
                    return r["milestone_id"]
        return None

    def schedule_next_milestone(
        self,
        feature_id: str,
        *,
        expected_revision: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        idem_payload = {"op": "schedule_next_milestone", "feature_id": feature_id}
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_feature_dependencies(conn, feature_id)
                row = self._require_feature_row(conn, feature_id)
                self._require_worktree_available(conn, row["canonical_worktree"], owner=feature_id)
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    if row["revision"] != (cached.get("state") or {}).get("revision"):
                        raise ControllerError("stale_schedule_receipt", "$.idempotency_key", "current schedule receipt",
                                              idempotency_key, category="RUN_PROTOCOL_ERROR", retryable=False)
                    cached_milestone = cached.get("scheduled_milestone_id")
                    if cached_milestone is not None:
                        milestone = conn.execute("SELECT * FROM milestones WHERE feature_id = ? AND milestone_id = ?",
                                                 (feature_id, cached_milestone)).fetchone()
                        if milestone is None:
                            raise ControllerError("stale_schedule_receipt", "$.idempotency_key", "current milestone", idempotency_key)
                        self._require_dependency_worktree_current(conn, row, milestone)
                    conn.execute("COMMIT")
                    return cached
                self._require_revision(row, expected_revision)
                if row["feature_state"] not in {"READY", "ACTIVE", "QA_DEFECTS"}:
                    raise ControllerError(
                        "illegal_feature_transition",
                        "$.feature_state",
                        "READY, ACTIVE, or QA_DEFECTS",
                        row["feature_state"],
                    )
                next_mid = self._earliest_ready_milestone(conn, feature_id)
                if next_mid is not None:
                    milestone = conn.execute("SELECT * FROM milestones WHERE feature_id = ? AND milestone_id = ?",
                                             (feature_id, next_mid)).fetchone()
                    self._require_dependency_worktree_current(conn, row, milestone)
                new_rev = int(row["revision"]) + 1
                if next_mid is not None:
                    new_f_state = "ACTIVE"
                elif row["feature_state"] != "QA_DEFECTS" and _milestone_evidence_current(conn, row, row["head_sha"]):
                    new_f_state = "INTEGRATION_READY"
                else:
                    # No available work can mean an active lease or blocked
                    # dependency; it does not establish integration readiness.
                    new_f_state = row["feature_state"]
                conn.execute(
                    "UPDATE features SET feature_state = ?, revision = ?, updated_at = ? WHERE feature_id = ?",
                    (new_f_state, new_rev, _now_iso(), feature_id),
                )
                state = self._serialize_feature(conn, feature_id)
                res = {"scheduled_milestone_id": next_mid, "state": state}
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=next_mid,
                    event_type="MILESTONE_SCHEDULED",
                    actor_role="controller",
                    run_id=None,
                    lease_id=None,
                    expected_revision=expected_revision,
                    new_revision=new_rev,
                    source_head_sha=row["head_sha"],
                    contract_hash=row["contract_sha256"],
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details={"scheduled_milestone_id": next_mid},
                    result_snapshot=res,
                )
                conn.execute("COMMIT")
                return res
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def expire_leases(self, *, now_epoch: float | None = None) -> list[str]:
        now = float(now_epoch if now_epoch is not None else time.time())
        expired_ids: list[str] = []
        if self.process_supervisor is not None:
            with self._connect() as conn:
                due = conn.execute("SELECT feature_id, milestone_id, lease_id FROM leases "
                                   "WHERE status = 'ACTIVE' AND expires_at <= ?", (now,)).fetchall()
            for d in due:
                self._terminate_supervised_before_txn(d["feature_id"], d["milestone_id"], d["lease_id"],
                                                      idempotency_key=None, expected_revision=None)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                rows = conn.execute(
                    "SELECT * FROM leases WHERE status = 'ACTIVE' AND expires_at <= ?",
                    (now,),
                ).fetchall()
                for l_row in rows:
                    lid = l_row["lease_id"]
                    fid = l_row["feature_id"]
                    mid = l_row["milestone_id"]
                    try:
                        self._stop_supervised_writers_for_release(conn, lid)
                    except ControllerError:
                        # Fail closed (#168): the lease stays ACTIVE (worktree held, worker transitions
                        # refused because the TTL passed) until recover_interrupted_worker reports it.
                        continue
                    feature = self._require_feature_row(conn, fid)
                    conn.execute(
                        "UPDATE leases SET status = 'EXPIRED', fenced_reason = 'ttl_expired' WHERE lease_id = ?",
                        (lid,),
                    )
                    conn.execute(
                        """
                        UPDATE milestones
                           SET active_lease_id = NULL,
                               state = CASE WHEN state IN ('LEASED', 'RUNNING') THEN 'CHECKPOINTED' ELSE state END
                         WHERE feature_id = ? AND milestone_id = ? AND active_lease_id = ?
                        """,
                        (fid, mid, lid),
                    )
                    new_rev = int(feature["revision"]) + 1
                    conn.execute("UPDATE features SET revision = ?, updated_at = ? WHERE feature_id = ?",
                                 (new_rev, _now_iso(), fid))
                    state = self._serialize_feature(conn, fid)
                    details = {"lease_id": lid, "expired_at": now, "expires_at": l_row["expires_at"]}
                    self._append_journal(
                        conn, feature_id=fid, milestone_id=mid, event_type="MILESTONE_LEASE_EXPIRED",  # g0:allow:secrets docs/portable-lifecycle-contract.md public event enum
                        actor_role="controller", run_id=l_row["run_id"], lease_id=lid,
                        expected_revision=feature["revision"], new_revision=new_rev,
                        source_head_sha=feature["head_sha"], contract_hash=feature["contract_sha256"],
                        evidence_ids=[], idempotency_key="lease-expiry-" + str(uuid.uuid4()),
                        payload_for_idempotency={"op": "expire_lease", "lease_id": lid},
                        details=details, result_snapshot=state,
                    )
                    expired_ids.append(lid)
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return expired_ids

    def acquire_lease(
        self,
        feature_id: str,
        milestone_id: str,
        *,
        worker_id: str,
        run_id: str,
        expected_revision: int,
        ttl_seconds: int = 1800,
        idempotency_key: str,
    ) -> dict[str, Any]:
        if not isinstance(worker_id, str) or not worker_id.strip():
            raise ControllerError("invalid_worker_id", "$.worker_id", "nonempty string", worker_id)
        if not isinstance(run_id, str) or not run_id.strip():
            raise ControllerError("invalid_run_id", "$.run_id", "nonempty string", run_id)
        idem_payload = {
            "op": "acquire_lease",
            "feature_id": feature_id,
            "milestone_id": milestone_id,
            "worker_id": worker_id.strip(),
            "run_id": run_id.strip(),
        }
        self.expire_leases()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_feature_dependencies(conn, feature_id)
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    lease_id = (cached.get("lease") or {}).get("lease_id")
                    self._require_active_lease(conn, feature_id, milestone_id, lease_id)
                    current = self._require_feature_row(conn, feature_id)
                    if current["revision"] != (cached.get("state") or {}).get("revision"):
                        raise ControllerError("stale_lease_receipt", "$.idempotency_key", "current lease receipt",
                                              idempotency_key, category="RUN_PROTOCOL_ERROR", retryable=False)
                    milestone = conn.execute("SELECT * FROM milestones WHERE feature_id = ? AND milestone_id = ?",
                                             (feature_id, milestone_id)).fetchone()
                    if milestone is None:
                        raise ControllerError("stale_lease_receipt", "$.idempotency_key", "current milestone", idempotency_key)
                    self._require_dependency_worktree_current(conn, current, milestone)
                    self._require_worktree_available(conn, current["canonical_worktree"], excluding_lease=lease_id)
                    conn.execute("COMMIT")
                    return cached
                f_row = self._require_feature_row(conn, feature_id)
                self._require_revision(f_row, expected_revision)
                if f_row["feature_state"] not in {"READY", "ACTIVE", "QA_DEFECTS"}:
                    raise ControllerError(
                        "illegal_feature_transition",
                        "$.feature_state",
                        "READY, ACTIVE, or QA_DEFECTS",
                        f_row["feature_state"],
                    )
                self._require_worktree_available(conn, f_row["canonical_worktree"])  # no owner exemption: a second lease is a second writer
                self._require_no_verification_reservation(conn, f_row["canonical_worktree"])
                m_row = conn.execute(
                    "SELECT * FROM milestones WHERE feature_id = ? AND milestone_id = ?",
                    (feature_id, milestone_id),
                ).fetchone()
                if m_row is None:
                    raise ControllerError("milestone_not_found", "$.milestone_id", "existing milestone", milestone_id)
                if not can_transition_milestone(m_row["state"], "LEASED") and m_row["state"] != "CHECKPOINTED":
                    raise ControllerError(
                        "illegal_milestone_transition",
                        "$.milestone.state",
                        "QUEUED, CHECKPOINTED, or FAILED_RETRYABLE",
                        m_row["state"],
                    )
                self._require_verified_dependencies(conn, feature_id, m_row)
                self._require_dependency_worktree_current(conn, f_row, m_row)
                self._require_product_direction(conn, f_row, milestone_id)
                self._require_spec_verification(conn, f_row, worker_id.strip())
                self._require_failure_decision_clear(conn, f_row, milestone_id)
                now = time.time()
                lease_id = "lease-" + str(uuid.uuid4())
                try:
                    conn.execute(
                        """
                        INSERT INTO leases (
                            lease_id, feature_id, milestone_id, canonical_worktree,
                            worker_id, run_id, status, acquired_at, expires_at, lease_seq
                        ) VALUES (?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?,
                                  (SELECT COALESCE(MAX(lease_seq), 0) + 1 FROM leases))
                        """,
                        (
                            lease_id,
                            feature_id,
                            milestone_id,
                            f_row["canonical_worktree"],
                            worker_id.strip(),
                            run_id.strip(),
                            now,
                            now + max(1, int(ttl_seconds)),
                        ),
                    )
                except sqlite3.IntegrityError as exc:
                    raise ControllerError(
                        "worktree_lease_busy",
                        "$.canonical_worktree",
                        "exclusive active worktree lease",
                        f_row["canonical_worktree"],
                    ) from exc

                new_rev = int(f_row["revision"]) + 1
                conn.execute(
                    "UPDATE milestones SET state = 'RUNNING', active_lease_id = ? WHERE feature_id = ? AND milestone_id = ?",
                    (lease_id, feature_id, milestone_id),
                )
                conn.execute(
                    """
                    UPDATE features
                       SET feature_state = 'ACTIVE',
                           worker_attempts = worker_attempts + 1,
                           revision = ?,
                           updated_at = ?
                     WHERE feature_id = ?
                    """,
                    (new_rev, _now_iso(), feature_id),
                )
                state = self._serialize_feature(conn, feature_id)
                lease_obj = {
                    "lease_id": lease_id,
                    "feature_id": feature_id,
                    "milestone_id": milestone_id,
                    "canonical_worktree": f_row["canonical_worktree"],
                    "worker_id": worker_id.strip(),
                    "run_id": run_id.strip(),
                    "status": "ACTIVE",
                    "acquired_at": now,
                    "expires_at": now + max(1, int(ttl_seconds)),
                }
                res = {"lease": lease_obj, "state": state}
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=milestone_id,
                    event_type="MILESTONE_LEASE_ACQUIRED",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                    actor_role="controller",
                    run_id=run_id.strip(),
                    lease_id=lease_id,
                    expected_revision=expected_revision,
                    new_revision=new_rev,
                    source_head_sha=f_row["head_sha"],
                    contract_hash=f_row["contract_sha256"],
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details=lease_obj,
                    result_snapshot=res,
                )
                conn.execute("COMMIT")
                return res
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def _require_active_lease(
        self, conn: sqlite3.Connection, feature_id: str, milestone_id: str, lease_id: str
    ) -> sqlite3.Row:
        l_row = conn.execute("SELECT * FROM leases WHERE lease_id = ?", (lease_id,)).fetchone()
        m_row = conn.execute(
            "SELECT active_lease_id FROM milestones WHERE feature_id = ? AND milestone_id = ?",
            (feature_id, milestone_id),
        ).fetchone()
        if (
            l_row is None
            or l_row["status"] != "ACTIVE"
            or l_row["feature_id"] != feature_id
            or l_row["milestone_id"] != milestone_id
            or m_row is None
            or m_row["active_lease_id"] != lease_id
            or float(l_row["expires_at"]) <= time.time()
        ):
            raise ControllerError(
                "stale_or_fenced_lease",
                "$.lease_id",
                "active unfenced lease for this feature and milestone",
                lease_id,
                category="RUN_PROTOCOL_ERROR",
                retryable=False,
                required_action="stop writing from stale worker; only the active lease owner may record transitions",
            )
        feature = self._require_feature_row(conn, feature_id)
        self._require_worktree_available(conn, feature["canonical_worktree"], excluding_lease=lease_id, owner=feature_id)
        return l_row

    def _historical_worker_receipt(self, conn: sqlite3.Connection, feature_id: str, milestone_id: str,
                                   lease_id: str, cached: dict[str, Any], reason: str) -> dict[str, Any]:
        feature = self._require_feature_row(conn, feature_id)
        lease = conn.execute("SELECT * FROM leases WHERE lease_id = ?", (lease_id,)).fetchone()
        if (lease is None or lease["feature_id"] != feature_id or lease["milestone_id"] != milestone_id
                or lease["status"] != "RELEASED" or lease["fenced_reason"] != reason
                or cached.get("revision") != feature["revision"]):
            raise ControllerError("stale_worker_receipt", "$.idempotency_key", "current historical worker receipt", None,
                                  category="RUN_PROTOCOL_ERROR", retryable=False)
        self._require_worktree_available(conn, feature["canonical_worktree"], excluding_lease=lease_id, owner=feature_id)
        return {**cached, "receipt_observation": "historical_unverified", "worktree_reuse_authorized": False}

    def build_session_package(self, feature_id: str, milestone_id: str) -> dict[str, Any]:
        """Assemble a compact, source-pinned fresh-session package without chat history."""
        with self._connect() as conn:
            return self._build_session_package(conn, feature_id, milestone_id)

    def _build_session_package(self, conn: sqlite3.Connection, feature_id: str, milestone_id: str) -> dict[str, Any]:
        f_row = self._require_feature_row(conn, feature_id)
        m_row = conn.execute(
            "SELECT * FROM milestones WHERE feature_id = ? AND milestone_id = ?",
            (feature_id, milestone_id),
        ).fetchone()
        if m_row is None:
            raise ControllerError("milestone_not_found", "$.milestone_id", "existing milestone", milestone_id)
        all_m = conn.execute(
            "SELECT milestone_id, state, verified_head_sha, verified_evidence_id FROM milestones WHERE feature_id = ? ORDER BY ordinal ASC",
            (feature_id,),
        ).fetchall()
        verified_m = [
            {
                "milestone_id": r["milestone_id"],
                "head_sha": r["verified_head_sha"],
                "evidence_id": r["verified_evidence_id"],
            }
            for r in all_m
            if r["state"] == "VERIFIED"
        ]
        surfaces = json.loads(m_row["surfaces_json"])
        strategy, skills = resolve_strategy(
            self.root,
            milestone_id,
            surfaces,
            m_row["risk"],
            m_row["architecture"],
            bool(m_row["visible_behavior"]),
        )
        worktree = Path(f_row["canonical_worktree"])
        current_head = f_row["head_sha"]
        dirty = None
        if (worktree / ".git").exists():
            try:
                current_head = subprocess.check_output(
                    ["git", "rev-parse", "HEAD"], cwd=worktree, text=True
                ).strip()
                dirty = bool(
                    subprocess.check_output(["git", "status", "--porcelain"], cwd=worktree, text=True).strip()
                )
            except Exception:
                dirty = None
        return {
            "feature_id": feature_id,
            "contract_version": f_row["contract_version"],
            "contract_sha256": f_row["contract_sha256"],
            "milestone_id": milestone_id,
            "milestone_status": m_row["state"],
            "canonical_worktree": f_row["canonical_worktree"],
            "branch": f_row["branch"],
            "base_sha": f_row["base_sha"],
            "head_sha": current_head,
            "dirty": dirty,
            "required_requirements": json.loads(m_row["requirements_json"]),
            "required_scenarios": json.loads(m_row["case_ids_json"]),
            "previously_verified_milestones": verified_m,
            "open_substantive_defects": json.loads(m_row["open_defects_json"]),
            "checkpoint": json.loads(m_row["checkpoint_json"]) if m_row["checkpoint_json"] else None,
            "strategy": strategy,
            "loaded_skills": {k: digest(v.encode("utf-8")) for k, v in skills.items()},
            "completion_rule": "checkpoint, milestone_done, genuinely_blocked; NEVER feature_done from worker text",
        }

    def record_checkpoint(
        self,
        feature_id: str,
        milestone_id: str,
        *,
        lease_id: str,
        head_sha: str,
        changed_paths: list[str],
        tests_run: list[str],
        open_criteria: list[str],
        owned_resources: list[str],
        next_command: list[str],
        expected_revision: int,
        idempotency_key: str,
        actor_role: str = "worker",
    ) -> dict[str, Any]:
        _require_request_actor(actor_role)
        if not isinstance(head_sha, str) or not re.fullmatch(SHA, head_sha):
            raise ControllerError("invalid_head_sha", "$.head_sha", SHA, head_sha)
        ckpt = {
            "head_sha": head_sha,
            "changed_paths": list(changed_paths),
            "tests_run": list(tests_run),
            "open_criteria": list(open_criteria),
            "owned_resources": list(owned_resources),
            "next_command": list(next_command),
            "recorded_at": _now_iso(),
        }
        idem_payload = {
            "op": "record_checkpoint",
            "feature_id": feature_id,
            "milestone_id": milestone_id,
            "lease_id": lease_id,
            "checkpoint": {key: value for key, value in ckpt.items() if key != "recorded_at"},
        }
        if actor_role != "worker":
            idem_payload["actor_role"] = actor_role
        self._terminate_supervised_before_txn(feature_id, milestone_id, lease_id, idempotency_key=idempotency_key,
                                              expected_revision=expected_revision)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    cached = self._historical_worker_receipt(conn, feature_id, milestone_id, lease_id, cached, "checkpointed")
                    conn.execute("COMMIT")
                    return cached
                f_row = self._require_feature_row(conn, feature_id)
                self._require_revision(f_row, expected_revision)
                l_row = self._require_active_lease(conn, feature_id, milestone_id, lease_id)
                new_rev = int(f_row["revision"]) + 1
                self._stop_supervised_writers_for_release(conn, lease_id)
                conn.execute(
                    "UPDATE leases SET status = 'RELEASED', fenced_reason = 'checkpointed' WHERE lease_id = ?",
                    (lease_id,),
                )
                conn.execute(
                    """
                    UPDATE milestones
                       SET state = 'CHECKPOINTED',
                           active_lease_id = NULL,
                           checkpoint_json = ?
                     WHERE feature_id = ? AND milestone_id = ?
                    """,
                    (json.dumps(ckpt, sort_keys=True), feature_id, milestone_id),
                )
                conn.execute(
                    """
                    UPDATE features
                       SET head_sha = ?,
                           runtime_continuations = runtime_continuations + 1,
                           revision = ?,
                           updated_at = ?
                     WHERE feature_id = ?
                    """,
                    (head_sha, new_rev, _now_iso(), feature_id),
                )
                _invalidate_stale_milestones(conn, feature_id, head_sha, f_row["contract_sha256"])
                state = self._serialize_feature(conn, feature_id)
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=milestone_id,
                    event_type="MILESTONE_CHECKPOINTED",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                    actor_role=actor_role,
                    run_id=l_row["run_id"],
                    lease_id=lease_id,
                    expected_revision=expected_revision,
                    new_revision=new_rev,
                    source_head_sha=head_sha,
                    contract_hash=f_row["contract_sha256"],
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details=ckpt,
                    result_snapshot=state,
                )
                conn.execute("COMMIT")
                return state
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def register_owned_resource(
        self,
        feature_id: str,
        milestone_id: str,
        *,
        lease_id: str,
        resource_type: str,
        resource_id: str,
        metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if resource_type not in {"process", "container", "database_namespace"}:
            raise ControllerError("invalid_resource_type", "$.resource_type", "process|container|database_namespace", resource_type)
        if resource_type == "database_namespace":
            validate_safe_db_target(resource_id)
        if isinstance(metadata, dict) and ({"supervised", "supervisor_instance", "termination"} & set(metadata)):
            raise ControllerError("supervised_metadata_reserved", "$.metadata",
                                  "caller metadata without supervised, supervisor_instance or termination keys",
                                  metadata, retryable=False,
                                  required_action="launch the process with spawn_supervised_process instead")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_active_lease(conn, feature_id, milestone_id, lease_id)
                r_key = f"{lease_id}:{resource_type}:{resource_id}"
                existing = conn.execute("SELECT metadata_json FROM owned_resources WHERE resource_key = ?",
                                        (r_key,)).fetchone()
                if existing is not None and _is_supervised_metadata(existing["metadata_json"]):
                    raise ControllerError("supervised_resource_conflict", "$.resource_id",
                                          "identifier not already recorded by the process supervisor", resource_id,
                                          retryable=False)
                now = time.time()
                conn.execute(
                    """
                    INSERT OR REPLACE INTO owned_resources (
                        resource_key, lease_id, feature_id, milestone_id,
                        resource_type, resource_id, metadata_json, status, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?)
                    """,
                    (
                        r_key,
                        lease_id,
                        feature_id,
                        milestone_id,
                        resource_type,
                        str(resource_id),
                        json.dumps(metadata or {}, sort_keys=True),
                        now,
                    ),
                )
                conn.execute("COMMIT")
                return {
                    "resource_key": r_key,
                    "lease_id": lease_id,
                    "resource_type": resource_type,
                    "resource_id": str(resource_id),
                    "status": "ACTIVE",
                }
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def spawn_supervised_process(
        self,
        feature_id: str,
        milestone_id: str,
        *,
        lease_id: str,
        argv: list[str],
        cwd: str | Path | None = None,
        env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """Launch a worker process through the trusted supervisor and record it for the active lease."""
        sup = self.process_supervisor
        if sup is None or not sup.available:
            caps = sup.capabilities() if sup is not None else {"available": False, "reason": "no process supervisor"}
            raise ControllerError("process_supervision_unavailable", "$.process_supervisor",
                                  "available trusted process supervisor (Linux child subreaper)", caps.get("reason"),
                                  category="INFRA_WAIT", retryable=False,
                                  required_action="run the controller on Linux with a ProcessSupervisor; "
                                                  "caller-registered PIDs are never trusted")
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_active_lease(conn, feature_id, milestone_id, lease_id)
                f_row = self._require_feature_row(conn, feature_id)
                proc = sup.spawn(lease_id, list(argv), cwd=str(cwd or f_row["canonical_worktree"]), env=env)
                metadata = proc.metadata()
                r_key = f"{lease_id}:process:{proc.handle_id}"
                try:
                    conn.execute(
                        """
                        INSERT INTO owned_resources (
                            resource_key, lease_id, feature_id, milestone_id,
                            resource_type, resource_id, metadata_json, status, created_at
                        ) VALUES (?, ?, ?, ?, 'process', ?, ?, 'ACTIVE', ?)
                        """,
                        (r_key, lease_id, feature_id, milestone_id, proc.handle_id,
                         json.dumps(metadata, sort_keys=True), time.time()),
                    )
                    conn.execute("COMMIT")
                except BaseException:
                    # Never leave an unrecorded supervised writer running.
                    sup.discard(proc)
                    raise
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
        return {"resource_key": r_key, "lease_id": lease_id, "resource_type": "process",
                "resource_id": proc.handle_id, "status": "ACTIVE", "metadata": metadata}

    def _supervised_row_owned(self, row: sqlite3.Row) -> bool:
        sup = self.process_supervisor
        if sup is None or row["resource_type"] != "process" or not _is_supervised_metadata(row["metadata_json"]):
            return False
        meta = json.loads(row["metadata_json"])
        return meta.get("supervisor_instance") == sup.instance_id and sup.owns(row["lease_id"], row["resource_id"])

    def _resolve_resources_for_lease(self, conn: sqlite3.Connection, lease_id: str) -> dict[str, Any]:
        """Classify every recorded resource from the supervisor's stored termination outcomes.

        No signal is sent here: termination runs before the write transaction opens
        (``_terminate_supervised_before_txn``). A supervised root without a stored outcome, for
        example one spawned after that step, is unverified, so the caller fails closed.
        Only processes this controller's supervisor instance spawned can be cleaned. Caller-registered
        identifiers, containers, database namespaces and records from another supervisor instance stay
        unresolved; they are never signalled or deleted.
        """
        rows = conn.execute("SELECT * FROM owned_resources WHERE lease_id = ? ORDER BY created_at, resource_key",
                            (lease_id,)).fetchall()
        sup = self.process_supervisor
        supervised_keys = {r["resource_key"] for r in rows
                           if r["resource_type"] == "process" and _is_supervised_metadata(r["metadata_json"])}
        owned_keys = {r["resource_key"] for r in rows if r["resource_key"] in supervised_keys and self._supervised_row_owned(r)}
        outcomes: dict[str, dict[str, Any]] = {}
        if owned_keys and sup is not None:
            outcomes = {o["handle_id"]: o for o in sup.outcomes(lease_id)}
        cleaned: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        now = time.time()
        for row in rows:
            base = {"resource_type": row["resource_type"], "resource_id": row["resource_id"],
                    "recorded_status": row["status"]}
            if row["resource_key"] in owned_keys and row["resource_id"] in outcomes:
                termination = outcomes[row["resource_id"]]
                entry = {**base, "supervised": True,
                         "termination_requested": termination.get("termination_requested") is True,
                         "outcome": termination["outcome"], "termination": termination}
                if termination["outcome"] == "terminated_verified":
                    meta = json.loads(row["metadata_json"])
                    meta["termination"] = termination
                    conn.execute("UPDATE owned_resources SET status = 'CLEANED', cleaned_at = ?, metadata_json = ? "
                                 "WHERE resource_key = ?",
                                 (now if row["cleaned_at"] is None else row["cleaned_at"],
                                  json.dumps(meta, sort_keys=True), row["resource_key"]))
                    cleaned.append(entry)
                else:
                    unresolved.append(entry)
            elif row["resource_key"] in supervised_keys:
                unresolved.append({**base, "supervised": True, "termination_requested": False,
                                   "outcome": "unverified_foreign_supervisor_instance"})
            else:
                # A worker-supplied identifier does not prove ownership of an OS resource.
                unresolved.append({**base, "outcome": "unverified_no_supervisor"})
        verified = (bool(supervised_keys) and owned_keys == supervised_keys and sup is not None
                    and sup.attests_writers_terminated(lease_id) is True)
        requested = any(o.get("termination_requested") is True for o in outcomes.values())
        return {"cleaned": cleaned, "unresolved": unresolved, "termination_requested": requested,
                "worker_termination_verified": verified}

    def _terminate_supervised_before_txn(
        self,
        feature_id: str,
        milestone_id: str,
        lease_id: str,
        *,
        idempotency_key: str | None,
        expected_revision: int | None,
        recovery: bool = False,
    ) -> None:
        """Terminate this supervisor's processes for a lease before any write lock is taken.

        The checks mirror the transaction that follows, so a duplicate, stale or fenced request
        signals nothing. The transaction re-checks everything and classifies only stored outcomes.
        If state changed in between, it fails closed; at worst a worker has already been stopped
        while its lease stays held.
        """
        sup = self.process_supervisor
        if sup is None:
            return
        with self._connect() as conn:
            if idempotency_key is not None and conn.execute(
                    "SELECT 1 FROM journal_events WHERE idempotency_key = ?", (idempotency_key,)).fetchone():
                return
            f_row = conn.execute("SELECT revision FROM features WHERE feature_id = ?", (feature_id,)).fetchone()
            if f_row is None or (expected_revision is not None and f_row["revision"] != expected_revision):
                return
            l_row = conn.execute("SELECT * FROM leases WHERE lease_id = ?", (lease_id,)).fetchone()
            if l_row is None or l_row["feature_id"] != feature_id or l_row["milestone_id"] != milestone_id:
                return
            if recovery:
                if l_row["status"] not in {"ACTIVE", "EXPIRED"} or self._has_newer_worktree_lease(conn, l_row):
                    return
            elif l_row["status"] != "ACTIVE":
                return
            rows = conn.execute("SELECT * FROM owned_resources WHERE lease_id = ? AND resource_type = 'process' "
                                "AND status = 'ACTIVE'", (lease_id,)).fetchall()
            owned = [r for r in rows if self._supervised_row_owned(r)]
        if owned:
            sup.terminate_lease(lease_id)

    def _stop_supervised_writers_for_release(self, conn: sqlite3.Connection, lease_id: str) -> None:
        """Before any ownership release, stop and verify supervised writers, or refuse (#168).

        Leases without supervised processes keep their previous behaviour. A lease with a supervised
        process that this controller cannot terminate and verify is not released.
        """
        active = [r for r in conn.execute(
            "SELECT * FROM owned_resources WHERE lease_id = ? AND resource_type = 'process' AND status = 'ACTIVE'",
            (lease_id,)) if _is_supervised_metadata(r["metadata_json"])]
        if not active:
            return
        result = self._resolve_resources_for_lease(conn, lease_id)
        if not result["worker_termination_verified"]:
            raise ControllerError(
                "worker_termination_unverified",
                "$.lease_id",
                "supervised worker process tree verified terminated before ownership release",
                lease_id,
                category="INFRA_WAIT",
                retryable=False,
                required_action="recover the lease with recover_interrupted_worker; the worktree stays held",
            )

    def _cleaned_receipt_matches(self, conn: sqlite3.Connection, lease_id: str, cached: dict[str, Any]) -> bool:
        """A cached recovery receipt may claim cleanup only for supervisor-verified rows recorded in the database."""
        cleaned = cached.get("cleaned_resources")
        verified = cached.get("worker_termination_verified")
        if not isinstance(cleaned, list) or verified not in (True, False):
            return False
        recorded = set()
        for row in conn.execute("SELECT * FROM owned_resources WHERE lease_id = ? AND status = 'CLEANED'", (lease_id,)):
            meta = json.loads(row["metadata_json"] or "{}")
            if (row["resource_type"] == "process" and meta.get("supervised") is True
                    and (meta.get("termination") or {}).get("outcome") == "terminated_verified"):
                recorded.add(row["resource_id"])
        claimed = set()
        for entry in cleaned:
            if (not isinstance(entry, dict) or entry.get("outcome") != "terminated_verified"
                    or entry.get("supervised") is not True or entry.get("resource_id") not in recorded):
                return False
            claimed.add(entry["resource_id"])
        if cleaned and claimed != recorded:
            return False
        return not verified or bool(cleaned)

    def _has_newer_worktree_lease(self, conn: sqlite3.Connection, lease: sqlite3.Row) -> bool:
        return any(_worktree_paths_overlap(lease["canonical_worktree"], later["canonical_worktree"])
                   for later in conn.execute(
                       "SELECT canonical_worktree FROM leases WHERE lease_seq > (SELECT lease_seq FROM leases WHERE lease_id = ?)",
                       (lease["lease_id"],)))

    def recover_interrupted_worker(
        self,
        feature_id: str,
        milestone_id: str,
        *,
        lease_id: str,
        outcome: str,
        expected_revision: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        normalized = outcome.strip().lower().replace(" ", "_")
        if normalized not in {
            "zero_exit_without_protocol",
            "crash_after_commit",
            "runtime_deadline",
            "no_receipt",
        }:
            raise ControllerError(
                "invalid_recovery_outcome",
                "$.outcome",
                "zero_exit_without_protocol | crash_after_commit | runtime_deadline | no_receipt",
                outcome,
            )
        idem_payload = {
            "op": "recover_interrupted_worker",
            "feature_id": feature_id,
            "milestone_id": milestone_id,
            "lease_id": lease_id,
            "outcome": normalized,
        }
        self._terminate_supervised_before_txn(feature_id, milestone_id, lease_id, idempotency_key=idempotency_key,
                                              expected_revision=expected_revision, recovery=True)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    current = self._require_feature_row(conn, feature_id)
                    cached_lease = conn.execute("SELECT * FROM leases WHERE lease_id = ?", (lease_id,)).fetchone()
                    if (current["revision"] != (cached.get("state") or {}).get("revision") or cached_lease is None
                            or cached_lease["status"] != "FENCED" or self._has_newer_worktree_lease(conn, cached_lease)
                            or not self._cleaned_receipt_matches(conn, lease_id, cached)
                            or cached.get("candidate_quiescence_verified") is not False
                            or not isinstance(cached.get("unresolved_resources"), list)):
                        raise ControllerError("stale_recovery_receipt", "$.idempotency_key", "current recovery receipt",
                                              idempotency_key, category="RUN_PROTOCOL_ERROR", retryable=False)
                    conn.execute("COMMIT")
                    return cached
                f_row = self._require_feature_row(conn, feature_id)
                self._require_revision(f_row, expected_revision)
                l_row = conn.execute("SELECT * FROM leases WHERE lease_id = ?", (lease_id,)).fetchone()
                if l_row is None or l_row["feature_id"] != feature_id or l_row["milestone_id"] != milestone_id:
                    raise ControllerError("lease_not_found", "$.lease_id", "known lease_id", lease_id)
                m_row = conn.execute("SELECT state, active_lease_id FROM milestones WHERE feature_id = ? AND milestone_id = ?",
                                     (feature_id, milestone_id)).fetchone()
                later_lease = self._has_newer_worktree_lease(conn, l_row)
                recoverable = m_row is not None and not later_lease and (
                    (l_row["status"] == "ACTIVE" and m_row["active_lease_id"] == lease_id and m_row["state"] in {"LEASED", "RUNNING"})
                    or (l_row["status"] == "EXPIRED" and m_row["active_lease_id"] is None and m_row["state"] == "CHECKPOINTED")
                )
                if not recoverable:
                    raise ControllerError("stale_or_fenced_lease", "$.lease_id", "latest recoverable worker lease", lease_id,
                                          category="RUN_PROTOCOL_ERROR", retryable=False)

                worktree = Path(f_row["canonical_worktree"])
                head_sha = f_row["head_sha"]
                dirty_paths: list[str] | None = None
                if (worktree / ".git").exists():
                    try:
                        head_sha = subprocess.check_output(
                            ["git", "rev-parse", "HEAD"], cwd=worktree, text=True
                        ).strip()
                        porcelain = subprocess.check_output(
                            ["git", "status", "--porcelain"], cwd=worktree, text=True
                        ).splitlines()
                        dirty_paths = [line[3:].strip() for line in porcelain if len(line) > 3]
                    except Exception:
                        dirty_paths = None

                resolution = self._resolve_resources_for_lease(conn, lease_id)
                cleaned_resources = resolution["cleaned"]
                unresolved_resources = resolution["unresolved"]
                termination_verified = resolution["worker_termination_verified"]
                conn.execute(
                    "UPDATE leases SET status = 'FENCED', fenced_reason = ? WHERE lease_id = ?",
                    (normalized, lease_id),
                )
                ckpt = {
                    "head_sha": head_sha,
                    "dirty_preserved": None,
                    "dirty_paths": dirty_paths,
                    "interruption_outcome": normalized,
                    "cleaned_resources": cleaned_resources,
                    "unresolved_resources": unresolved_resources,
                    "termination_requested": resolution["termination_requested"],
                    "worker_termination_verified": termination_verified,
                    "candidate_quiescence_verified": False,
                    "recovered_at": _now_iso(),
                }
                conn.execute(
                    """
                    UPDATE milestones
                       SET state = 'CHECKPOINTED',
                           active_lease_id = NULL,
                           checkpoint_json = ?
                     WHERE feature_id = ? AND milestone_id = ?
                    """,
                    (json.dumps(ckpt, sort_keys=True), feature_id, milestone_id),
                )
                new_rev = int(f_row["revision"]) + 1
                conn.execute(
                    """
                    UPDATE features
                       SET head_sha = ?,
                           runtime_continuations = runtime_continuations + 1,
                           revision = ?,
                           updated_at = ?
                     WHERE feature_id = ?
                    """,
                    (head_sha, new_rev, _now_iso(), feature_id),
                )
                _invalidate_stale_milestones(conn, feature_id, head_sha, f_row["contract_sha256"])
                state = self._serialize_feature(conn, feature_id)
                resumed_pkg = self._build_session_package(conn, feature_id, milestone_id)
                resumed_pkg["observation"] = "historical_unverified"
                result = {
                    "fenced_lease_id": lease_id,
                    "outcome": normalized,
                    "category": "RUN_PROTOCOL_ERROR" if normalized == "zero_exit_without_protocol" else "INFRA_WAIT",
                    "candidate_preserved": None,
                    "dirty_paths": dirty_paths,
                    "cleaned_resources": cleaned_resources,
                    "unresolved_resources": unresolved_resources,
                    "termination_requested": resolution["termination_requested"],
                    "worker_termination_verified": termination_verified,
                    "candidate_quiescence_verified": False,
                    "resumed_session_package": resumed_pkg,
                    "state": state,
                }
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=milestone_id,
                    event_type="RUN_EXITED_WITHOUT_TERMINAL",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                    actor_role="controller",
                    run_id=l_row["run_id"],
                    lease_id=lease_id,
                    expected_revision=expected_revision,
                    new_revision=new_rev,
                    source_head_sha=head_sha,
                    contract_hash=f_row["contract_sha256"],
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details={
                        "outcome": normalized,
                        "dirty_paths": dirty_paths,
                        "cleaned_resources": cleaned_resources,
                        "unresolved_resources": unresolved_resources,
                        "termination_requested": resolution["termination_requested"],
                    },
                    result_snapshot=result,
                )
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        return result

    def request_milestone_verification(
        self,
        feature_id: str,
        milestone_id: str,
        *,
        lease_id: str,
        head_sha: str,
        summary: str,
        worker_claim: dict[str, Any] | None = None,
        expected_revision: int,
        idempotency_key: str,
        actor_role: str = "worker",
    ) -> dict[str, Any]:
        """Translate worker completion (e.g. kanban_complete) to REQUEST_MILESTONE_VERIFICATION."""
        _require_request_actor(actor_role)
        if not isinstance(head_sha, str) or not re.fullmatch(SHA, head_sha):
            raise ControllerError("invalid_head_sha", "$.head_sha", SHA, head_sha)
        if not isinstance(summary, str) or not summary.strip():
            raise ControllerError("empty_completion_summary", "$.summary", "nonblank summary", summary)
        idem_payload = {
            "op": "request_milestone_verification",
            "feature_id": feature_id,
            "milestone_id": milestone_id,
            "lease_id": lease_id,
            "head_sha": head_sha,
            "summary": summary.strip(),
        }
        if actor_role != "worker":
            idem_payload["actor_role"] = actor_role
        self._terminate_supervised_before_txn(feature_id, milestone_id, lease_id, idempotency_key=idempotency_key,
                                              expected_revision=expected_revision)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    cached = self._historical_worker_receipt(conn, feature_id, milestone_id, lease_id, cached, "verification_requested")
                    conn.execute("COMMIT")
                    return cached
                f_row = self._require_feature_row(conn, feature_id)
                self._require_revision(f_row, expected_revision)
                l_row = self._require_active_lease(conn, feature_id, milestone_id, lease_id)
                self._stop_supervised_writers_for_release(conn, lease_id)
                conn.execute(
                    "UPDATE leases SET status = 'RELEASED', fenced_reason = 'verification_requested' WHERE lease_id = ?",
                    (lease_id,),
                )
                conn.execute(
                    "UPDATE milestones SET state = 'VERIFYING', active_lease_id = NULL WHERE feature_id = ? AND milestone_id = ?",
                    (feature_id, milestone_id),
                )
                new_rev = int(f_row["revision"]) + 1
                conn.execute(
                    "UPDATE features SET head_sha = ?, revision = ?, updated_at = ? WHERE feature_id = ?",
                    (head_sha, new_rev, _now_iso(), feature_id),
                )
                _invalidate_stale_milestones(conn, feature_id, head_sha, f_row["contract_sha256"])
                state = self._serialize_feature(conn, feature_id)
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=milestone_id,
                    event_type="REQUEST_MILESTONE_VERIFICATION",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                    actor_role=actor_role,
                    run_id=l_row["run_id"],
                    lease_id=lease_id,
                    expected_revision=expected_revision,
                    new_revision=new_rev,
                    source_head_sha=head_sha,
                    contract_hash=f_row["contract_sha256"],
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details={
                        "summary": summary.strip(),
                        "worker_claim_trusted": False,
                        "worker_claim_ignored": bool(worker_claim),
                    },
                    result_snapshot=state,
                )
                conn.execute("COMMIT")
                return state
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def verify_milestone_from_worker_claim(
        self, feature_id: str, milestone_id: str, *, worker_evidence: dict[str, Any]
    ) -> None:
        """Hard guard: worker-supplied verified flags or evidence payloads never certify a milestone."""
        raise ControllerError(
            "untrusted_worker_evidence",
            "$.worker_evidence",
            "independently reproduced executor receipt",
            worker_evidence,
            category="SECURITY_INCIDENT",
            retryable=False,
            required_action="run run_independent_milestone_verification via the deterministic executor",
        )

    def run_independent_milestone_verification(
        self,
        feature_id: str,
        milestone_id: str,
        *,
        command_argv: list[str],
        case_ids: list[str],
        layer: str,
        environment: str,
        artifacts: list[dict[str, str]] | None = None,
        expected_revision: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Execute verification only after trusted supervision and worktree reservation are available.

        The worktree is reserved (#168) from the checks to the evidence commit and released on
        success, failure or exception; a crash leaves it to expire after VERIFICATION_RESERVATION_TTL.
        """
        held: list[str] = []
        try:
            return self._run_reserved_verification(
                feature_id, milestone_id, held, command_argv=command_argv, case_ids=case_ids, layer=layer,
                environment=environment, artifacts=artifacts, expected_revision=expected_revision,
                idempotency_key=idempotency_key)
        finally:
            for reservation_id in held:
                self._release_verification(reservation_id)

    def _run_reserved_verification(
        self,
        feature_id: str,
        milestone_id: str,
        held: list[str],
        *,
        command_argv: list[str],
        case_ids: list[str],
        layer: str,
        environment: str,
        artifacts: list[dict[str, str]] | None,
        expected_revision: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        if layer not in LAYERS:
            raise ControllerError("invalid_layer", "$.layer", repr(LAYERS), layer)
        if environment in {"frontend-preview", "frontend preview", "mock-db", "mocked database"}:
            raise ControllerError(
                "environment_mismatch",
                "$.environment",
                "real-served-browser or isolated database environment",
                environment,
                category="ACCEPTANCE_GAP",
                retryable=False,
                required_action="supply evidence from the required real served or database testing boundary",
            )
        if not isinstance(command_argv, list) or not command_argv or any(type(x) is not str or not x for x in command_argv):
            raise ControllerError("invalid_command_argv", "$.command_argv", "nonempty argv list", command_argv)
        idem_payload = {
            "op": "run_independent_milestone_verification",
            "feature_id": feature_id,
            "milestone_id": milestone_id,
            "command_argv": command_argv,
            "case_ids": case_ids,
            "layer": layer,
            "environment": environment,
            "artifacts": artifacts,
        }
        with self._connect() as conn:
            self._require_feature_dependencies(conn, feature_id)
            self._require_verifier_supervision(feature_id, milestone_id)
            cached = self._check_idempotency(conn, idempotency_key, idem_payload)
            if cached is not None:
                current = self._require_feature_row(conn, feature_id)
                worktree = Path(current["canonical_worktree"])
                if (current["revision"] != cached.get("revision")
                        or not _milestone_evidence_current(conn, current, current["head_sha"], milestone_id)):
                    raise ControllerError("stale_verification_receipt", "$.idempotency_key", "current verification receipt",
                                          idempotency_key, category="ACCEPTANCE_GAP", retryable=False)
                evidence = conn.execute(
                    "SELECT e.artifacts_json FROM milestones m JOIN evidence_records e "
                    "ON e.evidence_id = m.verified_evidence_id AND e.feature_id = m.feature_id "
                    "AND e.milestone_id = m.milestone_id WHERE m.feature_id = ? AND m.milestone_id = ?",
                    (feature_id, milestone_id),
                ).fetchone()
                try:
                    artifact_rows = json.loads(evidence["artifacts_json"]) if evidence is not None else None
                    if not isinstance(artifact_rows, list) or not artifact_rows:
                        raise ValueError("missing verification artifacts")
                    verify_artifacts(worktree, artifact_rows)
                    allowed_untracked = (_generated_receipt_paths(milestone_id, artifact_rows, artifacts)
                                         | self._owned_receipt_paths(conn, current))
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    raise ControllerError("stale_verification_receipt", "$.artifacts", "current verification artifacts",
                                          None, category="ACCEPTANCE_GAP", retryable=False) from exc
                if not _git_source_is_current(worktree, current["head_sha"], allowed_untracked):
                    raise ControllerError("stale_verification_receipt", "$.idempotency_key", "current verification source",
                                          idempotency_key, category="ACCEPTANCE_GAP", retryable=False)
                return cached
            f_row = self._require_feature_row(conn, feature_id)
            self._require_revision(f_row, expected_revision)
            m_row = conn.execute(
                "SELECT * FROM milestones WHERE feature_id = ? AND milestone_id = ?",
                (feature_id, milestone_id),
            ).fetchone()
            if m_row is None:
                raise ControllerError("milestone_not_found", "$.milestone_id", "existing milestone", milestone_id)
            if m_row["state"] not in {"VERIFYING", "RUNNING", "QUEUED"}:
                raise ControllerError(
                    "illegal_milestone_transition",
                    "$.milestone.state",
                    "VERIFYING",
                    m_row["state"],
                )
            if m_row["active_lease_id"] is not None:
                raise ControllerError("verification_lease_active", "$.milestone.active_lease_id", "released worker lease",
                                      m_row["active_lease_id"], category="ACCEPTANCE_GAP", retryable=True)
            self._require_verified_dependencies(conn, feature_id, m_row)

            worktree = Path(f_row["canonical_worktree"])
            held.append(self._reserve_verification(feature_id, milestone_id, str(worktree)))
            baseline =json.loads(f_row["harness_baseline_json"]) if f_row["harness_baseline_json"] else {}
            if baseline and f_row["harness_sha256"]:
                try:
                    verify_frozen(worktree, baseline, f_row["harness_sha256"])
                except ValueError as exc:
                    raise ControllerError(
                        "frozen_oracle_modified",
                        "$.harness",
                        f"unchanged frozen harness {f_row['harness_sha256']}",
                        str(exc),
                        category="SECURITY_INCIDENT",
                        retryable=False,
                        required_action="revert unauthorized test/contract changes or record an approved contract change",
                    ) from exc

            head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=worktree, text=True).strip()
            if head_sha != f_row["head_sha"]:
                raise ControllerError("stale_verification_head", "$.head_sha", "current recorded head", head_sha,
                                      category="ACCEPTANCE_GAP", retryable=False)
            weakened = test_correction.uncovered(
                diff_findings(worktree, f_row["base_sha"], baseline),
                self._valid_corrections(conn, f_row, worktree))
            if weakened:
                raise ControllerError(
                    "protected_set_weakened",
                    "$.protected_set",
                    "no skipped, deleted or loosened protected checks",
                    [f"{w.mode}:{w.path}:{w.detail}" for w in weakened[:20]],
                    category="SECURITY_INCIDENT",
                    retryable=False,
                    required_action="restore the weakened tests; a test correction needs independent approval",
                )

            prior_receipts = self._owned_receipt_paths(conn, f_row)
            if not _git_source_is_current(worktree, head_sha, prior_receipts):
                raise ControllerError(
                    "dirty_worktree_cannot_verify",
                    "$.dirty",
                    "clean git worktree (dirty=False)",
                    True,
                    category="ACCEPTANCE_GAP",
                    retryable=True,
                    required_action="commit or clean untracked/modified files before independent verification",
                )

            required_cases = set(json.loads(m_row["case_ids_json"]))
            if not required_cases.issubset(set(case_ids)):
                raise ControllerError(
                    "missing_required_cases",
                    "$.case_ids",
                    repr(sorted(required_cases)),
                    case_ids,
                    category="ACCEPTANCE_GAP",
                )

            # Verify artifacts if provided
            artifact_rows = list(artifacts or [])
            if artifact_rows:
                try:
                    verify_artifacts(worktree, artifact_rows)
                except ValueError as exc:
                    raise ControllerError(
                        "artifact_verification_failed",
                        "$.artifacts",
                        "valid content-addressed artifacts inside worktree",
                        str(exc),
                        category="ACCEPTANCE_GAP",
                    ) from exc

            # Execute actual verification command in worktree
            proc = subprocess.run(
                command_argv,
                cwd=worktree,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                timeout=300,
            )
            if proc.returncode != 0:
                raise ControllerError(
                    "verification_command_failed",
                    "$.exit_code",
                    "exit_code == 0",
                    proc.returncode,
                    category="ACCEPTANCE_GAP",
                )

            if not _git_source_is_current(worktree, head_sha, prior_receipts):
                raise ControllerError("verification_source_changed", "$.head_sha", "unchanged verified source",
                                      None, category="ACCEPTANCE_GAP", retryable=False)
            if not artifact_rows:
                art_dir = worktree / ".hermes" / "artifacts" / "controller"
                rec_path = art_dir / f"{milestone_id}-{uuid.uuid4()}.json"
                _require_safe_receipt_path(worktree, rec_path)
                art_dir.mkdir(parents=True, exist_ok=True)
                _require_safe_receipt_path(worktree, rec_path)
                rec_bytes = json.dumps({"milestone_id": milestone_id, "head_sha": head_sha}, sort_keys=True).encode()
                with rec_path.open("xb") as receipt:
                    receipt.write(rec_bytes)
                artifact_rows = [{"path": str(rec_path.relative_to(worktree)), "sha256": digest(rec_bytes)}]
            allowed_untracked = prior_receipts | _generated_receipt_paths(milestone_id, artifact_rows, artifacts)
            if not _git_source_is_current(worktree, head_sha, allowed_untracked):
                raise ControllerError("verification_source_changed", "$.head_sha", "unchanged verified source",
                                      None, category="ACCEPTANCE_GAP", retryable=False)
            try:
                verify_artifacts(worktree, artifact_rows)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                raise ControllerError("artifact_verification_failed", "$.artifacts", "unchanged verification artifacts",
                                      None, category="ACCEPTANCE_GAP", retryable=False) from exc

            skill_path = self.root / "skills" / f"testing-{layer}" / "SKILL.md"
            skill_sha = digest(skill_path.read_bytes())
            fixture_path = self.root / "features" / "support" / "fixture.ts"
            fixture_sha = digest(fixture_path.read_bytes()) if fixture_path.is_file() else ("0" * 64)
            runner_sha = digest(
                {p: digest((self.root / p).read_bytes()) for p in ("cucumber.mjs", "pnpm-lock.yaml") if (self.root / p).is_file()}
            )
            run_id = "exec-" + str(uuid.uuid4())
            evidence_doc = validate_contract(
                "evidence",
                {
                    "feature_id": feature_id,
                    "milestone_id": milestone_id,
                    "repository": f_row["repository"],
                    "head_sha": head_sha,
                    "dirty": False,
                    "contract_sha256": f_row["contract_sha256"],
                    "harness_sha256": f_row["harness_sha256"] or ("0" * 64),
                    "fixture_sha256": fixture_sha,
                    "runner_sha256": runner_sha,
                    "run_id": run_id,
                    "layer": layer,
                    "environment": environment,
                    "command_argv": command_argv,
                    "case_ids": list(case_ids),
                    "exit_code": 0,
                    "artifacts": artifact_rows,
                    "skill_sha256": skill_sha,
                },
            )

        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                f_row = self._require_feature_row(conn, feature_id)
                self._require_revision(f_row, expected_revision)
                current_milestone = conn.execute(
                    "SELECT * FROM milestones WHERE feature_id = ? AND milestone_id = ?", (feature_id, milestone_id)
                ).fetchone()
                if current_milestone is None or current_milestone["state"] not in {"VERIFYING", "RUNNING", "QUEUED"}:
                    raise ControllerError("illegal_milestone_transition", "$.milestone.state", "verifiable milestone",
                                          current_milestone["state"] if current_milestone else None)
                if current_milestone["active_lease_id"] is not None:
                    raise ControllerError("verification_lease_active", "$.milestone.active_lease_id", "released worker lease",
                                          current_milestone["active_lease_id"], category="ACCEPTANCE_GAP", retryable=True)
                self._require_verified_dependencies(conn, feature_id, current_milestone)
                try:
                    verify_artifacts(worktree, artifact_rows)
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    raise ControllerError("artifact_verification_failed", "$.artifacts", "unchanged verification artifacts",
                                          None, category="ACCEPTANCE_GAP", retryable=False) from exc
                if not _git_source_is_current(worktree, head_sha, allowed_untracked):
                    raise ControllerError("verification_source_changed", "$.head_sha", "unchanged verified source",
                                          None, category="ACCEPTANCE_GAP", retryable=False)
                evidence_id = "ev-" + str(uuid.uuid4())
                conn.execute(
                    """
                    INSERT INTO evidence_records (
                        evidence_id, feature_id, milestone_id, repository, head_sha,
                        dirty, contract_sha256, harness_sha256, fixture_sha256,
                        runner_sha256, skill_sha256, run_id, layer, environment,
                        command_argv_json, case_ids_json, exit_code, artifacts_json,
                        valid, created_at
                    ) VALUES (?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 1, ?)
                    """,
                    (
                        evidence_id,
                        feature_id,
                        milestone_id,
                        f_row["repository"],
                        head_sha,
                        f_row["contract_sha256"],
                        evidence_doc["harness_sha256"],
                        fixture_sha,
                        runner_sha,
                        skill_sha,
                        run_id,
                        layer,
                        environment,
                        json.dumps(command_argv),
                        json.dumps(list(case_ids)),
                        json.dumps(artifact_rows),
                        _now_iso(),
                    ),
                )
                conn.execute(
                    """
                    UPDATE milestones
                       SET state = 'VERIFIED',
                           active_lease_id = NULL,
                           verified_head_sha = ?,
                           verified_contract_sha256 = ?,
                           verified_evidence_id = ?
                     WHERE feature_id = ? AND milestone_id = ?
                    """,
                    (head_sha, f_row["contract_sha256"], evidence_id, feature_id, milestone_id),
                )
                all_verified = _milestone_evidence_current(conn, f_row, head_sha)
                new_f_state = "INTEGRATION_READY" if all_verified else "ACTIVE"
                new_rev = int(f_row["revision"]) + 1
                conn.execute(
                    "UPDATE features SET feature_state = ?, head_sha = ?, revision = ?, updated_at = ? WHERE feature_id = ?",
                    (new_f_state, head_sha, new_rev, _now_iso(), feature_id),
                )
                state = self._serialize_feature(conn, feature_id)
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=milestone_id,
                    event_type="MILESTONE_VERIFIED",
                    actor_role="deterministic-executor",
                    run_id=run_id,
                    lease_id=None,
                    expected_revision=expected_revision,
                    new_revision=new_rev,
                    source_head_sha=head_sha,
                    contract_hash=f_row["contract_sha256"],
                    evidence_ids=[evidence_id],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details={"evidence_id": evidence_id, "evidence": evidence_doc,
                             "controller_generated_artifacts": artifact_rows if not artifacts else []},
                    result_snapshot=state,
                )
                conn.execute("COMMIT")
                return state
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def detect_source_or_contract_mutation(
        self,
        feature_id: str,
        *,
        current_head_sha: str,
        current_contract_sha256: str | None = None,
        expected_revision: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Invalidate verified milestones/QA when source HEAD or contract hash mutates."""
        if not isinstance(current_head_sha, str) or not re.fullmatch(SHA, current_head_sha):
            raise ControllerError("invalid_head_sha", "$.current_head_sha", SHA, current_head_sha)
        idem_payload = {
            "op": "detect_source_or_contract_mutation",
            "feature_id": feature_id,
            "current_head_sha": current_head_sha,
            "current_contract_sha256": current_contract_sha256,
        }
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    conn.execute("COMMIT")
                    return cached
                f_row = self._require_feature_row(conn, feature_id)
                self._require_revision(f_row, expected_revision)
                target_contract = current_contract_sha256 or f_row["contract_sha256"]
                _invalidate_stale_milestones(conn, feature_id, current_head_sha, target_contract)
                new_rev = int(f_row["revision"]) + 1
                conn.execute(
                    """
                    UPDATE features
                       SET head_sha = ?,
                           contract_sha256 = ?,
                           feature_state = CASE WHEN feature_state = 'DRAFT' THEN 'DRAFT' ELSE 'ACTIVE' END,
                           qa_state = 'NOT_REQUESTED',
                           ci_state = CASE WHEN ci_state = 'SUCCESS' THEN 'STALE' ELSE ci_state END,
                           revision = ?,
                           updated_at = ?
                     WHERE feature_id = ?
                    """,
                    (current_head_sha, target_contract, new_rev, _now_iso(), feature_id),
                )
                state = self._serialize_feature(conn, feature_id)
                state["evidence_invalidated"] = True
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=None,
                    event_type="EVIDENCE_INVALIDATED_BY_MUTATION",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                    actor_role="controller",
                    run_id=None,
                    lease_id=None,
                    expected_revision=expected_revision,
                    new_revision=new_rev,
                    source_head_sha=current_head_sha,
                    contract_hash=target_contract,
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details={"current_head_sha": current_head_sha, "contract_sha256": target_contract},
                    result_snapshot=state,
                )
                conn.execute("COMMIT")
                return state
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def request_final_qa(
        self,
        feature_id: str,
        *,
        head_sha: str,
        pr_number: int | None,
        ci_state: str | None = None,
        artifacts: list[dict[str, str]] | None = None,
        expected_revision: int,
        idempotency_key: str,
        ci_receipt: dict[str, Any] | None = None,
        ci_run_id: str | None = None,
        ci_credential: str | None = None,
    ) -> dict[str, Any]:
        """Pre-QA admission gate: refuses incomplete milestones, missing PR, non-passing CI, or corrupt artifacts without spending substantive QA allowance.

        An explicit ``ci_state="SUCCESS"`` needs a credentialed ci_verdict receipt for ``head_sha``."""
        if ci_state is not None and ci_state not in CI_STATES:
            raise ControllerError("invalid_ci_state", "$.ci_state", f"one of {CI_STATES}", ci_state)
        idem_payload = {
            "op": "request_final_qa",
            "feature_id": feature_id,
            "head_sha": head_sha,
            "pr_number": pr_number,
            "ci_state": ci_state,
            "artifacts": artifacts,
        }
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_feature_dependencies(conn, feature_id)
                f_row = self._require_feature_row(conn, feature_id)
                self._require_worktree_available(conn, f_row["canonical_worktree"], owner=feature_id)
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    previous = cached.get("state") or {}
                    if cached.get("admitted") and (
                        f_row["head_sha"] != previous.get("head_sha")
                        or f_row["pr_number"] != previous.get("pr_number")
                        or f_row["contract_version"] != previous.get("contract_version")
                        or f_row["contract_sha256"] != previous.get("contract_sha256")
                        or f_row["ci_state"] != "SUCCESS"
                        or f_row["feature_state"] != "QA_READY"
                        or f_row["qa_state"] != "ELIGIBLE"
                    ):
                        raise ControllerError(
                            "stale_qa_admission", "$.idempotency_key",
                            "current eligible QA admission", idempotency_key,
                            category="ACCEPTANCE_GAP", retryable=False,
                        )
                    conn.execute("COMMIT")
                    return cached
                self._require_revision(f_row, expected_revision)
                admission_code = None
                if ci_state == "SUCCESS":
                    try:
                        self._require_ci_admission(head_sha, ci_receipt, ci_run_id, ci_credential)
                    except ControllerError as exc:
                        admission_code = exc.code
                m_rows = conn.execute(
                    "SELECT * FROM milestones WHERE feature_id = ? ORDER BY ordinal ASC",
                    (feature_id,),
                ).fetchall()
                missing_milestones = [
                    r["milestone_id"]
                    for r in m_rows
                    if r["state"] != "VERIFIED" or r["verified_head_sha"] != head_sha
                ]
                eff_pr = pr_number if pr_number is not None else f_row["pr_number"]
                missing_pr = eff_pr is None or int(eff_pr) <= 0
                unobserved_success = ci_state == "SUCCESS" and f_row["ci_state"] != "SUCCESS"
                eff_ci = f_row["ci_state"] if unobserved_success or ci_state is None else ci_state
                worktree = Path(f_row["canonical_worktree"])
                artifact_error = None
                if artifacts is not None:
                    try:
                        verify_artifacts(worktree, artifacts)
                    except ValueError as exc:
                        artifact_error = str(exc)

                reasons: list[str] = []
                if f_row["contract_version"] < 1:
                    reasons.append("CONTRACT_NOT_APPROVED")
                if missing_milestones:
                    reasons.append("MILESTONES_INCOMPLETE")
                trace_reason = _traceability_reason(conn, feature_id)
                if trace_reason and f_row["contract_version"] >= 1:
                    reasons.append(trace_reason)
                if missing_pr:
                    reasons.append("NO_PR")
                if artifact_error:
                    reasons.append(f"ARTIFACT_INVALID:{artifact_error}")
                if admission_code:
                    reasons.append(f"CI_ADMISSION_REFUSED:{admission_code}")
                if unobserved_success:
                    reasons.append("CI_SUCCESS_NOT_OBSERVED")
                if eff_ci == "SUCCESS" and (head_sha != f_row["head_sha"] or eff_pr != f_row["pr_number"]):
                    reasons.append("CI_HEAD_OR_PR_CHANGED")
                if eff_ci != "SUCCESS" and not reasons:
                    reasons.append("CI_NOT_SUCCESS")

                new_rev = int(f_row["revision"]) + 1
                next_mid = self._earliest_ready_milestone(conn, feature_id) if missing_milestones else None
                if reasons:
                    new_f_state = "ACTIVE" if missing_milestones else ("CI_WAIT" if eff_ci == "PENDING" else f_row["feature_state"])
                    conn.execute(
                        """
                        UPDATE features
                           SET feature_state = ?,
                               ci_state = ?,
                               head_sha = ?,
                               pr_number = COALESCE(?, pr_number),
                               administrative_retries = administrative_retries + 1,
                               revision = ?,
                               updated_at = ?
                         WHERE feature_id = ?
                        """,
                        (new_f_state, eff_ci, head_sha, eff_pr, new_rev, _now_iso(), feature_id),
                    )
                    state = self._serialize_feature(conn, feature_id)
                    res = {
                        "admitted": False,
                        "reasons": reasons,
                        "missing_milestones": missing_milestones,
                        "missing_pr": missing_pr,
                        "artifact_error": artifact_error,
                        "scheduled_milestone_id": next_mid,
                        "substantive_qa_spent": 0,
                        "state": state,
                    }
                    self._append_journal(
                        conn,
                        feature_id=feature_id,
                        milestone_id=next_mid,
                        event_type="FINAL_QA_REFUSED",
                        actor_role="controller",
                        run_id=None,
                        lease_id=None,
                        expected_revision=expected_revision,
                        new_revision=new_rev,
                        source_head_sha=head_sha,
                        contract_hash=f_row["contract_sha256"],
                        evidence_ids=[],
                        idempotency_key=idempotency_key,
                        payload_for_idempotency=idem_payload,
                        details=res,
                        result_snapshot=res,
                    )
                    conn.execute("COMMIT")
                    return res

                conn.execute(
                    """
                    UPDATE features
                       SET feature_state = 'QA_READY',
                           qa_state = 'ELIGIBLE',
                           ci_state = 'SUCCESS',
                           pr_number = ?,
                           head_sha = ?,
                           revision = ?,
                           updated_at = ?
                     WHERE feature_id = ?
                    """,
                    (int(eff_pr or 0), head_sha, new_rev, _now_iso(), feature_id),
                )
                state = self._serialize_feature(conn, feature_id)
                res = {
                    "admitted": True,
                    "reasons": [],
                    "missing_milestones": [],
                    "missing_pr": False,
                    "artifact_error": None,
                    "scheduled_milestone_id": None,
                    "substantive_qa_spent": 0,
                    "state": state,
                }
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=None,
                    event_type="FINAL_QA_ELIGIBLE",
                    actor_role="controller",
                    run_id=None,
                    lease_id=None,
                    expected_revision=expected_revision,
                    new_revision=new_rev,
                    source_head_sha=head_sha,
                    contract_hash=f_row["contract_sha256"],
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details=res,
                    result_snapshot=res,
                )
                conn.execute("COMMIT")
                return res
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def observe_ci(
        self,
        feature_id: str,
        *,
        pr_number: int,
        observer: Callable[[str, int], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Supported admission path: run the ci_verdict observer for the feature's exact head.

        The controller process mints its own per-run credential (never returned or stored)
        and feeds the receipt to ``process_ci_notification``. A failed receipt is recorded
        as FAILED; other non-passed receipts are not recorded; a receipt for another head
        is journaled and ignored as stale."""
        if not ci_admission.platform_supported():
            raise ControllerError(ci_admission.UNSUPPORTED_CODE, "$.ci_receipt",
                                  "Linux launcher-issued credential", "unsupported platform",
                                  category="ACCEPTANCE_GAP", retryable=False)
        if observer is None:
            from .ci_verdict import verdict as observer
        feature = self.get_feature(feature_id)
        receipt = observer(feature["repository"], int(pr_number))
        state = receipt.get("state") if isinstance(receipt, dict) else None
        head = receipt.get("head") if isinstance(receipt, dict) else None
        if state not in ("passed", "failed") or not isinstance(head, str) or not re.fullmatch(r"[0-9a-f]{40}", head):
            return {"admitted": False, "observed_state": state, "reason": "no_admissible_receipt"}
        key = f"observe-ci:{feature_id}:{head}:{state}:{feature['revision']}"
        if state == "failed":
            res = self.process_ci_notification(feature_id, head_sha=head, ci_state="FAILED", idempotency_key=key,
                                               details={"observer_receipt_state": state})
            return {"admitted": False, "observed_state": state, "result": res}
        if self.ci_admission_authority is None:
            self.ci_admission_authority = ci_admission.CIAdmissionAuthority()
        run_id = f"observe-{uuid.uuid4().hex}"
        res = self.process_ci_notification(
            feature_id, head_sha=head, ci_state="SUCCESS", idempotency_key=key,
            details={"observer_receipt_state": state}, ci_receipt=receipt, ci_run_id=run_id,
            ci_credential=self.ci_admission_authority.issue(run_id, head))
        return {"admitted": not res.get("ignored", False), "observed_state": state, "result": res}

    def process_ci_notification(
        self,
        feature_id: str,
        *,
        head_sha: str,
        ci_state: str,
        details: dict[str, Any] | None = None,
        expected_revision: int | None = None,
        idempotency_key: str,
        ci_receipt: dict[str, Any] | None = None,
        ci_run_id: str | None = None,
        ci_credential: str | None = None,
    ) -> dict[str, Any]:
        """Nonconsuming exact-head CI notification processing. CI waits and retries debit zero substantive QA or repair budget.

        A SUCCESS for the current head needs a credentialed ci_verdict receipt; stale-head
        notifications are recorded and ignored without one."""
        if ci_state not in CI_STATES:
            raise ControllerError("invalid_ci_state", "$.ci_state", f"one of {CI_STATES}", ci_state)
        idem_payload = {
            "op": "process_ci_notification",
            "feature_id": feature_id,
            "head_sha": head_sha,
            "ci_state": ci_state,
            "details": details or {},
        }
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if ci_state == "SUCCESS":
                    self._require_feature_dependencies(conn, feature_id)
                f_row = self._require_feature_row(conn, feature_id)
                if head_sha != f_row["head_sha"]:
                    # A notification for an old head is journaled as a no-op: no state, budget or revision change.
                    cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                    if cached is None:
                        res = {
                            "feature_id": feature_id,
                            "head_sha": head_sha,
                            "ci_state": ci_state,
                            "ignored": True,
                            "ignored_reason": "stale_ci_head",
                            "current_head_sha": f_row["head_sha"],
                            "feature_state": f_row["feature_state"],
                            "qa_state": f_row["qa_state"],
                            "substantive_qa_spent": 0,
                            "source_repair_spent": 0,
                            "state": self._serialize_feature(conn, feature_id),
                        }
                        self._append_journal(
                            conn,
                            feature_id=feature_id,
                            milestone_id=None,
                            event_type="CI_NOTIFICATION_PROCESSED",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                            actor_role="ci",
                            run_id=None,
                            lease_id=None,
                            expected_revision=f_row["revision"],
                            new_revision=f_row["revision"],
                            source_head_sha=head_sha,
                            contract_hash=f_row["contract_sha256"],
                            evidence_ids=[],
                            idempotency_key=idempotency_key,
                            payload_for_idempotency=idem_payload,
                            details={"ci_state": ci_state, "details": details or {}, "ignored": True,
                                     "ignored_reason": "stale_ci_head"},
                            result_snapshot=res,
                        )
                        conn.execute("COMMIT")
                        return res
                    if cached.get("ignored"):
                        conn.execute("COMMIT")
                        return cached
                    raise ControllerError(
                        "stale_ci_head", "$.head_sha", f"current feature head {f_row['head_sha']}",
                        head_sha, category="ACCEPTANCE_GAP", retryable=False,
                    )
                if ci_state == "SUCCESS":
                    self._require_worktree_available(conn, f_row["canonical_worktree"], owner=feature_id)
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    previous = cached.get("state") or {}
                    if cached.get("ignored") or f_row["revision"] != previous.get("revision"):
                        raise ControllerError(
                            "stale_ci_receipt", "$.idempotency_key", "current CI notification",
                            idempotency_key, category="ACCEPTANCE_GAP", retryable=False,
                        )
                    conn.execute("COMMIT")
                    return cached
                if expected_revision is not None:
                    self._require_revision(f_row, expected_revision)
                if ci_state == "SUCCESS":
                    self._require_ci_admission(head_sha, ci_receipt, ci_run_id, ci_credential)

                new_rev = int(f_row["revision"]) + 1
                curr_f_state = f_row["feature_state"]
                curr_qa_state = f_row["qa_state"]
                new_f_state = curr_f_state
                new_qa_state = curr_qa_state

                # Check milestones completion on head_sha
                m_rows = conn.execute(
                    "SELECT * FROM milestones WHERE feature_id = ?",
                    (feature_id,),
                ).fetchall()
                all_milestones_verified = bool(m_rows) and all(
                    r["state"] == "VERIFIED" and r["verified_head_sha"] == head_sha
                    for r in m_rows
                )
                has_pr = f_row["pr_number"] is not None and int(f_row["pr_number"]) > 0

                if ci_state == "PENDING":
                    if curr_f_state in {"ACTIVE", "INTEGRATION_READY", "CI_WAIT"}:
                        new_f_state = "CI_WAIT"
                elif ci_state == "SUCCESS":
                    if (head_sha == f_row["head_sha"] and all_milestones_verified and has_pr
                            and curr_f_state in {"ACTIVE", "INTEGRATION_READY", "CI_WAIT", "QA_READY"}):
                        new_f_state = "QA_READY"
                        new_qa_state = "TARGETED_REVIEW" if curr_qa_state == "TARGETED_REVIEW" else "ELIGIBLE"
                elif ci_state in {"FAILED", "CANCELLED", "STALE"}:
                    if curr_f_state == "CI_WAIT":
                        new_f_state = "ACTIVE"

                conn.execute(
                    """
                    UPDATE features
                       SET ci_state = ?,
                           feature_state = ?,
                           qa_state = ?,
                           revision = ?,
                           updated_at = ?
                     WHERE feature_id = ?
                    """,
                    (ci_state, new_f_state, new_qa_state, new_rev, _now_iso(), feature_id),
                )
                state = self._serialize_feature(conn, feature_id)
                res = {
                    "feature_id": feature_id,
                    "head_sha": head_sha,
                    "ci_state": ci_state,
                    "feature_state": new_f_state,
                    "qa_state": new_qa_state,
                    "substantive_qa_spent": 0,
                    "source_repair_spent": 0,
                    "state": state,
                }
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=None,
                    event_type="CI_NOTIFICATION_PROCESSED",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                    actor_role="ci",
                    run_id=None,
                    lease_id=None,
                    expected_revision=f_row["revision"],
                    new_revision=new_rev,
                    source_head_sha=head_sha,
                    contract_hash=f_row["contract_sha256"],
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details={"ci_state": ci_state, "details": details or {}},
                    result_snapshot=res,
                )
                conn.execute("COMMIT")
                return res
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def record_review_verdict(
        self,
        feature_id: str,
        *,
        head_sha: str,
        verdict: str,
        reviewer: str,
        reviewer_role: str = "independent_reviewer",
        author: str | None = None,
        defects: list[dict[str, Any]] | list[str] | None = None,
        review_url: str | None = None,
        review_content: str = "",
        visual_evidence: dict[str, Any] | None = None,
        expected_revision: int | None = None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Record a review claim after QA admission; reviewer identity is not authenticated here."""
        valid_verdicts = {"APPROVED", "DEFECTS_FOUND", "INCONCLUSIVE", "REJECTED_VISUAL", "REJECTED_A11Y"}
        if verdict not in valid_verdicts:
            raise ControllerError("invalid_verdict", "$.verdict", f"one of {valid_verdicts}", verdict)
        if not isinstance(reviewer, str) or not reviewer.strip():
            raise ControllerError("invalid_reviewer", "$.reviewer", "nonempty string", reviewer)
        _require_valid_findings(defects, "$.defects")
        if author is not None and reviewer.strip().lower() == author.strip().lower():
            raise ControllerError(
                "self_review_rejected",
                "$.reviewer",
                "independent non-author reviewer",
                reviewer,
                category="SECURITY_INCIDENT",
                retryable=False,
            )
        if reviewer_role not in {"independent_reviewer", "qa-judge", "reviewer"}:
            raise ControllerError(
                "unauthorized_reviewer",
                "$.reviewer_role",
                "authorized independent reviewer",
                reviewer_role,
                category="SECURITY_INCIDENT",
                retryable=False,
            )

        idem_payload = {
            "op": "record_review_verdict",
            "feature_id": feature_id,
            "head_sha": head_sha,
            "verdict": verdict,
            "reviewer": reviewer.strip(),
            "defects": defects or [],
            "visual_evidence": visual_evidence or {},
        }
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_feature_dependencies(conn, feature_id)
                f_row = self._require_feature_row(conn, feature_id)
                self._require_worktree_available(conn, f_row["canonical_worktree"], owner=feature_id)
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    _require_current_review_receipt(f_row, cached)
                    conn.execute("COMMIT")
                    return cached
                if expected_revision is not None:
                    self._require_revision(f_row, expected_revision)

                # Reject self-review if reviewer held a worker lease
                l_workers = conn.execute(
                    "SELECT DISTINCT worker_id FROM leases WHERE feature_id = ?",
                    (feature_id,),
                ).fetchall()
                if any(w["worker_id"].strip().lower() == reviewer.strip().lower() for w in l_workers):
                    raise ControllerError(
                        "self_review_rejected",
                        "$.reviewer",
                        "independent non-worker reviewer",
                        reviewer,
                        category="SECURITY_INCIDENT",
                        retryable=False,
                    )

                if head_sha != f_row["head_sha"]:
                    raise ControllerError(
                        "stale_review_head",
                        "$.head_sha",
                        f"current feature head {f_row['head_sha']}",
                        head_sha,
                        category="RUN_PROTOCOL_ERROR",
                        retryable=False,
                    )

                if f_row["ci_state"] != "SUCCESS":
                    raise ControllerError("review_ci_not_ready", "$.ci_state", "SUCCESS", f_row["ci_state"],
                                          category="ACCEPTANCE_GAP", retryable=True)
                # Check substantive QA budget: max 1 comprehensive review before repair
                if f_row["substantive_qa_reviews"] >= 1:
                    raise ControllerError(
                        "qa_budget_exhausted",
                        "$.substantive_qa_reviews",
                        "at most 1 substantive review before repair",
                        f_row["substantive_qa_reviews"],
                        category="ACCEPTANCE_GAP",
                        retryable=False,
                    )

                if f_row["feature_state"] != "QA_READY" or f_row["qa_state"] != "ELIGIBLE":
                    raise ControllerError("review_not_eligible", "$.qa_state", "eligible final QA", f_row["qa_state"],
                                          category="ACCEPTANCE_GAP", retryable=False)

                sub_debit = 0
                repair_debit = 0
                if verdict in {"DEFECTS_FOUND", "REJECTED_VISUAL", "REJECTED_A11Y"}:
                    new_f_state = "QA_DEFECTS"
                    new_qa_state = "DEFECTS_FOUND"
                    sub_debit = 1
                    repair_debit = 1
                    event_type = "SUBSTANTIVE_DEFECT_RECORDED"  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                elif verdict == "APPROVED":
                    new_f_state = "QA_APPROVED"
                    new_qa_state = "APPROVED"
                    sub_debit = 1
                    event_type = "REVIEW_APPROVED"
                else:  # INCONCLUSIVE
                    new_f_state = f_row["feature_state"]
                    new_qa_state = "INCONCLUSIVE"
                    event_type = "REVIEW_INCONCLUSIVE"

                new_rev = int(f_row["revision"]) + 1
                conn.execute(
                    """
                    UPDATE features
                       SET substantive_qa_reviews = substantive_qa_reviews + ?,
                           source_repair_rounds = source_repair_rounds + ?,
                           feature_state = ?,
                           qa_state = ?,
                           revision = ?,
                           updated_at = ?
                     WHERE feature_id = ?
                    """,
                    (sub_debit, repair_debit, new_f_state, new_qa_state, new_rev, _now_iso(), feature_id),
                )
                if defects:
                    conn.execute(
                        "UPDATE milestones SET open_defects_json = ? WHERE feature_id = ?",
                        (json.dumps(defects, sort_keys=True), feature_id),
                    )

                state = self._serialize_feature(conn, feature_id)
                res = {
                    "feature_id": feature_id,
                    "head_sha": head_sha,
                    "verdict": verdict,
                    "reviewer": reviewer,
                    "reviewer_role": reviewer_role,
                    "substantive_qa_spent": sub_debit,
                    "source_repair_spent": repair_debit,
                    "defects": defects or [],
                    "state": state,
                }
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=None,
                    event_type=event_type,
                    actor_role=reviewer_role,
                    run_id=None,
                    lease_id=None,
                    expected_revision=f_row["revision"],
                    new_revision=new_rev,
                    source_head_sha=head_sha,
                    contract_hash=f_row["contract_sha256"],
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details={
                        "verdict": verdict,
                        "reviewer": reviewer,
                        "review_url": review_url,
                        "defects": defects or [],
                        "visual_evidence": visual_evidence or {},
                    },
                    result_snapshot=res,
                )
                conn.execute("COMMIT")
                return res
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def record_repair(
        self,
        feature_id: str,
        *,
        old_head_sha: str,
        new_head_sha: str,
        repair_diff: str,
        affected_paths: list[str],
        cited_defects: list[str],
        defects: list[dict[str, Any]] | list[str] | None = None,
        expected_revision: int | None = None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Record bounded legitimate source repair after cited defects.

        `defects` optionally carries structured findings (e.g. disposition repaired-in-qa)."""
        _require_valid_findings(defects, "$.defects")
        if not re.fullmatch(SHA, new_head_sha):
            raise ControllerError("invalid_head_sha", "$.new_head_sha", "40-char lowercase hex SHA", new_head_sha)
        if not isinstance(repair_diff, str) or not repair_diff.strip():
            raise ControllerError("invalid_repair_diff", "$.repair_diff", "nonempty string", repair_diff)
        if not isinstance(affected_paths, list) or not affected_paths:
            raise ControllerError("invalid_affected_paths", "$.affected_paths", "nonempty list", affected_paths)
        if not isinstance(cited_defects, list) or not cited_defects or any(
            not isinstance(item, str) or not item.strip() for item in cited_defects
        ):
            raise ControllerError("invalid_cited_defects", "$.cited_defects", "nonempty list of defect references", cited_defects)

        idem_payload = {
            "op": "record_repair",
            "feature_id": feature_id,
            "old_head_sha": old_head_sha,
            "new_head_sha": new_head_sha,
            "repair_diff": repair_diff,
            "affected_paths": affected_paths,
            "cited_defects": cited_defects,
            **({"defects": defects} if defects else {}),
        }
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_feature_dependencies(conn, feature_id)
                f_row = self._require_feature_row(conn, feature_id)
                self._require_worktree_available(conn, f_row["canonical_worktree"], owner=feature_id)
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    previous = cached.get("state") or {}
                    if any(f_row[field] != previous.get(field) for field in
                           ("head_sha", "pr_number", "contract_sha256", "contract_version", "feature_state", "qa_state", "ci_state")):
                        raise ControllerError("stale_repair_receipt", "$.idempotency_key", "current repair state",
                                              idempotency_key, category="ACCEPTANCE_GAP", retryable=False)
                    conn.execute("COMMIT")
                    return cached
                if expected_revision is not None:
                    self._require_revision(f_row, expected_revision)

                if f_row["feature_state"] != "QA_DEFECTS" or f_row["qa_state"] != "DEFECTS_FOUND":
                    raise ControllerError("repair_not_eligible", "$.qa_state", "recorded substantive defects",
                                          f_row["qa_state"], category="ACCEPTANCE_GAP", retryable=False)
                if f_row["source_repair_rounds"] > 1:
                    raise ControllerError(
                        "repair_budget_exhausted",
                        "$.source_repair_rounds",
                        "at most 1 bounded repair round",
                        f_row["source_repair_rounds"],
                        category="ACCEPTANCE_GAP",
                        retryable=False,
                    )
                if old_head_sha != f_row["head_sha"] or new_head_sha == old_head_sha:
                    raise ControllerError("invalid_repair_heads", "$.old_head_sha", "current head and a different new head",
                                          old_head_sha, category="ACCEPTANCE_GAP", retryable=False)
                defect_row = conn.execute(
                    "SELECT details_json FROM journal_events WHERE feature_id = ? AND source_head_sha = ? "
                    "AND contract_hash = ? AND event_type = 'SUBSTANTIVE_DEFECT_RECORDED' "  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                    "ORDER BY seq DESC LIMIT 1", (feature_id, old_head_sha, f_row["contract_sha256"]),
                ).fetchone()
                recorded_defects = json.loads(defect_row["details_json"]).get("defects", []) if defect_row else []
                references = set()
                for defect in recorded_defects:
                    if isinstance(defect, str):
                        references.add(defect.strip())
                    elif isinstance(defect, dict):
                        references.update(value.strip() for key in ("defect_id", "description", "id", "summary")
                                          if isinstance((value := defect.get(key)), str) and value.strip())
                if not set(item.strip() for item in cited_defects).issubset(references):
                    raise ControllerError("unknown_repair_defect", "$.cited_defects", "recorded defect references",
                                          cited_defects, category="ACCEPTANCE_GAP", retryable=False)

                new_rev = int(f_row["revision"]) + 1
                conn.execute(
                    """
                    UPDATE features
                       SET head_sha = ?,
                           feature_state = 'ACTIVE',
                           qa_state = 'TARGETED_REVIEW',
                           revision = ?,
                           updated_at = ?
                     WHERE feature_id = ?
                    """,
                    (new_head_sha, new_rev, _now_iso(), feature_id),
                )
                conn.execute("UPDATE evidence_records SET valid = 0 WHERE feature_id = ? AND head_sha != ?",
                             (feature_id, new_head_sha))
                conn.execute(
                    "UPDATE milestones SET state = 'QUEUED', verified_head_sha = NULL, "
                    "verified_contract_sha256 = NULL, verified_evidence_id = NULL WHERE feature_id = ?",
                    (feature_id,),
                )
                state = self._serialize_feature(conn, feature_id)
                res = {
                    "feature_id": feature_id,
                    "old_head_sha": old_head_sha,
                    "new_head_sha": new_head_sha,
                    "affected_paths": affected_paths,
                    "cited_defects": cited_defects,
                    **({"defects": defects} if defects else {}),
                    "state": state,
                }
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=None,
                    event_type="REPAIR_RECORDED",
                    actor_role="worker",
                    run_id=None,
                    lease_id=None,
                    expected_revision=f_row["revision"],
                    new_revision=new_rev,
                    source_head_sha=new_head_sha,
                    contract_hash=f_row["contract_sha256"],
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details=res,
                    result_snapshot=res,
                )
                conn.execute("COMMIT")
                return res
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def record_targeted_verification(
        self,
        feature_id: str,
        *,
        head_sha: str,
        reviewer: str,
        passed: bool,
        original_reviewer: str | None = None,
        metadata: dict[str, Any] | None = None,
        expected_revision: int | None = None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Record targeted verification of a repaired candidate by the original reviewer.

        The original reviewer is read from the journaled defect receipt. The caller-supplied
        ``original_reviewer`` is deprecated and never used as authority; it is only checked
        for consistency with ``reviewer`` when given (fail closed), and warns.
        """
        if original_reviewer is not None:
            warnings.warn(
                "original_reviewer is deprecated: the original reviewer is taken from the journaled defect receipt",
                DeprecationWarning, stacklevel=2,
            )
            if reviewer.strip().lower() != original_reviewer.strip().lower():
                raise ControllerError(
                    "original_reviewer_mismatch",
                    "$.reviewer",
                    f"original reviewer {original_reviewer}",
                    reviewer,
                    category="SECURITY_INCIDENT",
                    retryable=False,
                )
        if metadata is not None:
            validate_native_review_metadata(metadata, phase="targeted_verification")

        idem_payload = {
            "op": "record_targeted_verification",
            "feature_id": feature_id,
            "head_sha": head_sha,
            "reviewer": reviewer.strip(),
            "passed": passed,
        }
        if original_reviewer is not None:
            idem_payload["original_reviewer"] = original_reviewer.strip()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_feature_dependencies(conn, feature_id)
                f_row = self._require_feature_row(conn, feature_id)
                self._require_worktree_available(conn, f_row["canonical_worktree"], owner=feature_id)
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    _require_current_review_receipt(f_row, cached)
                    conn.execute("COMMIT")
                    return cached
                if expected_revision is not None:
                    self._require_revision(f_row, expected_revision)

                if head_sha != f_row["head_sha"]:
                    raise ControllerError(
                        "stale_verification_head",
                        "$.head_sha",
                        f"current head {f_row['head_sha']}",
                        head_sha,
                        category="RUN_PROTOCOL_ERROR",
                        retryable=False,
                    )

                if f_row["ci_state"] != "SUCCESS":
                    raise ControllerError("review_ci_not_ready", "$.ci_state", "SUCCESS", f_row["ci_state"],
                                          category="ACCEPTANCE_GAP", retryable=True)
                if f_row["feature_state"] != "QA_READY" or f_row["qa_state"] != "TARGETED_REVIEW":
                    raise ControllerError("review_not_eligible", "$.qa_state", "targeted review after repair", f_row["qa_state"],
                                          category="ACCEPTANCE_GAP", retryable=False)

                if not _milestone_evidence_current(conn, f_row, head_sha):
                    raise ControllerError("repair_evidence_not_current", "$.milestones", "verified evidence on repaired head",
                                          None, category="ACCEPTANCE_GAP", retryable=True)

                repair = conn.execute(
                    "SELECT seq, details_json FROM journal_events WHERE feature_id = ? "
                    "AND event_type = 'REPAIR_RECORDED' AND source_head_sha = ? "
                    "AND contract_hash = ? ORDER BY seq DESC LIMIT 1",
                    (feature_id, head_sha, f_row["contract_sha256"]),
                ).fetchone()
                repair_details = json.loads(repair["details_json"]) if repair else {}
                defect = conn.execute(
                    "SELECT details_json FROM journal_events WHERE feature_id = ? "
                    "AND event_type = 'SUBSTANTIVE_DEFECT_RECORDED' AND source_head_sha = ? "  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                    "AND contract_hash = ? AND seq < ? ORDER BY seq DESC LIMIT 1",
                    (feature_id, repair_details.get("old_head_sha"), f_row["contract_sha256"],
                     repair["seq"] if repair else 0),
                ).fetchone()
                recorded = json.loads(defect["details_json"]).get("reviewer") if defect else None
                if not isinstance(recorded, str) or recorded.strip().lower() != reviewer.strip().lower():
                    raise ControllerError(
                        "original_reviewer_mismatch", "$.reviewer", "reviewer recorded for repaired defects",
                        reviewer, category="SECURITY_INCIDENT", retryable=False,
                    )

                new_rev = int(f_row["revision"]) + 1
                if passed:
                    new_f_state = "QA_APPROVED"
                    new_qa_state = "APPROVED"
                    tar_debit = 1
                    event_type = "TARGETED_VERIFICATION_RECORDED"  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                else:
                    new_f_state = "QA_DEFECTS"
                    new_qa_state = "DEFECTS_FOUND"
                    tar_debit = 0
                    event_type = "TARGETED_VERIFICATION_FAILED"  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential

                conn.execute(
                    """
                    UPDATE features
                       SET targeted_qa_verifications = targeted_qa_verifications + ?,
                           feature_state = ?,
                           qa_state = ?,
                           revision = ?,
                           updated_at = ?
                     WHERE feature_id = ?
                    """,
                    (tar_debit, new_f_state, new_qa_state, new_rev, _now_iso(), feature_id),
                )
                if passed:
                    conn.execute("UPDATE milestones SET open_defects_json = '[]' WHERE feature_id = ?", (feature_id,))

                state = self._serialize_feature(conn, feature_id)
                res = {
                    "feature_id": feature_id,
                    "head_sha": head_sha,
                    "reviewer": reviewer,
                    "passed": passed,
                    "targeted_qa_verifications_spent": tar_debit,
                    "state": state,
                }
                if original_reviewer is not None:
                    res["original_reviewer"] = original_reviewer
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=None,
                    event_type=event_type,
                    actor_role="reviewer",
                    run_id=None,
                    lease_id=None,
                    expected_revision=f_row["revision"],
                    new_revision=new_rev,
                    source_head_sha=head_sha,
                    contract_hash=f_row["contract_sha256"],
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details=res,
                    result_snapshot=res,
                )
                conn.execute("COMMIT")
                return res
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def evaluate_release(
        self,
        feature_id: str,
        *,
        expected_head_sha: str,
        pr_snapshot: dict[str, Any] | None = None,
        shadow_mode: bool = True,
    ) -> dict[str, Any]:
        """Evaluate local release claims in shadow mode; this does not authorize release."""
        if shadow_mode is not True:
            raise ControllerError("release_disabled", "$.shadow_mode", "shadow evaluation only", shadow_mode,
                                  category="ACCEPTANCE_GAP", retryable=False)
        with self._connect() as conn:
            return self._evaluate_release(conn, feature_id, expected_head_sha, pr_snapshot, shadow_mode)

    def _evaluate_release(
        self, conn: sqlite3.Connection, feature_id: str, expected_head_sha: str,
        pr_snapshot: dict[str, Any] | None, shadow_mode: bool,
    ) -> dict[str, Any]:
        f_row = self._require_feature_row(conn, feature_id)

        reasons: list[str] = []
        if self._legacy_verifier_history_unknown(conn):
            reasons.append("VERIFIER_HISTORY_UNKNOWN")  # g0:allow:secrets #168 public reason code
        elif self._worktree_conflict(conn, f_row["canonical_worktree"], owner=feature_id) is not None:
            reasons.append("WORKTREE_WRITER_UNVERIFIED")
        if conn.execute("SELECT 1 FROM feature_dependencies WHERE feature_id = ? LIMIT 1", (feature_id,)).fetchone():
            reasons.append("FEATURE_DEPENDENCIES_UNVERIFIED")
        if f_row["head_sha"] != expected_head_sha:
            reasons.append("STALE_HEAD_EVIDENCE")
        if f_row["ci_state"] != "SUCCESS":
            reasons.append("CI_NOT_SUCCESS")
        if f_row["qa_state"] != "APPROVED":
            reasons.append("QA_NOT_APPROVED")
        trace_reason = _traceability_reason(conn, feature_id)
        if trace_reason:
            reasons.append(trace_reason)
        if not _milestone_evidence_current(conn, f_row, expected_head_sha):
            reasons.append("MILESTONES_NOT_VERIFIED_ON_HEAD")  # g0:allow:secrets docs/pipeline-v2/program.md public refusal enum, not a credential

        if pr_snapshot is not None:
            pr_head = pr_snapshot.get("head_sha") or pr_snapshot.get("headRefOid")
            if pr_head and pr_head != expected_head_sha:
                reasons.append("STALE_PR_HEAD")
            if pr_snapshot.get("isDraft") or pr_snapshot.get("draft"):
                reasons.append("PR_IS_DRAFT")
            mergeable = pr_snapshot.get("mergeable")
            if mergeable not in (None, True, "MERGEABLE", "clean"):
                reasons.append(f"PR_NOT_MERGEABLE:{mergeable}")

        eligible = len(reasons) == 0 and f_row["feature_state"] in ("QA_APPROVED", "MERGE_READY")
        return {
            "feature_id": feature_id,
            "expected_head_sha": expected_head_sha,
            "eligible": eligible,
            "reasons": reasons,
            "shadow_mode": shadow_mode,
            "feature_state": f_row["feature_state"],
            "qa_state": f_row["qa_state"],
            "ci_state": f_row["ci_state"],
        }

    def submit_release(
        self,
        feature_id: str,
        *,
        expected_head_sha: str,
        provider_adapter_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
        expected_revision: int | None = None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Refuse provider submission until the authenticated release boundary exists.

        ``provider_adapter_fn`` is accepted for compatibility and is never called."""
        idem_payload = {
            "op": "submit_release",
            "feature_id": feature_id,
            "expected_head_sha": expected_head_sha,
        }
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._check_idempotency(conn, idempotency_key, idem_payload)
                f_row = self._require_feature_row(conn, feature_id)
                if expected_revision is not None:
                    self._require_revision(f_row, expected_revision)
                eval_res = self._evaluate_release(conn, feature_id, expected_head_sha, None, True)
                if not eval_res["eligible"]:
                    raise ControllerError(
                        "release_not_eligible",
                        "$.release_eligibility",
                        "all exact-head release conditions satisfied",
                        eval_res["reasons"],
                        category="ACCEPTANCE_GAP",
                        retryable=False,
                    )

                raise ControllerError(
                    "release_disabled", "$.provider", "authenticated provider with durable reconciliation",
                    None, category="ACCEPTANCE_GAP", retryable=False,
                    required_action="use shadow evaluation until the release boundary is implemented",
                )
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def verify_landing(
        self,
        feature_id: str,
        *,
        landing_sha: str,
        target_branch: str = "main",
        expected_files_present: list[str] | None = None,
        expected_files_deleted: list[str] | None = None,
        readback_content_checks: dict[str, Any] | None = None,
        expected_revision: int | None = None,
        idempotency_key: str,
    ) -> dict[str, Any]:
        """Verify GitHub target-branch state independently of the local worktree."""
        if not re.fullmatch(SHA, landing_sha):
            raise ControllerError("invalid_landing_sha", "$.landing_sha", "40-char lowercase hex SHA", landing_sha)
        if readback_content_checks is not None and readback_content_checks != {}:
            raise ControllerError("unsupported_landing_checks", "$.readback_content_checks", "empty until content checks are supported", readback_content_checks)
        if (any(value is not None and not isinstance(value, list) for value in (expected_files_present, expected_files_deleted))
                or any(not isinstance(path, str) or not path for path in (expected_files_present or []) + (expected_files_deleted or []))):
            raise ControllerError("invalid_landing_path", "$.expected_files", "nonempty repository-relative paths", None)

        idem_payload = {
            "op": "verify_landing",
            "feature_id": feature_id,
            "landing_sha": landing_sha,
            "target_branch": target_branch,
            "expected_files_present": expected_files_present or [],
            "expected_files_deleted": expected_files_deleted or [],
            "readback_content_checks": readback_content_checks or {},
        }
        with self._connect() as conn:
            cached = self._check_idempotency(conn, idempotency_key, idem_payload)
            if cached is not None:
                return cached
            snapshot = self._require_feature_row(conn, feature_id)
            if expected_revision is not None:
                self._require_revision(snapshot, expected_revision)
            if snapshot["feature_state"] != "MERGING":
                raise ControllerError("landing_not_submitted", "$.feature_state", "MERGING", snapshot["feature_state"], category="ACCEPTANCE_GAP")
            revision = snapshot["revision"]
            repository, pr_number, head = snapshot["repository"], snapshot["pr_number"], snapshot["head_sha"]
        try:
            readback = verify_github_landing(repository, pr_number, head, landing_sha, target_branch,
                                             expected_files_present or [], expected_files_deleted or [])
        except SourceError as exc:
            raise ControllerError("landing_readback_unverified", "$.landing", "verified merged PR and target-branch content", str(exc), category="ACCEPTANCE_GAP", retryable=True) from exc
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    conn.execute("COMMIT")
                    return cached
                f_row = self._require_feature_row(conn, feature_id)
                self._require_revision(f_row, revision)
                if (f_row["feature_state"] != "MERGING" or f_row["repository"] != repository
                        or f_row["pr_number"] != pr_number or f_row["head_sha"] != head):
                    raise ControllerError("stale_landing_evidence", "$.landing", "unchanged submitted feature", None, category="ACCEPTANCE_GAP")

                new_rev = int(f_row["revision"]) + 1
                conn.execute(
                    """
                    UPDATE features
                       SET feature_state = 'LANDED_VERIFIED',
                           landing_sha = ?,
                           landing_verified = 1,
                           revision = ?,
                           updated_at = ?
                     WHERE feature_id = ?
                    """,
                    (landing_sha, new_rev, _now_iso(), feature_id),
                )
                state = self._serialize_feature(conn, feature_id)
                state["landing_sha"] = landing_sha
                state["landing_verified"] = True
                res = {
                    "feature_id": feature_id,
                    "landing_sha": landing_sha,
                    "target_branch": target_branch,
                    "verified_landing": True,
                    "readback": readback,
                    "state": state,
                }
                self._append_journal(
                    conn,
                    feature_id=feature_id,
                    milestone_id=None,
                    event_type="LANDING_VERIFIED",
                    actor_role="controller",
                    run_id=None,
                    lease_id=None,
                    expected_revision=f_row["revision"],
                    new_revision=new_rev,
                    source_head_sha=landing_sha,
                    contract_hash=f_row["contract_sha256"],
                    evidence_ids=[],
                    idempotency_key=idempotency_key,
                    payload_for_idempotency=idem_payload,
                    details=res,
                    result_snapshot=res,
                )
                conn.execute("COMMIT")
                return res
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def enqueue_outbox(
        self,
        feature_id: str,
        *,
        action_type: str,
        target_id: str,
        payload: dict[str, Any],
        idempotency_key: str,
    ) -> dict[str, Any]:
        if not isinstance(idempotency_key, str) or not idempotency_key.strip():
            raise ControllerError("missing_idempotency_key", "$.idempotency_key", "nonempty string", idempotency_key)
        p_sha = _payload_digest(payload)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                self._require_feature_dependencies(conn, feature_id)
                feature = self._require_feature_row(conn, feature_id)
                self._require_worktree_available(conn, feature["canonical_worktree"], owner=feature_id)
                existing = conn.execute(
                    "SELECT * FROM outbox WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing is not None:
                    if existing["payload_sha256"] != p_sha:
                        raise ControllerError(
                            "outbox_idempotency_conflict",
                            "$.idempotency_key",
                            f"payload matching sha256 {existing['payload_sha256']}",
                            payload,
                            retryable=False,
                        )
                    conn.execute("COMMIT")
                    return {
                        "outbox_id": existing["outbox_id"],
                        "feature_id": existing["feature_id"],
                        "action_type": existing["action_type"],
                        "target_id": existing["target_id"],
                        "payload": json.loads(existing["payload_json"]),
                        "status": existing["status"],
                        "receipt": json.loads(existing["receipt_json"]) if existing["receipt_json"] else None,
                    }
                outbox_id = "outbox-" + str(uuid.uuid4())
                now = _now_iso()
                conn.execute(
                    """
                    INSERT INTO outbox (
                        outbox_id, feature_id, action_type, target_id,
                        payload_json, payload_sha256, idempotency_key,
                        status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'PENDING', ?, ?)
                    """,
                    (
                        outbox_id,
                        feature_id,
                        action_type,
                        target_id,
                        json.dumps(payload, sort_keys=True),
                        p_sha,
                        idempotency_key,
                        now,
                        now,
                    ),
                )
                conn.execute("COMMIT")
                return {
                    "outbox_id": outbox_id,
                    "feature_id": feature_id,
                    "action_type": action_type,
                    "target_id": target_id,
                    "payload": payload,
                    "status": "PENDING",
                    "receipt": None,
                }
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def reconcile_outbox(
        self,
        feature_id: str,
        *,
        executor_fn: Callable[[dict[str, Any]], dict[str, Any]],
        readback_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        """Reconcile pending outbox intents by reading back remote state before executing."""
        with self._connect() as conn:
            self._require_feature_dependencies(conn, feature_id)
            feature = self._require_feature_row(conn, feature_id)
            self._require_worktree_available(conn, feature["canonical_worktree"], owner=feature_id)
            rows = conn.execute(
                "SELECT * FROM outbox WHERE feature_id = ? AND status = 'PENDING' ORDER BY created_at ASC",
                (feature_id,),
            ).fetchall()
            if rows:
                self._require_outbox_supervision(feature_id)
        results: list[dict[str, Any]] = []
        for r in rows:
            entry = {
                "outbox_id": r["outbox_id"],
                "feature_id": r["feature_id"],
                "action_type": r["action_type"],
                "target_id": r["target_id"],
                "payload": json.loads(r["payload_json"]),
                "idempotency_key": r["idempotency_key"],
            }
            receipt = None
            if readback_fn is not None:
                observed = readback_fn(entry)
                if isinstance(observed, dict) and observed.get("already_applied"):
                    receipt = observed
            if receipt is None:
                receipt = executor_fn(entry)
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    conn.execute(
                        "UPDATE outbox SET status = 'APPLIED', receipt_json = ?, updated_at = ? WHERE outbox_id = ?",
                        (json.dumps(receipt, sort_keys=True), _now_iso(), r["outbox_id"]),
                    )
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
            results.append({**entry, "status": "APPLIED", "receipt": receipt})
        return results

    def handle_native_compatibility_request(
        self,
        feature_id: str,
        milestone_id: str,
        *,
        native_action: str,
        lease_id: str,
        head_sha: str,
        summary: str = "",
        reason: str = "",
        external_prerequisite: str | None = None,
        pr_number: int | None = None,
        metadata: dict[str, Any] | None = None,
        expected_revision: int,
        idempotency_key: str,
        actor_role: str = "worker",
    ) -> dict[str, Any]:
        """Translate native worker tool requests (kanban_complete, kanban_request_review, kanban_block) into controller transitions."""
        _require_request_actor(actor_role)
        if native_action == "kanban_complete":
            state = self.request_milestone_verification(
                feature_id,
                milestone_id,
                lease_id=lease_id,
                head_sha=head_sha,
                summary=summary or f"Milestone {milestone_id} verification requested",
                worker_claim=metadata,
                expected_revision=expected_revision,
                idempotency_key=idempotency_key,
                actor_role=actor_role,
            )
            return {
                "translated_action": "REQUEST_MILESTONE_VERIFICATION",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                "feature_completed": False,
                "state": state,
            }
        if native_action == "kanban_request_review":
            if metadata is not None:
                validate_native_review_metadata(metadata)
            res = self.request_final_qa(
                feature_id,
                head_sha=head_sha,
                pr_number=pr_number or (metadata.get("pr") if isinstance(metadata, dict) else None),
                expected_revision=expected_revision,
                idempotency_key=idempotency_key,
            )
            return {
                "translated_action": "FINAL_QA_ADMISSION_CHECK",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                "admitted": res["admitted"],
                "qa_decision": res,
            }
        if native_action == "kanban_block":
            if external_prerequisite and str(external_prerequisite).strip():
                self._terminate_supervised_before_txn(feature_id, milestone_id, lease_id,
                                                      idempotency_key=idempotency_key,
                                                      expected_revision=expected_revision)
                with self._connect() as conn:
                    conn.execute("BEGIN IMMEDIATE")
                    try:
                        f_row = self._require_feature_row(conn, feature_id)
                        self._require_revision(f_row, expected_revision)
                        l_row = self._require_active_lease(conn, feature_id, milestone_id, lease_id)
                        new_rev = int(f_row["revision"]) + 1
                        self._stop_supervised_writers_for_release(conn, lease_id)
                        conn.execute(
                            "UPDATE leases SET status = 'RELEASED', fenced_reason = 'blocked_external' WHERE lease_id = ?",
                            (lease_id,),
                        )
                        conn.execute(
                            "UPDATE milestones SET state = 'BLOCKED_EXTERNAL', active_lease_id = NULL WHERE feature_id = ? AND milestone_id = ?",
                            (feature_id, milestone_id),
                        )
                        conn.execute(
                            "UPDATE features SET feature_state = 'BLOCKED_EXTERNAL', revision = ?, updated_at = ? WHERE feature_id = ?",
                            (new_rev, _now_iso(), feature_id),
                        )
                        state = self._serialize_feature(conn, feature_id)
                        out = {
                            "translated_action": "BLOCKED_EXTERNAL",
                            "external_prerequisite": str(external_prerequisite).strip(),
                            "reason": reason,
                            "state": state,
                        }
                        self._append_journal(
                            conn,
                            feature_id=feature_id,
                            milestone_id=milestone_id,
                            event_type="BLOCKED_EXTERNAL",
                            actor_role=actor_role,
                            run_id=l_row["run_id"],
                            lease_id=lease_id,
                            expected_revision=expected_revision,
                            new_revision=new_rev,
                            source_head_sha=head_sha,
                            contract_hash=f_row["contract_sha256"],
                            evidence_ids=[],
                            idempotency_key=idempotency_key,
                            payload_for_idempotency={
                                "op": "native_block_external",
                                "feature_id": feature_id,
                                "milestone_id": milestone_id,
                                "external_prerequisite": str(external_prerequisite).strip(),
                                **({} if actor_role == "worker" else {"actor_role": actor_role}),
                            },
                            details=out,
                            result_snapshot=out,
                        )
                        conn.execute("COMMIT")
                        return out
                    except Exception:
                        conn.execute("ROLLBACK")
                        raise
            # Incomplete engineering work under runtime budget becomes a checkpoint, not a block
            state = self.record_checkpoint(
                feature_id,
                milestone_id,
                lease_id=lease_id,
                head_sha=head_sha,
                changed_paths=[],
                tests_run=[],
                open_criteria=[reason or "unfinished_engineering"],
                owned_resources=[],
                next_command=[],
                expected_revision=expected_revision,
                idempotency_key=idempotency_key,
            )
            return {
                "translated_action": "MILESTONE_CHECKPOINTED",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                "external_prerequisite": None,
                "state": state,
            }
        raise ControllerError(
            "unknown_native_action",
            "$.native_action",
            "kanban_complete | kanban_request_review | kanban_block",
            native_action,
        )

    def resolve_milestone_routing(
        self,
        feature_id: str,
        milestone_id: str,
        *,
        risk_scores: dict[str, Any] | None = None,
        requested_tier: str | None = None,
        requested_model: str | None = None,
        requested_provider: str | None = None,
        allowlist: dict[str, Any] | None = None,
        user_override: dict[str, Any] | None = None,
        surfaces: list[str] | None = None,
        rationale: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        with self._connect() as conn:
            feat = self._require_feature_row(conn, feature_id)
            eff_allowlist = narrow_allowlist(
                trusted_allowlist(self.root, DEFAULT_CODEX_ALLOWLIST), allowlist
            )
            allowed_providers = eff_allowlist.get("allowed_providers", ["openai-codex", "codex"])
            allowed_models = eff_allowlist.get("allowed_models", ["gpt-6-luna", "gpt-6.1-sol"])
            tier_defaults = eff_allowlist.get(
                "tier_defaults",
                {"economy": "gpt-6-luna", "standard": "gpt-6-luna", "strong": "gpt-6.1-sol"},
            )

            is_override = False
            if user_override and isinstance(user_override, dict):
                is_override = True
                tier = str(user_override.get("tier") or "standard")
                model = str(user_override.get("model") or tier_defaults.get(tier, "gpt-6-luna"))
                provider = str(user_override.get("provider") or eff_allowlist.get("provider", "openai-codex"))
                reason = str(user_override.get("reason") or "User explicit override")
            else:
                provider = requested_provider or eff_allowlist.get("provider", "openai-codex")
                if risk_scores or surfaces:
                    rubric = evaluate_risk_rubric(risk_scores or {}, surfaces=surfaces)
                    tier = rubric["requested_tier"]
                    reason = rationale or rubric["rationale"]
                elif requested_tier:
                    tier = requested_tier
                    reason = rationale or f"Requested tier {requested_tier}"
                else:
                    tier = "standard"
                    reason = rationale or "Default standard tier"
                model = requested_model or tier_defaults.get(tier, "gpt-6-luna")

            if provider not in allowed_providers:
                raise ControllerError(
                    "unauthorized_provider",
                    "$.provider",
                    f"one of {allowed_providers}",
                    provider,
                    category="SECURITY_INCIDENT",
                    retryable=False,
                    required_action="use locally authorized Codex model provider",
                )
            if model not in allowed_models:
                raise ControllerError(
                    "unauthorized_model",
                    "$.model",
                    f"one of {allowed_models}",
                    model,
                    category="SECURITY_INCIDENT",
                    retryable=False,
                    required_action="use locally authorized Codex model",
                )

            selection_id = f"sel-{uuid.uuid4().hex[:12]}"
            now = _now_iso()
            retry_policy = {
                "same_defect_limit": 2,
                "escalate_on_substantive_repeat": True,
            }

            conn.execute(
                """
                INSERT INTO model_selections (
                    selection_id, feature_id, milestone_id, routing_policy_version,
                    risk_json, requested_tier, requested_model, requested_provider,
                    resolved_model, resolved_provider, rationale, user_override,
                    retry_policy_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    selection_id,
                    feature_id,
                    milestone_id,
                    1,
                    json.dumps(risk_scores or {}),
                    tier,
                    requested_model or model,
                    requested_provider or provider,
                    model,
                    provider,
                    reason,
                    1 if is_override else 0,
                    json.dumps(retry_policy),
                    now,
                ),
            )

            rec = {
                "selection_id": selection_id,
                "feature_id": feature_id,
                "milestone_id": milestone_id,
                "routing_policy_version": 1,
                "risk": risk_scores or {},
                "requested_tier": tier,
                "requested_model": requested_model or model,
                "requested_provider": requested_provider or provider,
                "resolved_model": model,
                "resolved_provider": provider,
                "rationale": reason,
                "user_override": is_override,
                "retry_policy": retry_policy,
                "created_at": now,
            }

            self._append_journal(
                conn,
                feature_id=feature_id,
                milestone_id=milestone_id,
                event_type="MODEL_ROUTED",
                actor_role="planner",
                run_id=None,
                lease_id=None,
                expected_revision=feat["revision"],
                new_revision=feat["revision"] + 1,
                source_head_sha=feat["head_sha"],
                contract_hash=feat["contract_sha256"],
                evidence_ids=[],
                idempotency_key=idempotency_key or f"model-route-{selection_id}",
                payload_for_idempotency={"selection": rec},
                details={"selection_id": selection_id},
                result_snapshot={"resolved_model": model, "resolved_provider": provider},
            )
            conn.execute(
                "UPDATE features SET revision = revision + 1, updated_at = ? WHERE feature_id = ?",
                (now, feature_id),
            )
            return rec

    def record_dispatch_routing(
        self,
        feature_id: str,
        milestone_id: str,
        routing: dict[str, Any],
        *,
        run_id: str,
        lease_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        """Journal the routing record of a dispatched run (the adapter's ``routing`` field)."""
        with self._connect() as conn:
            feat = self._require_feature_row(conn, feature_id)
            self._append_journal(
                conn,
                feature_id=feature_id,
                milestone_id=milestone_id,
                event_type="MODEL_DISPATCH_ROUTED",  # g0:allow:secrets journal event name, not a credential
                actor_role="controller",
                run_id=run_id,
                lease_id=lease_id,
                expected_revision=feat["revision"],
                new_revision=feat["revision"] + 1,
                source_head_sha=feat["head_sha"],
                contract_hash=feat["contract_sha256"],
                evidence_ids=[],
                idempotency_key=idempotency_key or f"dispatch-route-{run_id}",
                payload_for_idempotency={"routing": routing, "run_id": run_id},
                details={"routing": routing},
                result_snapshot={
                    "resolved_provider": routing.get("resolved_provider"),
                    "resolved_model": routing.get("resolved_model"),
                },
            )
            conn.execute(
                "UPDATE features SET revision = revision + 1, updated_at = ? WHERE feature_id = ?",
                (_now_iso(), feature_id),
            )
            return dict(routing)

    def record_telemetry(
        self,
        feature_id: str,
        *,
        dedup_key: str,
        milestone_id: str | None = None,
        model: str = "gpt-6-luna",
        provider: str = "openai-codex",
        calls: int = 1,
        prompt_tokens: int = 0,
        completion_tokens: int = 0,
        total_tokens: int | None = None,
        wall_time_seconds: float = 0.0,
        known_cost_dollars: float | None = None,
        retries_administrative: int = 0,
        retries_substantive: int = 0,
        human_interventions: int = 0,
        first_pass_verified: bool | None = None,
        first_pass_qa: bool | None = None,
        escaped_defects: int = 0,
        landed_outcome: bool = False,
    ) -> dict[str, Any]:
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM telemetry_events WHERE dedup_key = ?",
                (dedup_key,),
            ).fetchone()
            if existing is not None:
                row_dict = dict(existing)
                row_dict["deduplicated"] = True
                return row_dict

            tot_tokens = total_tokens if total_tokens is not None else (prompt_tokens + completion_tokens)
            cost_str = f"{known_cost_dollars:.4f}" if known_cost_dollars is not None else "NOT_MEASURED"
            event_id = f"telem-{uuid.uuid4().hex[:12]}"
            now = _now_iso()

            fp_ver = 1 if first_pass_verified is True else (0 if first_pass_verified is False else None)
            fp_qa = 1 if first_pass_qa is True else (0 if first_pass_qa is False else None)

            conn.execute(
                """
                INSERT INTO telemetry_events (
                    event_id, feature_id, milestone_id, model, provider,
                    calls, prompt_tokens, completion_tokens, total_tokens,
                    wall_time_seconds, cost, retries_administrative,
                    retries_substantive, human_interventions, first_pass_verified,
                    first_pass_qa, escaped_defects, landed_outcome, dedup_key, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    event_id,
                    feature_id,
                    milestone_id,
                    model,
                    provider,
                    calls,
                    prompt_tokens,
                    completion_tokens,
                    tot_tokens,
                    wall_time_seconds,
                    cost_str,
                    retries_administrative,
                    retries_substantive,
                    human_interventions,
                    fp_ver,
                    fp_qa,
                    escaped_defects,
                    1 if landed_outcome else 0,
                    dedup_key,
                    now,
                ),
            )

            rec = {
                "event_id": event_id,
                "feature_id": feature_id,
                "milestone_id": milestone_id,
                "model": model,
                "provider": provider,
                "calls": calls,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": tot_tokens,
                "wall_time_seconds": wall_time_seconds,
                "cost": cost_str,
                "retries_administrative": retries_administrative,
                "retries_substantive": retries_substantive,
                "human_interventions": human_interventions,
                "first_pass_verified": first_pass_verified,
                "first_pass_qa": first_pass_qa,
                "escaped_defects": escaped_defects,
                "landed_outcome": landed_outcome,
                "dedup_key": dedup_key,
                "deduplicated": False,
                "created_at": now,
            }
            return rec

    def get_telemetry(self, feature_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM telemetry_events WHERE feature_id = ?",
                (feature_id,),
            ).fetchall()
            if not rows:
                return {
                    "feature_id": feature_id,
                    "events_count": 0,
                    "totals": {
                        "calls": 0,
                        "prompt_tokens": 0,
                        "completion_tokens": 0,
                        "total_tokens": 0,
                        "wall_time_seconds": 0.0,
                        "cost": "NOT_MEASURED",
                        "retries": {"administrative": 0, "substantive": 0, "total": 0},
                        "human_interventions": 0,
                        "escaped_defects": 0,
                    },
                    "quality": {
                        "first_pass_milestone_rate": 1.0,
                        "first_pass_qa_approved": False,
                        "verified_landed_outcome": False,
                    },
                    "by_model": {},
                }

            tot_calls = sum(r["calls"] for r in rows)
            tot_pt = sum(r["prompt_tokens"] for r in rows)
            tot_ct = sum(r["completion_tokens"] for r in rows)
            tot_tokens = sum(r["total_tokens"] for r in rows)
            tot_wall = sum(r["wall_time_seconds"] for r in rows)
            ret_admin = sum(r["retries_administrative"] for r in rows)
            ret_sub = sum(r["retries_substantive"] for r in rows)
            tot_hi = sum(r["human_interventions"] for r in rows)
            tot_esc = sum(r["escaped_defects"] for r in rows)
            landed = any(bool(r["landed_outcome"]) for r in rows)

            costs = [r["cost"] for r in rows]
            if all(c != "NOT_MEASURED" for c in costs) and costs:
                cost_summary = f"{sum(float(c) for c in costs):.4f}"
            else:
                cost_summary = "NOT_MEASURED"

            ver_rows = [r["first_pass_verified"] for r in rows if r["first_pass_verified"] is not None]
            fp_rate = (sum(1 for v in ver_rows if v == 1) / len(ver_rows)) if ver_rows else 1.0
            fp_qa = any(r["first_pass_qa"] == 1 for r in rows)

            by_model: dict[str, Any] = {}
            for r in rows:
                key = f"{r['provider']}/{r['model']}"
                if key not in by_model:
                    by_model[key] = {
                        "provider": r["provider"],
                        "model": r["model"],
                        "calls": 0,
                        "total_tokens": 0,
                        "wall_time_seconds": 0.0,
                        "cost": "NOT_MEASURED",
                    }
                by_model[key]["calls"] += r["calls"]
                by_model[key]["total_tokens"] += r["total_tokens"]
                by_model[key]["wall_time_seconds"] += r["wall_time_seconds"]

            return {
                "feature_id": feature_id,
                "events_count": len(rows),
                "totals": {
                    "calls": tot_calls,
                    "prompt_tokens": tot_pt,
                    "completion_tokens": tot_ct,
                    "total_tokens": tot_tokens,
                    "wall_time_seconds": tot_wall,
                    "cost": cost_summary,
                    "retries": {
                        "administrative": ret_admin,
                        "substantive": ret_sub,
                        "total": ret_admin + ret_sub,
                    },
                    "human_interventions": tot_hi,
                    "escaped_defects": tot_esc,
                },
                "quality": {
                    "first_pass_milestone_rate": fp_rate,
                    "first_pass_qa_approved": fp_qa,
                    "verified_landed_outcome": landed,
                },
                "by_model": by_model,
            }

    def check_quota_ceilings(
        self,
        feature_id: str,
        milestone_id: str,
        *,
        ceilings: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        limits = ceilings or {
            "max_tokens": 500_000,
            "max_calls": 30,
            "max_wall_time_seconds": 1800.0,
        }
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM telemetry_events WHERE feature_id = ? AND (milestone_id = ? OR milestone_id IS NULL)",
                (feature_id, milestone_id),
            ).fetchall()
            tot_tokens = sum(r["total_tokens"] for r in rows)
            tot_calls = sum(r["calls"] for r in rows)
            tot_wall = sum(r["wall_time_seconds"] for r in rows)

            exceeded_metric = None
            observed_val: float | int = 0
            limit_val: float | int = 0
            if "max_tokens" in limits and tot_tokens >= limits["max_tokens"]:
                exceeded_metric = "tokens"
                observed_val = tot_tokens
                limit_val = limits["max_tokens"]
            elif "max_calls" in limits and tot_calls >= limits["max_calls"]:
                exceeded_metric = "calls"
                observed_val = tot_calls
                limit_val = limits["max_calls"]
            elif "max_wall_time_seconds" in limits and tot_wall >= limits["max_wall_time_seconds"]:
                exceeded_metric = "wall_time_seconds"
                observed_val = tot_wall
                limit_val = limits["max_wall_time_seconds"]

            if exceeded_metric:
                return {
                    "exceeded": True,
                    "metric": exceeded_metric,
                    "observed": observed_val,
                    "ceiling": limit_val,
                    "action": "CHECKPOINT_DECISION",
                    "completion_allowed": False,
                    "reason": f"Quota ceiling exceeded on {exceeded_metric}: {observed_val} >= {limit_val}; yields checkpoint/decision, never completion",
                }
            return {
                "exceeded": False,
                "action": "CONTINUE",
                "completion_allowed": True,
                "observed": {
                    "tokens": tot_tokens,
                    "calls": tot_calls,
                    "wall_time_seconds": tot_wall,
                },
                "limits": limits,
            }

    def evaluate_escalation(
        self,
        feature_id: str,
        milestone_id: str,
        *,
        trigger_event: str,
        details: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        non_substantive = {
            "CI_WAIT",
            "CI_PENDING",
            "QUOTA_TIMING",
            "RATE_LIMIT",
            "SCHEMA_ERROR",
            "METADATA_ERROR",
            "INFRA_OUTAGE",
            "PORT_CONFLICT",
        }
        if trigger_event in non_substantive:
            return {
                "escalated": False,
                "trigger_event": trigger_event,
                "category": "ADMINISTRATIVE_WAIT",
                "reason": f"Non-substantive trigger {trigger_event} does not trigger failure escalation",
            }

        substantive = {
            "SUBSTANTIVE_QA_DEFECT_REPEAT",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
            "SUBSTANTIVE_VERIFICATION_FAILURE_REPEAT",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
            "CONTEXT_INABILITY",
            "CROSS_LAYER_ARCHITECTURE_FAILURE",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
        }
        if trigger_event in substantive:
            with self._connect() as conn:
                last_sel = conn.execute(
                    "SELECT * FROM model_selections WHERE feature_id = ? AND milestone_id = ? ORDER BY created_at DESC LIMIT 1",
                    (feature_id, milestone_id),
                ).fetchone()
                current_tier = last_sel["requested_tier"] if last_sel else "standard"
                tier_order = ["economy", "standard", "strong"]
                idx = tier_order.index(current_tier) if current_tier in tier_order else 1
                new_tier = tier_order[min(idx + 1, len(tier_order) - 1)]
                new_model = DEFAULT_CODEX_ALLOWLIST["tier_defaults"].get(new_tier, "gpt-6.1-sol")
                new_provider = DEFAULT_CODEX_ALLOWLIST["provider"]

                return {
                    "escalated": True,
                    "trigger_event": trigger_event,
                    "old_tier": current_tier,
                    "new_tier": new_tier,
                    "resolved_model": new_model,
                    "resolved_provider": new_provider,
                    "reason": f"Escalated to {new_tier} on substantive defect repeat ({trigger_event})",
                }

        return {
            "escalated": False,
            "trigger_event": trigger_event,
            "reason": f"Unrecognized trigger {trigger_event}",
        }

    def evaluate_demotion(
        self,
        feature_id: str,
        milestone_id: str,
        *,
        requested_tier: str,
        owner_approved: bool = False,
        historical_runs_data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not owner_approved:
            raise ControllerError(
                "demotion_refused",
                "$.owner_approved",
                "true",
                "false",
                category="POLICY_REFUSAL",
                retryable=False,
                required_action="demotion requires explicit owner approval",
            )
        data = historical_runs_data or {}
        first_pass_rate = data.get("first_pass_rate", 0.0)
        runs_count = data.get("runs_count", 0)
        if first_pass_rate < 0.90 or runs_count < 3:
            raise ControllerError(
                "demotion_refused",
                "$.first_pass_rate",
                ">=0.90 across >=3 runs",
                f"rate={first_pass_rate}, runs={runs_count}",
                category="POLICY_REFUSAL",
                retryable=False,
                required_action="demotion requires measured data supporting reliable simple task",
            )
        return {
            "demotion_approved": True,
            "new_tier": requested_tier,
            "resolved_model": DEFAULT_CODEX_ALLOWLIST["tier_defaults"].get(requested_tier, "gpt-6-luna"),
            "resolved_provider": DEFAULT_CODEX_ALLOWLIST["provider"],
        }


_REFUSAL_LOG = logging.getLogger(__name__)
_REFUSAL_CALL_DEPTH = threading.local()
_REFUSAL_ACTOR_PARAMS = ("actor_role", "reviewer_role", "reviewer", "approver", "decider", "verifier", "recorded_by")


def _refusal_call_context(signature: inspect.Signature, args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, str | None]:
    """feature_id, milestone_id and actor from a call's arguments; never any other value."""
    try:
        bound = signature.bind(*args, **kwargs).arguments
    except TypeError:
        return {"feature_id": None, "milestone_id": None, "actor": None}

    def text(name: str) -> str | None:
        value = bound.get(name)
        return value[:200] if isinstance(value, str) and value else None

    actor = next((found for found in (text(n) for n in _REFUSAL_ACTOR_PARAMS) if found), None)
    return {"feature_id": text("feature_id"), "milestone_id": text("milestone_id"), "actor": actor}


def _journal_refusal(controller: "Controller", method: str, exc: ControllerError, context: dict[str, str | None]) -> None:
    """Record one refusal in the ``refusals`` side table, in its own short transaction.

    Runs after the method's transaction rolled back. It stores the code, path, category,
    retryable flag, method name, feature, milestone and actor, never ``provided`` or any
    payload value. A failure here is logged and swallowed so the original error survives.
    """
    try:
        with controller._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT INTO refusals (occurred_at, code, field_path, category, retryable, method,"
                    " feature_id, milestone_id, actor) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (_now_iso(), exc.code, exc.field_path, exc.category, int(exc.retryable), method,
                     context["feature_id"], context["milestone_id"], context["actor"]))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
    except Exception:
        _REFUSAL_LOG.warning("could not journal refusal %s from %s", exc.code, method, exc_info=True)


def _with_refusal_journal(func: Callable[..., Any]) -> Callable[..., Any]:
    signature = inspect.signature(func)

    @functools.wraps(func)
    def wrapper(self: "Controller", *args: Any, **kwargs: Any) -> Any:
        depth = getattr(_REFUSAL_CALL_DEPTH, "value", 0)
        _REFUSAL_CALL_DEPTH.value = depth + 1
        try:
            return func(self, *args, **kwargs)
        except ControllerError as exc:
            if depth == 0:  # only the outermost public call records, so nested calls count once
                _journal_refusal(self, func.__name__, exc, _refusal_call_context(signature, (self, *args), kwargs))
            raise
        finally:
            _REFUSAL_CALL_DEPTH.value = depth

    return wrapper


for _name, _member in list(vars(Controller).items()):
    if not _name.startswith("_") and inspect.isfunction(_member):
        setattr(Controller, _name, _with_refusal_journal(_member))
del _name, _member


def controller_cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `hpipe controller <subcommand>`."""
    import argparse
    import sys
    import yaml

    parser = argparse.ArgumentParser(prog="hpipe controller")
    parser.add_argument(
        "--db",
        type=Path,
        default=Path(".hermes/artifacts/pipeline-v2/controller.db"),
        help="path to controller SQLite database",
    )
    parser.add_argument("--repo", type=Path, default=Path("."), help="pipeline root path")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_init = sub.add_parser("create-feature", help="create a new feature record")
    p_init.add_argument("--feature", required=True)
    p_init.add_argument("--repository", required=True)
    p_init.add_argument("--worktree", required=True)
    p_init.add_argument("--branch", required=True)
    p_init.add_argument("--base-sha", required=True)
    p_init.add_argument("--idempotency-key", required=True)

    p_deps = sub.add_parser("set-dependencies", help="set draft feature dependencies (omit --depends-on to clear)")
    p_deps.add_argument("--feature", required=True)
    p_deps.add_argument("--depends-on", action="append", default=[])
    p_deps.add_argument("--expected-revision", type=int, required=True)
    p_deps.add_argument("--idempotency-key", required=True)

    p_app = sub.add_parser("approve-contract", help="validate and approve a feature contract")
    p_app.add_argument("--feature", required=True)
    p_app.add_argument("--contract-file", type=Path, required=True)
    p_app.add_argument("--expected-revision", type=int, required=True)
    p_app.add_argument("--approver", default="planner")
    p_app.add_argument("--idempotency-key", required=True)

    p_sv = sub.add_parser("record-spec-verification", help="record an independent spec-verification verdict (name is not authenticated)")
    p_sv.add_argument("--feature", required=True)
    p_sv.add_argument("--verifier", required=True)
    p_sv.add_argument("--planner", required=True)
    p_sv.add_argument("--contract-hash", required=True)
    p_sv.add_argument("--verdict", required=True, choices=list(spec_verification.VERDICTS))
    p_sv.add_argument("--finding", action="append", dest="findings", default=[])

    p_status = sub.add_parser("status", help="get current feature state and journal replay check")
    p_status.add_argument("--feature", required=True)

    p_pds = sub.add_parser("product-direction-status", help="read-only product-direction checkpoint state")
    p_pds.add_argument("--feature", required=True)
    p_pds.add_argument("--json", action="store_true", help="print JSON instead of text")

    p_pda = sub.add_parser("approve-product-direction",
                           help="record a product-direction approval (name is not authenticated)")
    p_pda.add_argument("--feature", required=True)
    p_pda.add_argument("--approver", required=True)
    p_pda.add_argument("--requester", required=True)
    p_pda.add_argument("--artifact-hash", required=True)

    p_sched = sub.add_parser("schedule", help="schedule earliest ready milestone")
    p_sched.add_argument("--feature", required=True)
    p_sched.add_argument("--expected-revision", type=int, required=True)
    p_sched.add_argument("--idempotency-key", required=True)

    p_lease = sub.add_parser("acquire-lease", help="acquire exclusive canonical worktree lease")
    p_lease.add_argument("--feature", required=True)
    p_lease.add_argument("--milestone", required=True)
    p_lease.add_argument("--worker", required=True)
    p_lease.add_argument("--run-id", required=True)
    p_lease.add_argument("--expected-revision", type=int, required=True)
    p_lease.add_argument("--ttl", type=int, default=1800)
    p_lease.add_argument("--idempotency-key", required=True)

    p_exp = sub.add_parser("expire-leases", help="expire leases past TTL")
    p_exp.add_argument("--now-epoch", type=float, default=None)

    p_pkg = sub.add_parser("session-package", help="build pinned session package for a milestone")
    p_pkg.add_argument("--feature", required=True)
    p_pkg.add_argument("--milestone", required=True)

    p_reqv = sub.add_parser("request-verification", help="worker requests milestone verification")
    p_reqv.add_argument("--feature", required=True)
    p_reqv.add_argument("--milestone", required=True)
    p_reqv.add_argument("--lease-id", required=True)
    p_reqv.add_argument("--head-sha", required=True)
    p_reqv.add_argument("--summary", required=True)
    p_reqv.add_argument("--expected-revision", type=int, required=True)
    p_reqv.add_argument("--idempotency-key", required=True)

    p_ver = sub.add_parser("verify-milestone", help="independently execute and verify milestone")
    p_ver.add_argument("--feature", required=True)
    p_ver.add_argument("--milestone", required=True)
    p_ver.add_argument("--layer", required=True)
    p_ver.add_argument("--environment", required=True)
    p_ver.add_argument("--case-id", action="append", dest="case_ids", required=True)
    p_ver.add_argument("--expected-revision", type=int, required=True)
    p_ver.add_argument("--idempotency-key", required=True)
    p_ver.add_argument("command_argv", nargs=argparse.REMAINDER)

    p_rec = sub.add_parser("recover-worker", help="recover interrupted worker and preserve dirty work")
    p_rec.add_argument("--feature", required=True)
    p_rec.add_argument("--milestone", required=True)
    p_rec.add_argument("--lease-id", required=True)
    p_rec.add_argument("--outcome", required=True)
    p_rec.add_argument("--expected-revision", type=int, required=True)
    p_rec.add_argument("--idempotency-key", required=True)

    p_qa = sub.add_parser("request-qa", help="check pre-QA admission eligibility")
    p_qa.add_argument("--feature", required=True)
    p_qa.add_argument("--head-sha", required=True)
    p_qa.add_argument("--pr", type=int, default=None)
    p_qa.add_argument("--ci-state", default=None)
    p_qa.add_argument("--artifacts-json", default=None)
    p_qa.add_argument("--expected-revision", type=int, required=True)
    p_qa.add_argument("--idempotency-key", required=True)

    p_mut = sub.add_parser("invalidate-mutation", help="invalidate evidence after source or contract mutation")
    p_mut.add_argument("--feature", required=True)
    p_mut.add_argument("--head-sha", required=True)
    p_mut.add_argument("--contract-sha256", default=None)
    p_mut.add_argument("--expected-revision", type=int, required=True)
    p_mut.add_argument("--idempotency-key", required=True)

    p_res = sub.add_parser("register-resource", help="register owned resource on active lease")
    p_res.add_argument("--feature", required=True)
    p_res.add_argument("--milestone", required=True)
    p_res.add_argument("--lease-id", required=True)
    p_res.add_argument("--resource-type", required=True)
    p_res.add_argument("--resource-id", required=True)

    p_bcheck = sub.add_parser("check-boundary", help="validate required vs observed testing boundary")
    p_bcheck.add_argument("--required", required=True)
    p_bcheck.add_argument("--observed", required=True)

    p_dbcheck = sub.add_parser("check-db-target", help="validate safe disposable database target")
    p_dbcheck.add_argument("--target", required=True)

    p_pci = sub.add_parser("process-ci", help="process CI notification")
    p_pci.add_argument("--feature", required=True)
    p_pci.add_argument("--head-sha", required=True)
    p_pci.add_argument("--ci-state", required=True)
    p_pci.add_argument("--expected-revision", type=int, default=None)
    p_pci.add_argument("--idempotency-key", required=True)

    p_obs = sub.add_parser(
        "observe-ci",
        help="run the ci_verdict observer for the feature's exact head and admit CI SUCCESS "
             "with an in-process credential (Linux only; process-ci SUCCESS is refused)")
    p_obs.add_argument("--feature", required=True)
    p_obs.add_argument("--pr", type=int, required=True)

    p_rrev = sub.add_parser("record-review", help="record review verdict")
    p_rrev.add_argument("--feature", required=True)
    p_rrev.add_argument("--head-sha", required=True)
    p_rrev.add_argument("--verdict", required=True)
    p_rrev.add_argument("--reviewer", required=True)
    p_rrev.add_argument("--reviewer-role", default="independent_reviewer")
    p_rrev.add_argument("--author", default=None)
    p_rrev.add_argument("--defects-json", default=None)
    p_rrev.add_argument("--visual-json", default=None)
    p_rrev.add_argument("--review-url", default=None)
    p_rrev.add_argument("--expected-revision", type=int, default=None)
    p_rrev.add_argument("--idempotency-key", required=True)

    p_rrep = sub.add_parser("record-repair", help="record repair on cited defects")
    p_rrep.add_argument("--feature", required=True)
    p_rrep.add_argument("--old-head-sha", required=True)
    p_rrep.add_argument("--new-head-sha", required=True)
    p_rrep.add_argument("--repair-diff", required=True)
    p_rrep.add_argument("--affected-path", action="append", dest="affected_paths", required=True)
    p_rrep.add_argument("--cited-defect", action="append", dest="cited_defects", required=True)
    p_rrep.add_argument("--defects-json", default=None, help="structured findings (list) for this repair")
    p_rrep.add_argument("--expected-revision", type=int, default=None)
    p_rrep.add_argument("--idempotency-key", required=True)

    p_rtar = sub.add_parser("verify-targeted", help="record targeted verification")
    p_rtar.add_argument("--feature", required=True)
    p_rtar.add_argument("--head-sha", required=True)
    p_rtar.add_argument("--reviewer", required=True)
    p_rtar.add_argument("--original-reviewer", default=None, help="deprecated; ignored as authority")
    p_rtar.add_argument("--passed", action="store_true", default=False)
    p_rtar.add_argument("--metadata-json", default=None)
    p_rtar.add_argument("--expected-revision", type=int, default=None)
    p_rtar.add_argument("--idempotency-key", required=True)

    p_eval = sub.add_parser("evaluate-release", help="evaluate release eligibility")
    p_eval.add_argument("--feature", required=True)
    p_eval.add_argument("--expected-head-sha", required=True)
    p_eval.add_argument("--pr-json", default=None)

    p_srel = sub.add_parser("submit-release", help="refused with release_disabled until an authenticated release boundary exists")
    p_srel.add_argument("--feature", required=True)
    p_srel.add_argument("--expected-head-sha", required=True)
    p_srel.add_argument("--expected-revision", type=int, default=None)
    p_srel.add_argument("--idempotency-key", required=True)

    p_land = sub.add_parser("verify-landing", help="verify landing on target branch")
    p_land.add_argument("--feature", required=True)
    p_land.add_argument("--landing-sha", required=True)
    p_land.add_argument("--target-branch", default="main")
    p_land.add_argument("--expected-present", action="append", dest="expected_files_present", default=None)
    p_land.add_argument("--expected-deleted", action="append", dest="expected_files_deleted", default=None)
    p_land.add_argument("--expected-revision", type=int, default=None)
    p_land.add_argument("--idempotency-key", required=True)

    p_route = sub.add_parser("route-milestone", help="resolve authorized model routing for milestone")
    p_route.add_argument("--feature", required=True)
    p_route.add_argument("--milestone", required=True)
    p_route.add_argument("--risk-json", default=None)
    p_route.add_argument("--tier", default=None)
    p_route.add_argument("--model", default=None)
    p_route.add_argument("--provider", default=None)
    p_route.add_argument("--surfaces-json", default=None)
    p_route.add_argument("--override-json", default=None)
    p_route.add_argument("--rationale", default=None)
    p_route.add_argument("--idempotency-key", default=None)

    p_trec = sub.add_parser("record-telemetry", help="record telemetry event")
    p_trec.add_argument("--feature", required=True)
    p_trec.add_argument("--milestone", default=None)
    p_trec.add_argument("--model", default="gpt-6-luna")
    p_trec.add_argument("--provider", default="openai-codex")
    p_trec.add_argument("--calls", type=int, default=1)
    p_trec.add_argument("--prompt-tokens", type=int, default=0)
    p_trec.add_argument("--completion-tokens", type=int, default=0)
    p_trec.add_argument("--total-tokens", type=int, default=None)
    p_trec.add_argument("--wall-time", type=float, default=0.0)
    p_trec.add_argument("--cost", type=float, default=None)
    p_trec.add_argument("--retries-admin", type=int, default=0)
    p_trec.add_argument("--retries-sub", type=int, default=0)
    p_trec.add_argument("--human-interventions", type=int, default=0)
    p_trec.add_argument("--first-pass-verified", action="store_true", default=None)
    p_trec.add_argument("--first-pass-qa", action="store_true", default=None)
    p_trec.add_argument("--escaped-defects", type=int, default=0)
    p_trec.add_argument("--landed-outcome", action="store_true", default=False)
    p_trec.add_argument("--dedup-key", required=True)

    p_telem = sub.add_parser("telemetry", help="get aggregated telemetry")
    p_telem.add_argument("--feature", required=True)

    p_eesc = sub.add_parser("evaluate-escalation", help="evaluate model escalation on trigger event")
    p_eesc.add_argument("--feature", required=True)
    p_eesc.add_argument("--milestone", required=True)
    p_eesc.add_argument("--trigger-event", required=True)
    p_eesc.add_argument("--details-json", default=None)

    p_ceil = sub.add_parser("check-ceilings", help="check quota/time/token ceilings for milestone")
    p_ceil.add_argument("--feature", required=True)
    p_ceil.add_argument("--milestone", required=True)
    p_ceil.add_argument("--ceilings-json", default=None)

    args = parser.parse_args(argv)
    ctrl = Controller(args.db, root=args.repo)
    try:
        if args.subcommand == "create-feature":
            out = ctrl.create_feature(
                args.feature,
                repository=args.repository,
                worktree_path=args.worktree,
                branch=args.branch,
                base_sha=args.base_sha,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "set-dependencies":
            out = ctrl.set_feature_dependencies(args.feature, dependencies=args.depends_on,
                                                expected_revision=args.expected_revision,
                                                idempotency_key=args.idempotency_key)
        elif args.subcommand == "record-spec-verification":
            out = ctrl.record_spec_verification(args.feature, verifier=args.verifier, planner=args.planner,
                                                contract_hash=args.contract_hash, verdict=args.verdict, findings=args.findings)
        elif args.subcommand == "approve-contract":
            contract_data = yaml.safe_load(args.contract_file.read_text(encoding="utf-8"))
            out = ctrl.approve_contract(
                args.feature,
                contract=contract_data,
                expected_revision=args.expected_revision,
                approver=args.approver,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "status":
            out = ctrl.get_feature(args.feature)
            out["journal_replay_verified"] = ctrl.verify_journal_replay(args.feature)
            out["product_direction"] = ctrl.get_product_direction(args.feature)
        elif args.subcommand == "product-direction-status":
            pd = ctrl.get_product_direction(args.feature)
            if not args.json:
                print(format_product_direction(pd))
                return 0
            out = pd
        elif args.subcommand == "approve-product-direction":
            out = ctrl.approve_product_direction(args.feature, approver=args.approver, requester=args.requester,
                                                 artifact_hash=args.artifact_hash)
        elif args.subcommand == "schedule":
            out = ctrl.schedule_next_milestone(
                args.feature,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "acquire-lease":
            out = ctrl.acquire_lease(
                args.feature,
                args.milestone,
                worker_id=args.worker,
                run_id=args.run_id,
                expected_revision=args.expected_revision,
                ttl_seconds=args.ttl,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "expire-leases":
            out = {"expired_leases": ctrl.expire_leases(now_epoch=args.now_epoch)}
        elif args.subcommand == "session-package":
            out = ctrl.build_session_package(args.feature, args.milestone)
        elif args.subcommand == "request-verification":
            out = ctrl.request_milestone_verification(
                args.feature,
                args.milestone,
                lease_id=args.lease_id,
                head_sha=args.head_sha,
                summary=args.summary,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "verify-milestone":
            cmd = list(args.command_argv)
            if cmd and cmd[0] == "--":
                cmd = cmd[1:]
            out = ctrl.run_independent_milestone_verification(
                args.feature,
                args.milestone,
                command_argv=cmd,
                case_ids=args.case_ids,
                layer=args.layer,
                environment=args.environment,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "recover-worker":
            out = ctrl.recover_interrupted_worker(
                args.feature,
                args.milestone,
                lease_id=args.lease_id,
                outcome=args.outcome,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "request-qa":
            arts = json.loads(args.artifacts_json) if args.artifacts_json else None
            out = ctrl.request_final_qa(
                args.feature,
                head_sha=args.head_sha,
                pr_number=args.pr,
                ci_state=args.ci_state,
                artifacts=arts,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "invalidate-mutation":
            out = ctrl.detect_source_or_contract_mutation(
                args.feature,
                current_head_sha=args.head_sha,
                current_contract_sha256=args.contract_sha256,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "register-resource":
            out = ctrl.register_owned_resource(
                args.feature,
                args.milestone,
                lease_id=args.lease_id,
                resource_type=args.resource_type,
                resource_id=args.resource_id,
            )
        elif args.subcommand == "check-boundary":
            boundary_map = {
                "integration": "integration",
                "unit": "unit",
                "PostgreSQL RLS": "postgresql-rls",
                "mocked database": "mock-db",
                "real-served browser E2E": "real-served-browser",
                "frontend preview": "frontend-preview",
                "live external OAuth": "live-oauth",
                "synthetic session": "synthetic-session",
            }
            req = str(boundary_map.get(args.required, args.required) or "")
            obs = str(boundary_map.get(args.observed, args.observed) or "")
            try:
                require_boundary(req, obs)
            except ContractError as exc:
                raise ControllerError(
                    exc.code,
                    exc.field_path,
                    exc.expected_schema,
                    obs,
                    category="ACCEPTANCE_GAP",
                    retryable=False,
                    required_action="supply evidence from the required real testing boundary",
                ) from exc
            out = {"ok": True, "required": req, "observed": obs}
        elif args.subcommand == "check-db-target":
            out = {"ok": True, "database": validate_safe_db_target(args.target)}
        elif args.subcommand == "observe-ci":
            out = ctrl.observe_ci(args.feature, pr_number=args.pr)
        elif args.subcommand == "process-ci":
            out = ctrl.process_ci_notification(
                args.feature,
                head_sha=args.head_sha,
                ci_state=args.ci_state,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "record-review":
            defects = json.loads(args.defects_json) if args.defects_json else None
            visual = json.loads(args.visual_json) if args.visual_json else None
            out = ctrl.record_review_verdict(
                args.feature,
                head_sha=args.head_sha,
                verdict=args.verdict,
                reviewer=args.reviewer,
                reviewer_role=args.reviewer_role,
                author=args.author,
                defects=defects,
                visual_evidence=visual,
                review_url=args.review_url,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "record-repair":
            out = ctrl.record_repair(
                args.feature,
                old_head_sha=args.old_head_sha,
                new_head_sha=args.new_head_sha,
                repair_diff=args.repair_diff,
                affected_paths=args.affected_paths,
                cited_defects=args.cited_defects,
                defects=json.loads(args.defects_json) if args.defects_json else None,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "verify-targeted":
            meta = json.loads(args.metadata_json) if args.metadata_json else None
            out = ctrl.record_targeted_verification(
                args.feature,
                head_sha=args.head_sha,
                reviewer=args.reviewer,
                original_reviewer=args.original_reviewer,
                passed=args.passed,
                metadata=meta,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "evaluate-release":
            pr_snap = json.loads(args.pr_json) if args.pr_json else None
            out = ctrl.evaluate_release(
                args.feature,
                expected_head_sha=args.expected_head_sha,
                pr_snapshot=pr_snap,
            )
        elif args.subcommand == "submit-release":
            out = ctrl.submit_release(
                args.feature,
                expected_head_sha=args.expected_head_sha,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "verify-landing":
            out = ctrl.verify_landing(
                args.feature,
                landing_sha=args.landing_sha,
                target_branch=args.target_branch,
                expected_files_present=args.expected_files_present,
                expected_files_deleted=args.expected_files_deleted,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "route-milestone":
            risk = json.loads(args.risk_json) if args.risk_json else None
            surfaces = json.loads(args.surfaces_json) if args.surfaces_json else None
            user_override = json.loads(args.override_json) if args.override_json else None
            out = ctrl.resolve_milestone_routing(
                args.feature,
                args.milestone,
                risk_scores=risk,
                requested_tier=args.tier,
                requested_model=args.model,
                requested_provider=args.provider,
                surfaces=surfaces,
                user_override=user_override,
                rationale=args.rationale,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "record-telemetry":
            out = ctrl.record_telemetry(
                args.feature,
                milestone_id=args.milestone,
                model=args.model,
                provider=args.provider,
                calls=args.calls,
                prompt_tokens=args.prompt_tokens,
                completion_tokens=args.completion_tokens,
                total_tokens=args.total_tokens,
                wall_time_seconds=args.wall_time,
                known_cost_dollars=args.cost,
                retries_administrative=args.retries_admin,
                retries_substantive=args.retries_sub,
                human_interventions=args.human_interventions,
                first_pass_verified=args.first_pass_verified,
                first_pass_qa=args.first_pass_qa,
                escaped_defects=args.escaped_defects,
                landed_outcome=args.landed_outcome,
                dedup_key=args.dedup_key,
            )
        elif args.subcommand == "telemetry":
            out = ctrl.get_telemetry(args.feature)
        elif args.subcommand == "evaluate-escalation":
            details = json.loads(args.details_json) if args.details_json else None
            out = ctrl.evaluate_escalation(
                args.feature,
                args.milestone,
                trigger_event=args.trigger_event,
                details=details,
            )
        elif args.subcommand == "check-ceilings":
            ceilings = json.loads(args.ceilings_json) if args.ceilings_json else None
            out = ctrl.check_quota_ceilings(
                args.feature,
                args.milestone,
                ceilings=ceilings,
            )
        else:
            return 2
        print(json.dumps(out, sort_keys=True))
        return 0
    except ControllerError as exc:
        print(json.dumps({"ok": False, "error": exc.to_dict()}, sort_keys=True), file=sys.stderr)
        return 1

