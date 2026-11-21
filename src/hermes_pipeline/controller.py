"""Pipeline 2.0 durable controller, milestone leases, DAG scheduling, and recovery.

Uses stdlib sqlite3 with an append-only event journal, materialized state,
optimistic revision compare-and-swap, idempotency payload binding, canonical
worktree writer leases, independent executor reproduction, and atomic outbox.
Model text and worker-supplied verified flags are never transition authorities.
"""
from __future__ import annotations

import functools
import inspect
import json
import logging
from pathlib import Path
import re
import sqlite3
import threading
from typing import Any, Callable
import uuid
import warnings

from . import spec_verification
from .acceptance_executor import verify_artifacts
from .acceptance_executor import freeze  # noqa: F401  (re-exported: tests patch freeze on this module; _FeaturesMixin reads it via _hub)
from .landing import verify_github_landing
from .mergeauth import SourceError
from .testing_contracts import (
    SHA,
    ContractError,
    require_boundary,
)


from ._controller_ci import _CIMixin
from ._controller_core import _CoreMixin
from ._controller_dispatch import _DispatchMixin
from ._controller_features import _FeaturesMixin
from ._controller_verification import _VerificationMixin
from ._controller_base import (  # noqa: F401  (re-exported: tests and callers import these from .controller)
    FEATURE_STATES,
    MILESTONE_STATES,
    QA_STATES,
    CI_STATES,
    ERROR_CATEGORIES,
    FEATURE_TRANSITIONS,
    MILESTONE_TRANSITIONS,
    QA_TRANSITIONS,
    CI_TRANSITIONS,
    can_transition_feature,
    can_transition_milestone,
    can_transition_qa,
    can_transition_ci,
    TrustedSupervisor,
    ProcessSupervisorAttestation,
    REQUEST_ACTOR_ROLES,
    _require_request_actor,
    _require_valid_findings,
    ControllerError,
    canonical_worktree_path,
    VERIFICATION_RESERVATION_TTL,
    _worktree_paths_overlap,
    validate_safe_db_target,
    validate_milestone_dag,
    validate_native_review_metadata,
    SCHEMA_SQL,
    PRODUCT_DIRECTION_FILES,
    product_direction_hash,
    _contract_requires_product_direction,
    product_direction_projection,
    format_product_direction,
    DEFAULT_CODEX_ALLOWLIST,
    evaluate_risk_rubric,
    read_observed_model_configuration,
    _now_iso,
    _is_supervised_metadata,
    _payload_digest,
    _require_current_review_receipt,
    _milestone_evidence_current,
    _traceability_reason,
    _invalidate_stale_milestones,
    _git_source_is_current,
    _generated_receipt_paths,
    _require_safe_receipt_path,
    _ClosingConnection,
)


class Controller(_CIMixin, _VerificationMixin, _DispatchMixin, _FeaturesMixin, _CoreMixin):
    """Transactional SQLite workflow controller for Pipeline 2.0."""

    def _require_outbox_supervision(self, feature_id: str) -> None:
        if self.supervisor is not None and self.supervisor.attests_supervised_dispatch(feature_id) is True:
            return
        raise ControllerError("outbox_supervision_unsupported", "$.executor_fn",
                              "supervised dispatch with durable reconciliation", None,
                              category="ACCEPTANCE_GAP", retryable=False,
                              required_action="pending actions cannot execute until supervised dispatch is supported")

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


for _cls in (_CoreMixin, _FeaturesMixin, _DispatchMixin, _VerificationMixin, _CIMixin, Controller):  # wrap each public method on the class that defines it
    for _name, _member in list(vars(_cls).items()):
        if not _name.startswith("_") and inspect.isfunction(_member):
            setattr(_cls, _name, _with_refusal_journal(_member))
del _cls, _name, _member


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

