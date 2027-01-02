"""Feature, contract and failure-decision methods of the Controller: feature cards and
dependencies, contract and product-direction approval, spec verification, test
correction, and failed-attempt/retry decisions (#278).

A pure move out of the hub module ``agentic_pipeline.controller``; method bodies are unchanged except where a
body reads a name that tests patch on ``agentic_pipeline.controller`` (approve_contract
reads ``freeze`` through a call-time hub import).
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import sqlite3
import subprocess
from typing import Any

from . import failure_policy, spec_verification, test_correction
from ._controller_base import (
    ControllerError,
    _contract_requires_product_direction,
    _now_iso,
    can_transition_feature,
    can_transition_milestone,
    canonical_worktree_path,
    product_direction_hash,
    product_direction_projection,
    validate_milestone_dag,
)
from ._controller_approvals import require_signed_approval
from .acceptance_executor import digest
from .testing_contracts import ID, SHA, ZERO_HASH, ContractError, contract_hash, validate_planning_outputs


class _FeaturesMixin:
    """Feature, contract, product-direction, spec-verification, test-correction and failure methods."""

    def get_feature(self, feature_id: str) -> dict[str, Any]:
        with self._connect() as conn:
            return self._serialize_feature(conn, feature_id, full=True)

    def review_evidence(self, feature_id: str, *, head_sha: str) -> dict[str, Any]:
        """Read-only: what the controller can show a reviewer of `head_sha` under the current contract (#747).

        A part that is absent, of another head or contract, or unreadable is None, never an older or a partial one.
        """
        from . import controller as _hub  # tests patch _milestone_evidence_current on agentic_pipeline.controller

        with self._connect() as conn:
            conn.execute("BEGIN")
            feature = self._require_feature_row(conn, feature_id)
            contract_sha = feature["contract_sha256"]
            events = conn.execute(
                "SELECT event_type, source_head_sha, details_json FROM journal_events WHERE feature_id = ? "
                "AND contract_hash = ? ORDER BY seq DESC", (feature_id, contract_sha)).fetchall()

            def latest(event_type: str, head: str) -> dict[str, Any] | None:
                for e in events:
                    if e["event_type"] == event_type and e["source_head_sha"] == head:
                        details = json.loads(e["details_json"])
                        if not details.get("ignored"):
                            return details
                return None

            try:
                contract = json.loads(feature["contract_json"] or "null")
            except ValueError:
                contract = None
            try:
                milestones: list[dict[str, Any]] | None = []
                for m in conn.execute("SELECT milestone_id, verified_evidence_id FROM milestones "
                                      "WHERE feature_id = ? ORDER BY ordinal", (feature_id,)).fetchall():
                    found = None
                    if _hub._milestone_evidence_current(conn, feature, head_sha, m["milestone_id"]):
                        e = conn.execute("SELECT * FROM evidence_records WHERE evidence_id = ?",
                                         (m["verified_evidence_id"],)).fetchone()
                        found = {"layer": e["layer"], "environment": e["environment"],
                                 "case_ids": json.loads(e["case_ids_json"]), "exit_code": e["exit_code"],
                                 "head_sha": e["head_sha"]}
                    milestones.append({"milestone_id": m["milestone_id"], "evidence": found})
            except (ValueError, TypeError, KeyError):
                milestones = None
            ci = repair = None
            try:
                seen = latest("CI_NOTIFICATION_PROCESSED", head_sha)  # g0:allow:secrets journal event name, not a credential
                if seen is not None:
                    detail = seen.get("details") or {}
                    ci = {"state": seen["ci_state"], "head_sha": head_sha, "feature_ci_state": feature["ci_state"],
                          "checks": detail.get("checks"), "checks_total": detail.get("checks_total")}
            except (ValueError, TypeError, KeyError, AttributeError):
                ci = None
            targeted = feature["qa_state"] == "TARGETED_REVIEW"
            try:
                done = latest("REPAIR_RECORDED", head_sha) if targeted else None
                if done is not None:
                    # the verdict the repair answers: a full review, or (second repair, #823) a targeted one
                    old = done["old_head_sha"]
                    answered = next((e for e in events if e["source_head_sha"] == old and e["event_type"] in (
                        "SUBSTANTIVE_DEFECT_RECORDED", "TARGETED_VERIFICATION_FAILED")), None)  # g0:allow:secrets journal event names, not credentials
                    if answered is not None:
                        found = json.loads(answered["details_json"])
                        repair = {"old_head_sha": old, "cited_defects": done["cited_defects"],
                                  "defects": found["defects"] if "defects" in found else done["defects"]}
            except (ValueError, TypeError, KeyError, AttributeError):
                repair = None
            return {"base_sha": feature["base_sha"], "contract": contract if isinstance(contract, dict) else None,
                    "milestones": milestones, "ci": ci, "targeted": targeted, "repair": repair}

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
        """Approve a contract; the stored, journaled and returned hash is computed from its text (#674).

        An absent, empty or all-zero ``contract_sha256`` is replaced; a different stated value is refused as
        ``contract_hash_mismatch``. Features approved before this change keep their stored hash; no row is rewritten.
        """
        if not isinstance(approver, str) or not approver.strip():
            raise ControllerError("invalid_approver", "$.approver", "nonempty approver string", approver)
        if not isinstance(contract, dict):
            raise ControllerError("invalid_contract", "$", "contract object", contract)
        # The stored hash is computed from the text (#674); the file's own claim is checked, never trusted.
        # Features approved before this change keep their stored hash: nothing rewrites rows.
        computed_hash = contract_hash(contract)
        stated = contract.get("contract_sha256")
        if stated in (None, "", ZERO_HASH):
            stated = ZERO_HASH
        elif stated != computed_hash:
            raise ControllerError(
                "contract_hash_mismatch", "$.contract_sha256", computed_hash, stated,
                category="TOOL_SCHEMA_ERROR", retryable=True,
                required_action=f"set contract_sha256 to the computed value {computed_hash} (the file states {stated}) "
                                "or to the all-zero placeholder",
            )
        original_contract = contract
        contract = {**contract, "contract_sha256": computed_hash}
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
            "contract": original_contract,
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
                from . import controller as _hub  # tests patch freeze on agentic_pipeline.controller
                baseline = _hub.freeze(worktree) if worktree.is_dir() else {}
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

    def _require_product_direction(self, conn: sqlite3.Connection, feature: sqlite3.Row, milestone_id: str,
                                  worker_id: str) -> None:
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
        approvers = {r["approver"].strip().casefold() for r in conn.execute(
            "SELECT approver FROM product_direction_approvals WHERE artifact_hash = ?", (current,))}
        if worker_id.strip().casefold() in approvers:
            raise ControllerError(
                "self_approval_refused", "$.worker_id", "implementer other than the product-direction approver", worker_id,
                category="RUN_PROTOCOL_ERROR", retryable=False,
                required_action="lease with a worker that did not approve the current product direction")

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
                workers = {r["worker_id"].strip().casefold() for r in conn.execute(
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
                result = {"artifact_hash": current, "approver": approver, "requester": requester, "approved_at": now}
                key = f"approve_product_direction:{feature_id}:{current}:{approver.casefold()}"
                if conn.execute("SELECT 1 FROM journal_events WHERE idempotency_key = ?", (key,)).fetchone() is None:
                    # No revision bump: the approval changes no feature state, so replay still chains.
                    self._append_journal(
                        conn, feature_id=feature_id, milestone_id=None, event_type="PRODUCT_DIRECTION_APPROVED",  # g0:allow:secrets #369 public event enum, not a credential
                        actor_role=approver, run_id=None, lease_id=None,
                        expected_revision=feature["revision"], new_revision=feature["revision"], source_head_sha=None,
                        contract_hash=feature["contract_sha256"], evidence_ids=[], idempotency_key=key,
                        payload_for_idempotency={"op": "approve_product_direction", "feature_id": feature_id,
                                                 "approver": approver, "artifact_hash": current},
                        details={"approver": approver, "requester": requester, "artifact_hash": current},
                        result_snapshot=result)
                conn.execute("COMMIT")
                return result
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
        if worker_id.strip().casefold() == latest["verifier"].strip().casefold():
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
                result = {"correction_id": cur.lastrowid, "status": "REQUESTED", "paths": clean_paths,
                          "case_ids": clean_cases, "diff_hash": current, "contract_hash": feature["contract_sha256"]}
                # No revision bump: a request changes no feature state, so replay still chains.
                self._append_journal(
                    conn, feature_id=feature_id, milestone_id=None,
                    event_type="TEST_CORRECTION_REQUESTED",  # g0:allow:secrets #366 public event enum, not a credential
                    actor_role=requester.strip(), run_id=None, lease_id=None,
                    expected_revision=feature["revision"], new_revision=feature["revision"], source_head_sha=None,
                    contract_hash=feature["contract_sha256"], evidence_ids=[],
                    idempotency_key=f"request_test_correction:{feature_id}:{cur.lastrowid}",
                    payload_for_idempotency={"op": "request_test_correction", "feature_id": feature_id,
                                             "correction_id": cur.lastrowid, "requester": requester.strip(),
                                             "diff_hash": current},
                    details={"correction_id": cur.lastrowid, "requester": requester.strip(), "reason": reason.strip(),
                             "paths": clean_paths, "case_ids": clean_cases, "diff_hash": current},
                    result_snapshot=result)
                conn.execute("COMMIT")
                return result
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def list_test_corrections(self, feature_id: str, *, open_only: bool = False) -> list[dict[str, Any]]:
        """Test corrections of a feature in request order (read only); ``open_only`` keeps undecided ones."""
        with self._connect() as conn:
            self._require_feature_row(conn, feature_id)
            return test_correction.list_corrections(conn, feature_id, open_only=open_only)

    def reject_test_correction(self, feature_id: str, correction_id: int, *, decider: str, reason: str) -> dict[str, Any]:
        """Reject a pending correction request (decider name is NOT authenticated).

        Rejecting only refuses a weakening, so any named decider may do it, the requester included (withdrawal).
        The request stays on record as REJECTED and can no longer be approved.
        """
        for label, value in (("decider", decider), ("reason", reason)):
            if spec_verification.clean_name(value) is None:
                raise ControllerError(f"invalid_{label}", f"$.{label}", "nonempty string", value)
        decider, reason = decider.strip(), reason.strip()
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                feature = self._require_feature_row(conn, feature_id)
                row = conn.execute("SELECT * FROM test_corrections WHERE correction_id = ? AND feature_id = ?",
                                   (correction_id, feature_id)).fetchone()
                if row is None or row["status"] != test_correction.OPEN_STATUS:
                    raise ControllerError("correction_not_pending", "$.correction_id", "pending correction request",
                                          row["status"] if row else None, category="RUN_PROTOCOL_ERROR", retryable=False)
                conn.execute("UPDATE test_corrections SET status = 'REJECTED' WHERE correction_id = ?", (correction_id,))
                result = {"correction_id": correction_id, "status": "REJECTED", "decider": decider}
                self._append_journal(
                    conn, feature_id=feature_id, milestone_id=None,
                    event_type="TEST_CORRECTION_REJECTED",  # g0:allow:secrets #366 public event enum, not a credential
                    actor_role=decider, run_id=None, lease_id=None,
                    expected_revision=feature["revision"], new_revision=feature["revision"], source_head_sha=None,
                    contract_hash=row["contract_hash"], evidence_ids=[],
                    idempotency_key=f"reject_test_correction:{feature_id}:{correction_id}",
                    payload_for_idempotency={"op": "reject_test_correction", "feature_id": feature_id,
                                             "correction_id": correction_id, "decider": decider, "reason": reason},
                    details={"correction_id": correction_id, "decider": decider, "reason": reason,
                             "requester": row["requester"]},
                    result_snapshot=result)
                conn.execute("COMMIT")
                return result
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def approve_test_correction(
        self, feature_id: str, correction_id: int, *, approver: str, diff_hash: str, contract_hash: str,
        signature: str | None = None,
    ) -> dict[str, Any]:
        """Approve a correction (approver name is NOT authenticated unless ``approvals.require_signature`` lists
        ``test_correction``; then ``signature`` must be an SSH signature by an allowed signer named ``approver``, #279).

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
                signed = require_signed_approval(
                    self.root, "test_correction", name=approver, signature=signature, feature_id=feature_id,
                    correction_id=correction_id, diff_hash=diff_hash, contract_hash=contract_hash)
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
                result = {"correction_id": correction_id, "status": "APPROVED", "approver": approver,
                          "invalidated_milestones": affected, "approved_at": now}
                payload = {"op": "approve_test_correction", "feature_id": feature_id, "correction_id": correction_id,
                           "approver": approver, "diff_hash": diff_hash, "contract_hash": contract_hash}
                if signed is not None:
                    result["signed_by"] = signed
                    payload["signature_sha256"] = signed["signature_sha256"]
                # No revision bump: the approval changes no feature state, so replay still chains.
                # Journaled signed or not (#366); an unsigned approval names the approver as the actor.
                self._append_journal(
                    conn, feature_id=feature_id, milestone_id=None,
                    event_type="TEST_CORRECTION_APPROVED",  # g0:allow:secrets docs/authority-inventory.md public event enum, not a credential
                    actor_role="signed_approver" if signed is not None else approver, run_id=None, lease_id=None,
                    expected_revision=feature["revision"], new_revision=feature["revision"], source_head_sha=None,
                    contract_hash=contract_hash, evidence_ids=[],
                    idempotency_key=f"approve_test_correction:{feature_id}:{correction_id}",
                    payload_for_idempotency=payload,
                    details={"approver": approver, "correction_id": correction_id, "diff_hash": diff_hash,
                             "requester": row["requester"], **(signed or {})},
                    result_snapshot=result)
                conn.execute("COMMIT")
                return result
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
            if not failure_policy.covered_by_correction(conn, row, corrections):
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
        if oracle_invalid and not infrastructure_error and not passed_on_rerun and not failure_policy.clean_case_ids(
                failing_ids):
            raise ControllerError("oracle_failure_without_cases", "$.failing_ids",
                                  "at least one failing case id for an oracle failure", failing_ids)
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
                if decider.strip().casefold() in {w.strip().casefold() for w in workers} | {row["recorded_by"].strip().casefold()}:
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
                feature = self._require_feature_row(conn, feature_id)
                details = {"decider": decider.strip(), "resolution": resolution.strip()}
                self._append_journal(  # #826: where the allowance for killed workers starts again
                    conn, feature_id=feature_id, milestone_id=milestone_id,
                    event_type="FAILURE_DECISION_RESOLVED",  # g0:allow:secrets public journal event name
                    actor_role=decider.strip(), run_id=None, lease_id=None,
                    expected_revision=feature["revision"], new_revision=feature["revision"],
                    source_head_sha=feature["head_sha"], contract_hash=feature["contract_sha256"], evidence_ids=[],
                    idempotency_key=f"resolve-failure:{feature_id}:{milestone_id}:{row['attempt_id']}",
                    payload_for_idempotency={"op": "resolve_failure_decision", **details}, details=details,
                    result_snapshot={})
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
