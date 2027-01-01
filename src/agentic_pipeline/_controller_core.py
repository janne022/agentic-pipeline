"""Cross-stage core of the Controller: construction, schema migrations, connections,
idempotency and revision guards, the journal append, feature serialization and replay (#278).

A pure move out of ``controller.py``; method bodies are unchanged except where a
body reads a name that tests patch on ``agentic_pipeline.controller`` (see __init__).
"""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3
import time
from typing import Any
import uuid

from . import ci_admission
from ._controller_base import (
    ControllerError,
    ProcessSupervisorAttestation,
    TrustedSupervisor,
    _ClosingConnection,
    _now_iso,
    _payload_digest,
)
from .process_supervisor import ProcessSupervisor


class _CoreMixin:
    """Core Controller methods shared by every stage."""

    def __init__(self, db_path: str | Path, *, root: Path | None = None,
                 process_supervisor: ProcessSupervisor | None = None,
                 supervisor: TrustedSupervisor | None = None,
                 ci_admission_authority: ci_admission.CIAdmissionAuthority | None = None,
                 verification_timeout: float | None = None):
        if verification_timeout is not None:  # #841: else the class default; the reservation TTL follows it
            self._verification_timeout = float(verification_timeout)
        self.ci_admission_authority = ci_admission_authority
        self.process_supervisor = process_supervisor
        if supervisor is None and process_supervisor is not None:
            supervisor = ProcessSupervisorAttestation(process_supervisor)
        self.supervisor = supervisor
        self.db_path = Path(db_path).expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.root = (root or Path(__file__).resolve().parents[2]).resolve()
        from . import controller as _hub  # tests patch SCHEMA_SQL on agentic_pipeline.controller
        with self._connect() as conn:
            conn.executescript("""
                BEGIN IMMEDIATE;
                CREATE TEMP TABLE _apipe_preexisting_schema AS
                    SELECT EXISTS (SELECT 1 FROM sqlite_master WHERE name NOT LIKE 'sqlite_%') AS present;
                CREATE TABLE IF NOT EXISTS controller_verifier_history (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    initialized_without_legacy_schema INTEGER NOT NULL
                );
                INSERT OR IGNORE INTO controller_verifier_history
                    SELECT 1, CASE WHEN present THEN 0 ELSE 1 END FROM _apipe_preexisting_schema;
                DROP TABLE _apipe_preexisting_schema;  -- db-guard:allow:db-name-guard #168 temp table created in this transaction
            """ + _hub.SCHEMA_SQL + "\nCOMMIT;")
            self._migrate_lease_sequence(conn)
            self._migrate_product_direction_feature(conn)
            self._migrate_failure_journal_seq(conn)

    @staticmethod
    def _migrate_failure_journal_seq(conn: sqlite3.Connection) -> None:
        """Add ``failure_attempts.journal_seq`` (#860).

        Not backfilled: an older row stays NULL and ``covered_by_correction`` keeps
        comparing its stamps, so a running feature keeps its state.
        """
        conn.execute("BEGIN IMMEDIATE")
        try:
            if not any(r[1] == "journal_seq" for r in conn.execute("PRAGMA table_info(failure_attempts)")):
                conn.execute("ALTER TABLE failure_attempts ADD COLUMN journal_seq INTEGER")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise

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

    def _serialize_feature(self, conn: sqlite3.Connection, feature_id: str, *, full: bool = False) -> dict[str, Any]:
        """The feature state. Journal snapshots and receipts take the slim form: the coverage rows and invariants
        (the belt's layers, #663) are only in ``get_feature`` (``full=True``); the slim form keeps their counts (#667)."""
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
                             else "A previous worker may still write here; its end is not proven to this controller.")

        missing_requirements: list[str] = []
        approved_rows: dict[str, Any] = {"coverage": [], "invariants": []}  # the belt's case and invariant layers (#663)
        if row["contract_json"] and row["contract_json"] != "{}":
            try:
                c_data = json.loads(row["contract_json"])
                approved_rows = {k: c_data.get(k) or [] for k in approved_rows}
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
                **(approved_rows if full else {f"{k}_count": len(v) for k, v in approved_rows.items()}),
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

    def list_events(self, feature_id: str, *, limit: int | None = None,
                    before_seq: int | None = None) -> list[dict[str, Any]]:
        """Journal events in ascending seq order; with ``limit`` the newest ``limit`` (optionally seq < before_seq)."""
        sql = "SELECT * FROM journal_events WHERE feature_id = ?"
        params: list[Any] = [feature_id]
        if before_seq is not None:
            sql += " AND seq < ?"
            params.append(before_seq)
        if limit is not None:
            sql = f"SELECT * FROM ({sql} ORDER BY seq DESC LIMIT ?) ORDER BY seq ASC"
            params.append(limit)
        else:
            sql += " ORDER BY seq ASC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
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
