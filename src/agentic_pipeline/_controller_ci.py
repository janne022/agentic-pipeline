"""CI admission and CI observation methods of the Controller (#278).

A pure move out of the hub module ``agentic_pipeline.controller``; method bodies are unchanged and read no
name that tests patch on that module.
"""
from __future__ import annotations

import re
from typing import Any, Callable
import uuid

from . import ci_admission
from ._controller_base import CI_STATES, ControllerError, _now_iso


MAX_RECORDED_CHECKS = 100


def _recorded_checks(checks: Any) -> dict[str, Any]:
    """The check runs of a receipt as the journal keeps them: name, status and conclusion, bounded and redacted."""
    from .ci_verdict import _NAME_TOKEN

    rows = [{k: _NAME_TOKEN.sub("[redacted]", str(row[k]))[:200] for k in ("name", "status", "conclusion")
             if row.get(k) is not None} for row in checks if isinstance(row, dict)]
    return {"checks": rows[:MAX_RECORDED_CHECKS], "checks_total": len(rows)}


class _CIMixin:
    """CI admission, CI observation and CI notification methods."""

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
        is journaled and ignored as stale. An unrecorded receipt's redacted diagnostic and
        ``unrecognised_error`` flag are returned so the caller can tell a broken reader from pending CI."""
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
            from .ci_verdict import _safe_error

            found = receipt if isinstance(receipt, dict) else {}
            return {"admitted": False, "observed_state": state, "reason": "no_admissible_receipt",
                    "diagnostic": _safe_error(Exception(str(found.get("diagnostic") or ""))),
                    "unrecognised_error": found.get("unrecognised_error") is True}
        key = f"observe-ci:{feature_id}:{head}:{state}:{feature['revision']}"
        details: dict[str, Any] = {"observer_receipt_state": state}
        # #747: what the reviewer is shown. Only for the feature's head: an ignored stale-head notification keeps
        # its revision and therefore its key, so its payload must not change with the check runs.
        if head == feature["head_sha"] and isinstance(receipt.get("checks"), (list, tuple)):
            details |= _recorded_checks(receipt["checks"])
        if state == "failed":
            res = self.process_ci_notification(feature_id, head_sha=head, ci_state="FAILED", idempotency_key=key,
                                               details=details)
            return {"admitted": False, "observed_state": state, "result": res}
        if self.ci_admission_authority is None:
            self.ci_admission_authority = ci_admission.CIAdmissionAuthority()
        run_id = f"observe-{uuid.uuid4().hex}"
        res = self.process_ci_notification(
            feature_id, head_sha=head, ci_state="SUCCESS", idempotency_key=key,
            details=details, ci_receipt=receipt, ci_run_id=run_id,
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
