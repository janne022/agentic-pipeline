"""QA, review, repair, targeted verification, release, landing, outbox and native-compatibility methods of the Controller (#278).

A pure move out of the hub module ``agentic_pipeline.controller``; method bodies are unchanged except where a
body reads a name that tests patch on ``agentic_pipeline.controller`` (``_milestone_evidence_current`` and
``verify_github_landing`` are read through a call-time hub import).
"""
from __future__ import annotations

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Callable, Iterator, Sequence
import uuid
import warnings

from ._controller_approvals import demanding_roots, require_signed_verdict, signature_binding
from ._controller_dispatch import _recorded_repair_defects, _require_repair_budget
from .acceptance_executor import verify_artifacts
from .manifest import DEFAULT_OWNER_PATHS
from .mergeauth import NotUnmerged, SourceError, unmerged_reads
from .mergeprovenance import _APPROVALS, _VERDICTS, ControllerReview, ProvenanceError, controller_receipt
from .testing_contracts import SHA
from ._controller_base import (
    CI_STATES,
    ControllerError,
    _now_iso,
    _payload_digest,
    _require_current_review_receipt,
    _require_request_actor,
    _require_valid_findings,
    _traceability_reason,
    read_repair_change,
    validate_claimed_repair_paths,
    validate_native_review_metadata,
)


#: #789: the owner's way out of an unresolved merge that did not happen.
_RESOLVE = ("`apipe controller resolve-unmerged --feature <feature> --expected-revision <n> "
            "--approver <owner-name> --idempotency-key <new-key>`")
_STAYS_MERGING = f"if it did not merge, run {_RESOLVE}; do not merge again before it succeeds"


def _release_manifest(root: Path) -> Any:
    """The manifest of ``root`` for a release setting; an unreadable or invalid one fails closed."""
    from .manifest import ManifestError, load_validate
    try:
        return load_validate(root / ".apipe" / "pipeline.yaml")
    except (ManifestError, OSError, UnicodeDecodeError) as exc:
        raise ControllerError("release_config_invalid", "$.release.enabled", "boolean in a valid pipeline manifest",
                              str(exc),
                              category="ACCEPTANCE_GAP", retryable=False,
                              required_action="fix .apipe/pipeline.yaml; release stays off until it validates") from exc


def _release_enabled(root: Path) -> bool:
    """Whether the repo turned the release boundary on (``release.enabled`` in ``.apipe/pipeline.yaml``, #277).

    Off unless the manifest says so."""
    return _release_manifest(root).release_enabled


@dataclass(frozen=True)
class AutoMerge:
    """Whether ``apipe run`` may submit the release of one feature itself (#829)."""

    on: bool
    why: str  # said at the start of a run
    base: str = ""  # the only branch such a merge goes into
    owner_paths: tuple[str, ...] = DEFAULT_OWNER_PATHS  # what such a merge leaves to the owner
    full_suite: str = ""  # the workflow that has to pass on the head first; empty: none
    target: str = ""  # the default branch a merge by hand is verified against (#855), also when merging is off


def auto_merge_policy(root: Path, repository: str, worktree: str) -> AutoMerge:
    """``release.auto_merge`` of the controller's ``root`` for a feature on ``repository`` in ``worktree``.

    Off unless everything is clear: the setting is on, the manifest that holds it names the feature's repository
    and a default branch, and ``root`` is neither the candidate worktree (nor inside it) nor a linked worktree,
    where the manifest could be a branch's own."""
    manifest = _release_manifest(root)
    path = root / ".apipe" / "pipeline.yaml"
    named = f"{manifest.owner}/{manifest.name}" if manifest.owner and manifest.name else ""
    covered = bool(named) and named.casefold() == str(repository).casefold()
    inside = not worktree or root.resolve().is_relative_to(Path(worktree).resolve())
    linked = (root / ".git").is_file()
    target = (manifest.default_branch or "") if covered and not inside and not linked else ""
    off = partial(AutoMerge, False, target=target)
    if not manifest.release_auto_merge:
        return off(f"release.auto_merge is not set in {path}")
    if not covered:
        return off(f"release.auto_merge in {path} covers the repository its repo: block names "
                   f"({named or 'none'}), not {repository}")
    if not manifest.default_branch:
        return off(f"{path} names no repo.default_branch to merge into")
    if inside:
        return off(f"the controller's root {root} is in the feature's worktree, whose setting does not count")
    if linked:
        return off(f"the controller's root {root} is a linked worktree, not a main checkout")
    return AutoMerge(True, f"release.auto_merge is set in {path}", manifest.default_branch,
                     tuple(manifest.release_owner_paths), manifest.release_full_suite, target)


#: #763: the further substantive reviews one contract of a feature can get because a new head replaced an approval.
MAX_REVIEWS_AFTER_APPROVAL = 2


def _require_replaced_approval(conn: sqlite3.Connection, feature: sqlite3.Row) -> None:
    """Refuse a further substantive review unless the journal shows that a new head replaced an approval (#763).

    The latest verdict must be an approval (an inconclusive review is not a verdict) of another head under the
    current contract, the feature not landed, and the bound not reached. Nothing here comes from the caller."""
    marks = ",".join("?" * len(_VERDICTS))
    verdicts = conn.execute(
        f"SELECT event_type, source_head_sha, contract_hash FROM journal_events WHERE feature_id = ? "
        f"AND event_type IN ({marks}) ORDER BY seq", (feature["feature_id"], *_VERDICTS)).fetchall()
    last = verdicts[-1] if verdicts else None
    reviews = sum(1 for v in verdicts if v["contract_hash"] == feature["contract_sha256"]
                  and v["event_type"] in ("REVIEW_APPROVED", "SUBSTANTIVE_DEFECT_RECORDED"))  # g0:allow:secrets public event enum, not a credential
    if last is None or last["event_type"] not in _APPROVALS:
        why = "the latest review verdict is not an approval"
    elif last["contract_hash"] != feature["contract_sha256"]:
        why = "the approval was recorded under another contract"
    elif last["source_head_sha"] == feature["head_sha"]:
        why = "this head already has its approval"
    elif feature["landing_verified"]:
        why = "the feature has landed"
    elif reviews > MAX_REVIEWS_AFTER_APPROVAL:
        why = f"the {MAX_REVIEWS_AFTER_APPROVAL} further reviews after a replaced approval are used"
    else:
        return
    raise ControllerError(
        "qa_budget_exhausted", "$.substantive_qa_reviews",
        f"at most 1 substantive review before repair, or a new head after an approval; {why}",
        feature["substantive_qa_reviews"], category="ACCEPTANCE_GAP", retryable=False,
        required_action="no command raises this bound: have the current head reviewed and merge the pull request "
                        "by hand, outside the controller receipt, or start a new feature for further work")


#: #823: what a signed targeted verification of an already reviewed head leaves to do.
_NO_TARGETED_AGAIN = ("a signed verdict is accepted once per head and the targeted review takes no further commit: "
                      "have the head reviewed and merge the pull request by hand, outside the controller receipt, or "
                      "start a new feature")


def _require_unreviewed_head(conn: sqlite3.Connection, feature_id: str, head_sha: str,
                             required_action: str = "a signed verdict is accepted once per head: push a new commit, "
                             "run invalidate-mutation, verify every milestone and CI on it, then sign and record its "
                             "review") -> None:
    """In signed mode, refuse a further verdict on a head that already has one of this feature (#763, #823).

    The signed payload has no nonce and does not name the contract, so a stored signature for the head would verify
    again when the head moves back to it. Neither the contract nor the verdict of the journaled entry matters."""
    marks = ",".join("?" * len(_VERDICTS))
    if conn.execute(f"SELECT 1 FROM journal_events WHERE feature_id = ? AND source_head_sha = ? "
                    f"AND event_type IN ({marks}) LIMIT 1", (feature_id, head_sha, *_VERDICTS)).fetchone() is None:
        return
    raise ControllerError(
        "review_head_already_reviewed", "$.head_sha", "a head without a verdict of this feature", head_sha,
        category="SECURITY_INCIDENT", retryable=False, required_action=required_action)


def _independent_review_on_head(conn: sqlite3.Connection, feature_id: str, head_sha: str) -> bool:
    """An approving review recorded for exactly ``head_sha`` by someone who never held a worker lease."""
    workers = {r["worker_id"].strip().lower() for r in
               conn.execute("SELECT DISTINCT worker_id FROM leases WHERE feature_id = ?", (feature_id,))}
    for row in conn.execute(
        "SELECT details_json FROM journal_events WHERE feature_id = ? AND source_head_sha = ? "
        "AND event_type IN ('REVIEW_APPROVED', 'TARGETED_VERIFICATION_RECORDED')", (feature_id, head_sha),  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    ):
        reviewer = json.loads(row["details_json"]).get("reviewer")
        if isinstance(reviewer, str) and reviewer.strip() and reviewer.strip().lower() not in workers:
            return True
    return False


@contextmanager
def _release_lock(db_path: Path, feature_id: str) -> Iterator[None]:
    """One release operation per feature (#789): held while ``submit_release`` is between its request and the
    recorded outcome, so ``resolve_unmerged`` never reads a PR that is still about to be merged, and
    ``verify_landing`` never runs beside either (#855).

    An OS file lock next to the database: it is dropped when its process dies. It does not reach between
    Windows and WSL sharing one database."""
    from .dev_slots import _try_lock, _unlock
    name = hashlib.sha256(feature_id.encode()).hexdigest()[:16]
    fd = os.open(db_path.with_name(f"{db_path.name}.release-{name}.lock"), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if not _try_lock(fd):
            raise ControllerError("release_in_progress", "$.feature_id", "no running release operation", feature_id,
                                  category="ACCEPTANCE_GAP", retryable=True,
                                  required_action="wait until the running submit_release, resolve_unmerged or "
                                                  "verify_landing ends")
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)


def release_running(db_path: Path, feature_id: str) -> bool:
    """Whether another process is in ``submit_release``, ``resolve_unmerged`` or ``verify_landing`` of this feature."""
    try:
        with _release_lock(db_path, feature_id):
            return False
    except ControllerError as exc:
        if exc.code != "release_in_progress":
            raise
        return True


def _resolved_unmerged(conn: sqlite3.Connection, feature_id: str, request_key: str) -> bool:
    return any(json.loads(row["details_json"]).get("request_key") == request_key for row in conn.execute(
        "SELECT details_json FROM journal_events WHERE feature_id = ? "
        "AND event_type = 'RELEASE_UNMERGED_RESOLVED'", (feature_id,)))  # g0:allow:secrets #789 public event enum, not a credential


def _unresolved_request(ctrl: Any, conn: sqlite3.Connection, f_row: sqlite3.Row) -> dict[str, Any]:
    """The latest merge request of a ``MERGING`` feature that has no recorded outcome, or a refusal."""
    feature_id = f_row["feature_id"]
    if f_row["feature_state"] != "MERGING":
        raise ControllerError("release_not_merging", "$.feature_state", "MERGING", f_row["feature_state"],
                              category="ACCEPTANCE_GAP", retryable=False)
    row = conn.execute(
        "SELECT idempotency_key, source_head_sha, details_json FROM journal_events WHERE feature_id = ? "
        "AND event_type = 'RELEASE_MERGE_REQUESTED' ORDER BY seq DESC LIMIT 1", (feature_id,)).fetchone()
    if (row is None or _prior_release_outcome(conn, row["idempotency_key"]) is not None
            or _resolved_unmerged(conn, feature_id, row["idempotency_key"])):
        raise ControllerError("release_no_unresolved_request", "$.merge", "merge request without an outcome", None,
                              category="ACCEPTANCE_GAP", retryable=False,
                              required_action="if the merge is recorded or the PR is merged, use "
                                              "`apipe controller verify-landing`")
    requested = json.loads(row["details_json"])["state"]
    current = (f_row["repository"], f_row["pr_number"], f_row["head_sha"], f_row["qa_state"])
    expected = (requested["repository"], requested["pr_number"], row["source_head_sha"], "APPROVED")
    if current != expected:
        raise ControllerError("release_request_stale", "$.feature", f"repository, PR, head and QA of the request: "
                              f"{expected}", current, category="ACCEPTANCE_GAP", retryable=False)
    return {"key": row["idempotency_key"], "head_sha": row["source_head_sha"],
            "repository": requested["repository"], "pr_number": requested["pr_number"]}


def _prior_release_outcome(conn: sqlite3.Connection, key: str) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT event_type, result_snapshot_json FROM journal_events WHERE idempotency_key IN (?, ?)",
        (key + ":merged", key + ":refused"),
    ).fetchone()


def _record_release_outcome(ctrl: Any, feature_id: str, key: str, idem_payload: dict[str, Any], *, event_type: str,
                            suffix: str, new_state: str | None, head_sha: str, details: dict[str, Any]) -> dict[str, Any]:
    """Journal how the merge attempt ended, in its own transaction after the external call returned."""
    with ctrl._connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        try:
            f_row = ctrl._require_feature_row(conn, feature_id)
            new_rev = int(f_row["revision"]) + 1
            conn.execute("UPDATE features SET feature_state = ?, revision = ?, updated_at = ? WHERE feature_id = ?",
                         (new_state or f_row["feature_state"], new_rev, _now_iso(), feature_id))
            res = {**details, "feature_id": feature_id, "expected_head_sha": head_sha,
                   "state": ctrl._serialize_feature(conn, feature_id)}
            ctrl._append_journal(
                conn, feature_id=feature_id, milestone_id=None, event_type=event_type, actor_role="controller",
                run_id=None, lease_id=None, expected_revision=f_row["revision"], new_revision=new_rev,
                source_head_sha=head_sha, contract_hash=f_row["contract_sha256"], evidence_ids=[],
                idempotency_key=key + ":" + suffix, payload_for_idempotency={**idem_payload, "outcome": suffix},
                details=details, result_snapshot=res,
            )
            conn.execute("COMMIT")
            return res
        except Exception:
            conn.execute("ROLLBACK")
            raise


class _ReleaseMixin:
    """QA, review verdict, repair, targeted verification, release, landing, outbox and native-compatibility methods."""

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
        actor_role: str | None = None,
    ) -> dict[str, Any]:
        """Pre-QA admission gate: refuses incomplete milestones, missing PR, non-passing CI, or corrupt artifacts without spending substantive QA allowance.

        An explicit ``ci_state="SUCCESS"`` needs a credentialed ci_verdict receipt for ``head_sha``."""
        if ci_state is not None and ci_state not in CI_STATES:
            raise ControllerError("invalid_ci_state", "$.ci_state", f"one of {CI_STATES}", ci_state)
        if actor_role is not None:
            _require_request_actor(actor_role)
        idem_payload = {
            "op": "request_final_qa",
            "feature_id": feature_id,
            "head_sha": head_sha,
            "pr_number": pr_number,
            "ci_state": ci_state,
            "artifacts": artifacts,
            **({"actor_role": actor_role} if actor_role else {}),
        }
        journal_role = actor_role or "controller"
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
                        actor_role=journal_role,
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
                    actor_role=journal_role,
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
        signature: str | None = None,
    ) -> dict[str, Any]:
        """Record a review claim after QA admission; reviewer identity is not authenticated unless
        ``approvals.require_signature`` lists ``review_verdict``, then ``signature`` must be an SSH signature
        by an allowed signer named ``reviewer`` over this head, verdict and findings (#279).

        A feature gets one such review, and up to ``MAX_REVIEWS_AFTER_APPROVAL`` more when a new head replaced
        an approval (#763, ``_require_replaced_approval``). In signed mode a further review is also refused for a
        head that already has a verdict (``review_head_already_reviewed``)."""
        from . import controller as _hub  # tests patch _milestone_evidence_current on agentic_pipeline.controller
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
        if signature:
            idem_payload["signature_sha256"] = signature_binding(signature)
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
                signed = require_signed_verdict(
                    self.root, f_row["canonical_worktree"], "review_verdict", name=reviewer.strip(),
                    signature=signature, feature_id=feature_id, head_sha=head_sha, verdict=verdict,
                    findings=defects or [])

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
                # Substantive QA budget: one comprehensive review before repair; more only after a new head (#763)
                again = f_row["substantive_qa_reviews"] >= 1
                if again:
                    _require_replaced_approval(conn, f_row)
                    if signed is not None:
                        _require_unreviewed_head(conn, feature_id, head_sha)

                if f_row["feature_state"] != "QA_READY" or f_row["qa_state"] != "ELIGIBLE":
                    raise ControllerError("review_not_eligible", "$.qa_state", "eligible final QA", f_row["qa_state"],
                                          category="ACCEPTANCE_GAP", retryable=False)
                if again and not _hub._milestone_evidence_current(conn, f_row, head_sha):
                    raise ControllerError("review_evidence_not_current", "$.milestones",
                                          "verified evidence of every milestone on the new head", None,
                                          category="ACCEPTANCE_GAP", retryable=True)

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
                if signed is not None:
                    res["signed_by"] = signed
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
                        # the signature itself, so that the receipt can verify it again (#794)
                        **({"signed_by": signed, "approval_signature": signature} if signed is not None else {}),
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
        """Record bounded legitimate source repair after cited defects, at most ``MAX_REPAIRS`` per contract.

        `defects` optionally carries structured findings (e.g. disposition repaired-in-qa). For a failed targeted
        verification that an earlier version journaled without its defects (#823) they are the defects being
        repaired, and `cited_defects` must be among them; where signatures are demanded no such repair is recorded.
        Where they are, a new head that already has a verdict is refused: its targeted review could not be signed.

        The controller reads the change old_head_sha..new_head_sha in the feature's canonical worktree. The commits
        must exist, new must descend from old, the change must be non-empty and `affected_paths` must be exactly
        the changed paths. `repair_diff` is a description; the result and journal hold the real paths and the
        sha256 of the real diff as `diff_sha256`."""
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
                repairs = _require_repair_budget(conn, f_row)
                if old_head_sha != f_row["head_sha"] or new_head_sha == old_head_sha:
                    raise ControllerError("invalid_repair_heads", "$.old_head_sha", "current head and a different new head",
                                          old_head_sha, category="ACCEPTANCE_GAP", retryable=False)
                signed_mode = bool(demanding_roots("targeted_verification", root=self.root,
                                                   worktree=f_row["canonical_worktree"]))
                recorded_defects = _recorded_repair_defects(conn, f_row)
                if recorded_defects is None:  # #823: no unsigned defects where verdicts are signed
                    recorded_defects = [] if signed_mode else (defects or [])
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
                if signed_mode:  # before the round is used: the targeted review of this head would be refused
                    _require_unreviewed_head(
                        conn, feature_id, new_head_sha,
                        "commit on top of this head, push, and record the repair with the new head: apipe controller "
                        "record-repair (the old head stays)")
                # The form of the claim is checked only for a new request: a replay of a request an older
                # version accepted returned its cached result above.
                validate_claimed_repair_paths(affected_paths)
                # The controller reads the change itself; `repair_diff` is the worker's description and the
                # journal records the sha256 of the real diff next to the real paths (#384).
                real_paths, diff_sha256 = read_repair_change(
                    Path(f_row["canonical_worktree"]), old_head_sha, new_head_sha, affected_paths)

                new_rev = int(f_row["revision"]) + 1
                conn.execute(
                    """
                    UPDATE features
                       SET head_sha = ?,
                           source_repair_rounds = MAX(source_repair_rounds, ?),
                           feature_state = 'ACTIVE',
                           qa_state = 'TARGETED_REVIEW',
                           ci_state = 'STALE',
                           revision = ?,
                           updated_at = ?
                     WHERE feature_id = ?
                    """,
                    (new_head_sha, repairs + 1, new_rev, _now_iso(), feature_id),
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
                    "affected_paths": real_paths,
                    "diff_sha256": diff_sha256,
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
        signature: str | None = None,
        defects: list[dict[str, Any]] | list[str] | None = None,
    ) -> dict[str, Any]:
        """Record targeted verification of a repaired candidate by the original reviewer.

        A failed verification journals its ``defects``; without them no further repair starts (#823).

        When ``approvals.require_signature`` lists ``review_verdict``, ``signature`` must be an SSH signature by an
        allowed signer named ``reviewer`` over this head, contract, verdict and any findings (kind
        ``targeted_verification``, #794), and a head that already has a verdict of this feature takes none.

        The original reviewer is read from the journaled defect receipt. The caller-supplied
        ``original_reviewer`` is deprecated and never used as authority; it is only checked
        for consistency with ``reviewer`` when given (fail closed), and warns.
        """
        from . import controller as _hub  # tests patch _milestone_evidence_current on agentic_pipeline.controller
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
        _require_valid_findings(defects, "$.defects")
        if passed and defects:
            raise ControllerError("invalid_verdict", "$.defects", "no defects with a passing verification", defects)

        idem_payload = {
            "op": "record_targeted_verification",
            "feature_id": feature_id,
            "head_sha": head_sha,
            "reviewer": reviewer.strip(),
            "passed": passed,
        }
        if original_reviewer is not None:
            idem_payload["original_reviewer"] = original_reviewer.strip()
        if defects:
            idem_payload["defects"] = defects
        if signature:
            idem_payload["signature_sha256"] = signature_binding(signature)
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
                signed = require_signed_verdict(
                    self.root, f_row["canonical_worktree"], "targeted_verification", name=reviewer.strip(),
                    signature=signature, feature_id=feature_id, head_sha=head_sha,
                    contract_sha256=f_row["contract_sha256"], verdict="APPROVED" if passed else "DEFECTS_FOUND",
                    findings=defects or None)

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
                if signed is not None:  # #823: with two repairs a head can come back, and with it its signature
                    _require_unreviewed_head(conn, feature_id, head_sha, _NO_TARGETED_AGAIN)

                if not _hub._milestone_evidence_current(conn, f_row, head_sha):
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
                    "AND event_type IN ('SUBSTANTIVE_DEFECT_RECORDED', 'TARGETED_VERIFICATION_FAILED') "  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
                    "AND source_head_sha = ? AND contract_hash = ? AND seq < ? ORDER BY seq DESC LIMIT 1",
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
                if passed or defects:
                    conn.execute("UPDATE milestones SET open_defects_json = ? WHERE feature_id = ?",
                                 (json.dumps(defects or [], sort_keys=True), feature_id))

                state = self._serialize_feature(conn, feature_id)
                res = {
                    "feature_id": feature_id,
                    "head_sha": head_sha,
                    "reviewer": reviewer,
                    "passed": passed,
                    "targeted_qa_verifications_spent": tar_debit,
                    **({} if passed else {"defects": defects or []}),
                    "state": state,
                }
                if original_reviewer is not None:
                    res["original_reviewer"] = original_reviewer
                if signed is not None:
                    res["signed_by"] = signed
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
                    details={**res, "approval_signature": signature} if signed is not None else res,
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
        from . import controller as _hub  # tests patch _milestone_evidence_current on agentic_pipeline.controller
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
        if not _hub._milestone_evidence_current(conn, f_row, expected_head_sha):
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
        merge_exec_fn: Callable[..., dict[str, Any]] | None = None,
        expected_base: str | None = None,
        owner_paths: Sequence[str] | None = None,
        full_suite: str = "",
    ) -> dict[str, Any]:
        """Merge through merge-exec when ``release.enabled`` is on; otherwise refuse with ``release_disabled``.

        ``provider_adapter_fn`` is accepted for compatibility and is never called. ``merge_exec_fn`` is the
        injectable merge seam (default ``mergedecide.merge_exec``); it runs with ``confirm=True`` and the reviewed
        head pinned, after the intent is journalled and committed (#277). ``expected_base`` also pins the branch
        merged into (#829), and with it ``owner_paths`` (None: the default list) are left to the owner.
        ``full_suite`` names a workflow whose newest dispatched run on the head has to have succeeded."""
        unwatched: dict[str, Any] = {} if expected_base is None else {
            "expected_base": expected_base,
            "owner_paths": list(DEFAULT_OWNER_PATHS if owner_paths is None else owner_paths)}
        if full_suite:
            unwatched["full_suite"] = full_suite
        idem_payload = {
            "op": "submit_release",
            "feature_id": feature_id,
            "expected_head_sha": expected_head_sha,
        }
        enabled = _release_enabled(self.root)
        held = ExitStack()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                f_row = self._require_feature_row(conn, feature_id)
                if enabled and cached is not None:
                    prior = _prior_release_outcome(conn, idempotency_key)
                    resolved = _resolved_unmerged(conn, feature_id, idempotency_key)
                    conn.execute("COMMIT")
                    if resolved:
                        raise ControllerError(
                            "release_resolved_unmerged", "$.idempotency_key", "a fresh idempotency_key",
                            idempotency_key, category="ACCEPTANCE_GAP", retryable=False,
                            required_action="this request was resolved as not merged; submit again with a fresh "
                                            "idempotency_key")
                    if prior is None:
                        raise ControllerError(
                            "release_merge_unresolved", "$.merge", "recorded merge outcome", None,
                            category="ACCEPTANCE_GAP", retryable=False,
                            required_action="the merge was requested but its outcome is unknown; read back the PR "
                                            f"and use verify_landing if it merged; {_STAYS_MERGING}")
                    snap = json.loads(prior["result_snapshot_json"])
                    if prior["event_type"] == "RELEASE_MERGE_REFUSED":
                        raise ControllerError(snap["code"], "$.merge", "merge-exec accepts the pinned head",
                                              snap.get("refused"), category="ACCEPTANCE_GAP", retryable=False,
                                              required_action="fix the cause and retry with a fresh idempotency_key")
                    return snap
                if expected_revision is not None:
                    self._require_revision(f_row, expected_revision)
                eval_res = self._evaluate_release(conn, feature_id, expected_head_sha, None, True)
                if enabled:
                    gaps = eval_res["reasons"]
                    refusal = None
                    if f_row["head_sha"] != expected_head_sha:
                        refusal = ("release_head_moved", "$.expected_head_sha", f"reviewed head {f_row['head_sha']}")
                    elif "CI_NOT_SUCCESS" in gaps:
                        refusal = ("release_ci_not_green", "$.ci_state", "SUCCESS on the exact head")
                    elif any(g.startswith("TRACEABILITY_") for g in gaps):
                        refusal = ("release_traceability_incomplete", "$.traceability", "every requirement verified on the head")
                    elif not _independent_review_on_head(conn, feature_id, expected_head_sha):
                        refusal = ("release_review_missing", "$.review", "approval by a non-author on the exact head")
                    if refusal is not None:
                        raise ControllerError(refusal[0], refusal[1], refusal[2], gaps, category="ACCEPTANCE_GAP",
                                              retryable=False)
                    for m in conn.execute("SELECT milestone_id FROM milestones WHERE feature_id = ?", (feature_id,)).fetchall():
                        self._require_failure_decision_clear(conn, f_row, m["milestone_id"])
                if not eval_res["eligible"]:
                    raise ControllerError(
                        "release_not_eligible",
                        "$.release_eligibility",
                        "all exact-head release conditions satisfied",
                        eval_res["reasons"],
                        category="ACCEPTANCE_GAP",
                        retryable=False,
                    )

                if not enabled:
                    raise ControllerError(
                        "release_disabled", "$.provider", "authenticated provider with durable reconciliation",
                        None, category="ACCEPTANCE_GAP", retryable=False,
                        required_action="use shadow evaluation until the release boundary is implemented",
                    )
                if not isinstance(f_row["pr_number"], int):
                    raise ControllerError("release_pr_missing", "$.pr_number", "feature bound to a pull request",
                                          f_row["pr_number"], category="ACCEPTANCE_GAP", retryable=False)

                # Journal the intent before the external call: a crash after it leaves a visible, unresolved request.
                held.enter_context(_release_lock(self.db_path, feature_id))  # until the outcome is recorded
                new_rev = int(f_row["revision"]) + 1
                conn.execute("UPDATE features SET feature_state = 'MERGING', revision = ?, updated_at = ? WHERE feature_id = ?",
                             (new_rev, _now_iso(), feature_id))
                requested = {"feature_id": feature_id, "expected_head_sha": expected_head_sha,
                             "status": "merge_requested", "prior_feature_state": f_row["feature_state"],
                             **unwatched,
                             "state": self._serialize_feature(conn, feature_id)}
                self._append_journal(
                    conn, feature_id=feature_id, milestone_id=None, event_type="RELEASE_MERGE_REQUESTED",
                    actor_role="controller", run_id=None, lease_id=None, expected_revision=f_row["revision"],
                    new_revision=new_rev, source_head_sha=expected_head_sha, contract_hash=f_row["contract_sha256"],
                    evidence_ids=[], idempotency_key=idempotency_key, payload_for_idempotency=idem_payload,
                    details=requested, result_snapshot=requested,
                )
                conn.execute("COMMIT")
                repository, pr_number = f_row["repository"], f_row["pr_number"]
                worktree, prior_state = f_row["canonical_worktree"], f_row["feature_state"]
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                held.close()
                raise

        with held:
            if merge_exec_fn is None:
                from .mergedecide import merge_exec
                from .mergeprovenance import ControllerReview
                merge_exec_fn = partial(merge_exec, review_source=ControllerReview(  # #794: this feature's receipt
                    self.db_path, feature_id, releasing=True, root=self.root))
            try:
                out = merge_exec_fn(repository, pr_number, repo_path=Path(worktree), confirm=True,
                                    expected_head_sha=expected_head_sha,
                                    **unwatched)
            except Exception as exc:
                raise ControllerError(
                    "release_merge_unresolved", "$.merge", "merge outcome", type(exc).__name__,
                    category="ACCEPTANCE_GAP", retryable=False,
                    required_action="the merge may or may not have happened; read back the PR and use verify_landing "
                                    f"if it merged; {_STAYS_MERGING}") from exc
            if out.get("ok") is True:
                merged = _record_release_outcome(
                    self, feature_id, idempotency_key, idem_payload, event_type="RELEASE_MERGED", suffix="merged",
                    new_state=None, head_sha=expected_head_sha,
                    details={"merged": True, "status": "merged", "land_sha": out.get("land_sha"),
                             "merge_exec": out})
                return merged
            if out.get("land_sha"):  # merged in name, landing unasserted: the PR may be merged, so do not rewind
                raise ControllerError(
                    "release_merge_unresolved", "$.merge", "asserted landing", out.get("refused"),
                    category="ACCEPTANCE_GAP", retryable=False,
                    required_action=f"read back the PR and use verify_landing with the landed sha {out['land_sha']}; "
                                    "if that is refused the feature stays MERGING, because resolve-unmerged refuses "
                                    "a merged PR; do not merge again")
            if out.get("result_unknown"):  # #771: neither refused nor done is shown, so do not rewind
                raise ControllerError(
                    "release_merge_unresolved", "$.merge", "merge outcome", out.get("refused"),
                    category="ACCEPTANCE_GAP", retryable=False,
                    required_action=f"read back the PR and use verify_landing if it merged; {_STAYS_MERGING}")
            code = "release_head_moved" if out.get("head_moved") else "release_merge_refused"
            _record_release_outcome(
                self, feature_id, idempotency_key, idem_payload, event_type="RELEASE_MERGE_REFUSED", suffix="refused",
                new_state=prior_state, head_sha=expected_head_sha,
                details={"merged": False, "status": "refused", "code": code, "refused": out.get("refused"),
                         "merge_exec": out})
            raise ControllerError(code, "$.merge", "merge-exec accepts the pinned head", out.get("refused"),
                                  category="ACCEPTANCE_GAP", retryable=False,
                                  required_action="fix the cause and retry with a fresh idempotency_key")

    def resolve_unmerged(
        self,
        feature_id: str,
        *,
        expected_revision: int,
        approver: str,
        idempotency_key: str,
        sleep: Callable[[float], None] | None = None,
    ) -> dict[str, Any]:
        """Return a ``MERGING`` feature whose merge did not happen to ``QA_APPROVED`` (#789).

        Changes nothing unless every read of the PR succeeds and shows it unmerged on the requested head.
        ``approver`` is a name string and is NOT authenticated. A new merge needs a new ``submit_release`` key
        and passes all its checks again."""
        if not isinstance(approver, str) or not approver.strip():
            raise ControllerError("invalid_approver", "$.approver", "nonempty approver string", approver)
        approver = approver.strip()
        idem_payload = {"op": "resolve_unmerged", "feature_id": feature_id, "approver": approver}
        with self._connect() as conn:
            cached = self._check_idempotency(conn, idempotency_key, idem_payload)
            if cached is not None:
                return cached
            self._require_feature_row(conn, feature_id)
        with _release_lock(self.db_path, feature_id):
            with self._connect() as conn:
                f_row = self._require_feature_row(conn, feature_id)
                self._require_revision(f_row, expected_revision)
                request = _unresolved_request(self, conn, f_row)
                workers = {r["worker_id"].strip().casefold() for r in conn.execute(
                    "SELECT worker_id FROM leases WHERE feature_id = ?", (feature_id,))}
                if approver.casefold() in workers:
                    raise ControllerError("self_approval_refused", "$.approver", "approver who is not a worker", approver,
                                          category="RUN_PROTOCOL_ERROR", retryable=False)
            try:
                reads = unmerged_reads(request["repository"], request["pr_number"], request["head_sha"],
                                       sleep=sleep or time.sleep)
            except NotUnmerged as exc:
                if exc.merged:
                    raise ControllerError(
                        "release_pr_merged", "$.merge", "pull request that was not merged", str(exc),
                        category="ACCEPTANCE_GAP", retryable=False,
                        required_action=f"{exc}; use `apipe controller verify-landing` with its merge commit"
                    ) from exc
                raise ControllerError(
                    "release_unmerged_unproven", "$.merge", "successful reads that show the PR unmerged", str(exc),
                    category="ACCEPTANCE_GAP", retryable=True,
                    required_action=f"{exc}; check the PR on GitHub and run resolve-unmerged again once it reads "
                                    "as unmerged"
                ) from exc
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                    if cached is not None:
                        conn.execute("COMMIT")
                        return cached
                    f_row = self._require_feature_row(conn, feature_id)
                    self._require_revision(f_row, expected_revision)
                    new_rev = expected_revision + 1
                    conn.execute("UPDATE features SET feature_state = 'QA_APPROVED', revision = ?, updated_at = ? "
                                 "WHERE feature_id = ?", (new_rev, _now_iso(), feature_id))
                    details = {"approver": approver, "request_key": request["key"], "repository": request["repository"],
                               "pr_number": request["pr_number"], "expected_head_sha": request["head_sha"],
                               "resolved_at": _now_iso(), "reads": reads}
                    res = {**details, "feature_id": feature_id, "status": "resolved_unmerged",
                           "state": self._serialize_feature(conn, feature_id)}
                    self._append_journal(
                        conn, feature_id=feature_id, milestone_id=None,
                        event_type="RELEASE_UNMERGED_RESOLVED",  # g0:allow:secrets #789 public event enum, not a credential
                        actor_role=approver, run_id=None, lease_id=None, expected_revision=f_row["revision"],
                        new_revision=new_rev, source_head_sha=request["head_sha"],
                        contract_hash=f_row["contract_sha256"], evidence_ids=[], idempotency_key=idempotency_key,
                        payload_for_idempotency=idem_payload, details=details, result_snapshot=res,
                    )
                    conn.execute("COMMIT")
                    return res
                except Exception:
                    conn.execute("ROLLBACK")
                    raise

    def _require_standing_approval(self, conn: sqlite3.Connection, f_row: sqlite3.Row) -> None:
        """#855: what ``QA_APPROVED`` guarantees still holds for the current head and contract, or a refusal.

        The final QA receipt is read as merge-exec reads it, and no condition of ``evaluate_release`` is unmet. A
        worktree hold is not one here: it says who may write the worktree now, not what was approved."""
        fid, head = f_row["feature_id"], f_row["head_sha"]
        why = [r for r in self._evaluate_release(conn, fid, head, None, True)["reasons"]
               if r != "WORKTREE_WRITER_UNVERIFIED"]
        try:
            stands, evidence = controller_receipt(ControllerReview(self.db_path, fid, root=self.root),
                                                  f_row["repository"], f_row["pr_number"], head)
        except ProvenanceError as exc:
            stands, evidence = False, str(exc)
        if not stands:
            why.insert(0, evidence)
        if why:
            raise ControllerError(
                "landing_approval_not_current", "$.approval",
                "a standing approval of the current head and contract", "; ".join(why),
                category="ACCEPTANCE_GAP", retryable=False,
                required_action="the approval does not cover what the feature records now, so this merge is not "
                                "recorded: " + "; ".join(why))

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
        """Verify GitHub target-branch state independently of the local worktree.

        Takes a ``MERGING`` feature (the merge ``submit_release`` asked for) and a ``QA_APPROVED`` one whose pull
        request was merged by hand (#855): there the approval must still stand for the current head and contract
        (``_require_standing_approval``), and the record says ``submitted_by_controller: false`` and who GitHub
        names as ``merged_by`` (None: unknown)."""
        from . import controller as _hub  # tests patch verify_github_landing on agentic_pipeline.controller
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
            self._require_feature_row(conn, feature_id)
        with _release_lock(self.db_path, feature_id):  # never beside submit_release or resolve_unmerged
            with self._connect() as conn:
                cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                if cached is not None:
                    return cached
                snapshot = self._require_feature_row(conn, feature_id)
                if expected_revision is not None:
                    self._require_revision(snapshot, expected_revision)
                state_read = snapshot["feature_state"]
                if state_read not in ("MERGING", "QA_APPROVED"):
                    raise ControllerError(
                        "landing_not_submitted", "$.feature_state",
                        "MERGING (after submit-release) or QA_APPROVED (merged by hand)", state_read,
                        category="ACCEPTANCE_GAP",
                        required_action="only the landing of a submitted merge, or of an approved pull request that "
                                        "was merged by hand, is recorded")
                submitted = state_read == "MERGING"
                if not submitted:
                    self._require_standing_approval(conn, snapshot)
                revision = snapshot["revision"]
                repository, pr_number, head = snapshot["repository"], snapshot["pr_number"], snapshot["head_sha"]
            try:
                readback = _hub.verify_github_landing(repository, pr_number, head, landing_sha, target_branch,
                                                 expected_files_present or [], expected_files_deleted or [])
            except SourceError as exc:
                raise ControllerError("landing_readback_unverified", "$.landing", "verified merged PR and target-branch content", str(exc), category="ACCEPTANCE_GAP", retryable=True) from exc
            readback = dict(readback)
            merged_by = readback.pop("merged_by", None)
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                    if cached is not None:
                        conn.execute("COMMIT")
                        return cached
                    f_row = self._require_feature_row(conn, feature_id)
                    self._require_revision(f_row, revision)
                    if (f_row["feature_state"] != state_read or f_row["repository"] != repository
                            or f_row["pr_number"] != pr_number or f_row["head_sha"] != head):
                        raise ControllerError("stale_landing_evidence", "$.landing", "unchanged submitted feature", None, category="ACCEPTANCE_GAP")
                    if not submitted:
                        self._require_standing_approval(conn, f_row)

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
                        "submitted_by_controller": submitted,
                        **({} if submitted else {"merged_by": merged_by}),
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
                # "worker" is the legacy default and keeps the controller-journaled role.
                actor_role=None if actor_role == "worker" else actor_role,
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
                actor_role=actor_role,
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
