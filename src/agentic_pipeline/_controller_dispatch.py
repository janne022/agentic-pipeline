"""Scheduling, lease, session-package, checkpoint, supervised-resource, recovery, routing,
telemetry and quota/escalation methods of the Controller (#278).

A pure move out of the hub module ``agentic_pipeline.controller``; method bodies are unchanged except where a
body reads a name that tests patch on ``agentic_pipeline.controller`` (``_git_source_is_current`` and
``_milestone_evidence_current`` are read through a call-time hub import).
"""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
from typing import Any
import uuid

from . import lease_clock
from ._controller_git import git_text, run_git
from .acceptance_executor import digest
from .mergeprovenance import _APPROVALS, _VERDICTS
from .model_routing import narrow_allowlist, trusted_allowlist
from .testing_contracts import SHA, case_layers, resolve_strategy
from ._controller_base import (
    DEFAULT_CODEX_ALLOWLIST,
    MAX_REPAIRS,
    ControllerError,
    _is_supervised_metadata,
    _stranded_release_recorded,
    _invalidate_stale_milestones,
    _now_iso,
    _require_request_actor,
    _verified_end_recorded,
    _worktree_paths_overlap,
    can_transition_milestone,
    evaluate_risk_rubric,
    validate_safe_db_target,
)


def _manifest_bdd_runner(root: Path) -> str | None:
    """`conventions.bdd_runner` of the target's manifest; None when it is absent or unreadable (#716)."""
    from .manifest import ManifestError, load_validate
    try:
        return load_validate(root / ".apipe" / "pipeline.yaml").conventions.bdd_runner
    except (ManifestError, OSError):
        return None


def _milestone_contract_part(contract_json: str | None, requirement_ids: list[str], case_ids: list[str],
                             milestone_id: str) -> dict[str, Any]:
    """The milestone's part of the approved, stored contract (#661); `problem` names what is missing."""
    try:
        contract = json.loads(contract_json or "{}")
    except ValueError:
        contract = None
    if not isinstance(contract, dict) or not contract:
        return {"problem": f"the approved contract of this feature is missing; milestone {milestone_id} cannot be built"}
    by_id = {r.get("id"): r for r in contract.get("requirements") or [] if isinstance(r, dict)}
    missing = [rid for rid in requirement_ids if rid not in by_id]
    ms = next((m for m in contract.get("milestones") or [] if isinstance(m, dict) and m.get("id") == milestone_id), {})
    wanted = set(case_ids)
    layers = case_layers(contract)
    return {
        "problem": (f"requirement(s) {', '.join(missing)} of milestone {milestone_id} are not in the approved contract"
                    if missing else None),
        "requirements": [by_id[rid] for rid in requirement_ids if rid in by_id],
        "coverage": [row for row in contract.get("coverage") or []
                     if isinstance(row, dict) and (row.get("requirement_id") in requirement_ids
                                                   or wanted & set(row.get("case_ids") or []))],
        "case_layers": {c: layers[c] for c in case_ids if c in layers},
        "case_ids": list(case_ids),
        "failure_case_ids": list(ms.get("failure_case_ids") or []),
        "invariants": list(contract.get("invariants") or []),
        "architecture_notes": list(contract.get("architecture_notes") or []),
    }


def _require_repair_budget(conn: sqlite3.Connection, feature: sqlite3.Row) -> int:
    """The repairs recorded under the current contract; refused when ``MAX_REPAIRS`` of them are (#823).

    The journal is the count. ``source_repair_rounds`` also counts full reviews with defects, so it only refuses
    once it is past the bound, which no sequence of verdicts and repairs reaches with a repair still left."""
    recorded = conn.execute("SELECT COUNT(*) FROM journal_events WHERE feature_id = ? AND contract_hash = ? "
                            "AND event_type = 'REPAIR_RECORDED'",
                            (feature["feature_id"], feature["contract_sha256"])).fetchone()[0]
    if recorded >= MAX_REPAIRS or feature["source_repair_rounds"] > MAX_REPAIRS:
        raise ControllerError("repair_budget_exhausted", "$.source_repair_rounds",
                              f"at most {MAX_REPAIRS} bounded repair rounds",
                              max(recorded, feature["source_repair_rounds"]), category="ACCEPTANCE_GAP",
                              retryable=False)
    return recorded


def _recorded_repair_defects(conn: sqlite3.Connection, feature: sqlite3.Row) -> list | None:
    """The defects a repair has to answer: those of the feature's latest verdict, when that is a defect verdict (a
    full review or a failed targeted verification) on the current head and contract, else none. None for a failed
    targeted verification that an earlier version recorded without any defects field (#823)."""
    marks = ",".join("?" * len(_VERDICTS))
    row = conn.execute(
        f"SELECT event_type, source_head_sha, contract_hash, details_json FROM journal_events WHERE feature_id = ? "
        f"AND event_type IN ({marks}) ORDER BY seq DESC LIMIT 1", (feature["feature_id"], *_VERDICTS)).fetchone()
    if (row is None or row["event_type"] in _APPROVALS or row["source_head_sha"] != feature["head_sha"]
            or row["contract_hash"] != feature["contract_sha256"]):
        return []
    details = json.loads(row["details_json"])
    if "defects" not in details and row["event_type"] == "TARGETED_VERIFICATION_FAILED":  # g0:allow:secrets public event enum, not a credential
        return None
    return details.get("defects") or []


def _require_repair_eligible(conn: sqlite3.Connection, feature: sqlite3.Row) -> None:
    """Refuse a repair lease unless ``record_repair`` could still accept its result (#746): recorded substantive
    defects on the current head and contract, and a repair round left (``MAX_REPAIRS``, #823)."""
    if feature["qa_state"] != "DEFECTS_FOUND":
        raise ControllerError("repair_not_eligible", "$.qa_state", "recorded substantive defects", feature["qa_state"],
                              category="ACCEPTANCE_GAP", retryable=False)
    _require_repair_budget(conn, feature)
    if _recorded_repair_defects(conn, feature) == []:  # None: an earlier version's record; record_repair asks for them
        raise ControllerError("repair_not_eligible", "$.defects", "defects recorded on the current head", None,
                              category="ACCEPTANCE_GAP", retryable=False)


def _refuse_unanswered_defects(conn: sqlite3.Connection, feature: sqlite3.Row) -> None:
    """Refuse ordinary work while ``record_repair`` still has to answer recorded defects (#763): a plain lease or
    schedule moves the feature out of QA_DEFECTS, and after that no operation records the repair."""
    if feature["feature_state"] != "QA_DEFECTS":
        return
    try:
        _require_repair_eligible(conn, feature)
    except ControllerError:
        return  # no repair can be recorded any more, so there is nothing to strand
    raise ControllerError(
        "repair_lease_required", "$.repair", "a repair lease while recorded defects wait for record_repair", feature["feature_state"],
        category="ACCEPTANCE_GAP", retryable=False,
        required_action="lease with acquire_lease(..., repair=True), as `apipe run` does, then record_repair")


def _require_ci_fix_eligible(conn: sqlite3.Connection, feature: sqlite3.Row) -> None:
    """Refuse a CI fix lease unless the latest CI result recorded for the current head is FAILED, no review has
    started and every milestone is verified on that head (#756)."""
    def refuse(path: str, expected: str, actual: Any) -> ControllerError:
        return ControllerError("ci_fix_not_eligible", path, expected, actual, category="ACCEPTANCE_GAP",
                               retryable=False)

    if feature["qa_state"] != "NOT_REQUESTED":
        raise refuse("$.qa_state", "no review of this feature yet", feature["qa_state"])
    if feature["ci_state"] != "FAILED":
        raise refuse("$.ci_state", "FAILED", feature["ci_state"])
    rows = conn.execute(
        "SELECT source_head_sha, details_json FROM journal_events WHERE feature_id = ? "
        "AND event_type = 'CI_NOTIFICATION_PROCESSED' ORDER BY seq DESC",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
        (feature["feature_id"],))
    latest = next((r for r in rows if not json.loads(r["details_json"]).get("ignored")), None)
    if (latest is None or latest["source_head_sha"] != feature["head_sha"]
            or json.loads(latest["details_json"]).get("ci_state") != "FAILED"):
        raise refuse("$.ci_state", "a FAILED CI result recorded on the current head", None)
    from . import controller as _hub  # tests patch _milestone_evidence_current on agentic_pipeline.controller
    if not _hub._milestone_evidence_current(conn, feature, feature["head_sha"]):
        raise refuse("$.milestones", "every milestone verified on the current head", None)


def _due_leases(conn: sqlite3.Connection, reading: lease_clock.Reading) -> list[sqlite3.Row]:
    """The ACTIVE leases whose lifetime is over at ``reading`` (#753)."""
    return [r for r in conn.execute("SELECT * FROM leases WHERE status = 'ACTIVE'").fetchall()
            if lease_clock.is_over(conn, r["lease_id"], r["acquired_at"], r["expires_at"], reading)]


def _unproven_reason(meta: dict[str, Any], *, root_proven: bool) -> str:
    """Why the proof of #735 failed for a recorded root, for the message only; it decides nothing."""
    from .process_supervisor import read_proc
    if not sys.platform.startswith("linux"):
        return "proving that a process ended needs Linux"
    who, pid_key, start_key, keys = (
        ("the earlier apipe run", "belt_pid", "belt_start_time", ("belt_pid", "belt_start_time")) if root_proven
        else ("the worker", "pid", "start_time", ("pid", "start_time", "sid", "pgid")))
    if any(type(meta.get(k)) is not int for k in keys):
        return f"incomplete record: {who} is not recorded with {', '.join(keys)}"
    pid = meta[pid_key]
    info = read_proc(pid)
    if info is not None and info.start_time == meta[start_key]:
        if root_proven:
            return f"the earlier apipe run (pid {pid}) is still running"
        return f"worker pid {pid} is still running"
    if root_proven:
        return f"the end of the earlier apipe run (pid {pid}) cannot be established"
    return (f"a process in the session or process group of worker pid {pid} is still running, or the end of the "
            f"worker cannot be established")


def _process_identity() -> dict[str, Any]:
    """This process as ``prove_belt_ended`` reads it; empty where it cannot be established, which proves nothing."""
    from .process_supervisor import read_boot_id, read_proc
    me = read_proc(os.getpid()) if sys.platform.startswith("linux") else None
    return {} if me is None else {"belt_pid": os.getpid(), "belt_start_time": me.start_time,
                                  "belt_boot_id": read_boot_id()}


# #826: the words belt.HOLD_LIMIT uses for the owner's procedure.
_HOLD_PROCEDURE = ("Only the process that started it, or proof that it ended (#735), releases the hold ('Operating "
                   "worktree holds' in docs/portable-lifecycle-contract.md)")
# #824: what is left to the owner of a hold that no record can end.
_NO_RELEASE = ("no command releases it; after checking that no worker runs on this worktree, continue in a new "
               "worktree outside it, on a new branch, as a new feature")


def _stale_worktree_action(worktree: Path, head: str, receipts: set[str], why: str) -> str:
    """#826: what the owner is told about a worktree a dependent milestone cannot start on."""
    try:
        at = git_text(worktree, ["rev-parse", "HEAD"]).strip()
        entries = run_git(worktree, ["status", "--porcelain", "--no-renames", "--untracked-files=all", "-z"],  # g0:allow:secrets git status flags, not a credential
                          check=True).stdout.decode("utf-8", "backslashreplace").split("\0")
        names = [e[3:] for e in entries if e and not (e.startswith("?? ") and e[3:] in receipts)]
    except (OSError, UnicodeError, subprocess.SubprocessError):
        at, names = "unreadable", []
    listed = ", ".join(map(repr, names[:10])) + (f" and {len(names) - 10} more" if len(names) > 10 else "")
    return (f"the worktree {worktree} is at HEAD {at}, the feature's recorded head is {head}; changed files: "
            f"{listed or 'none'}; {why}. Keep what you need of it elsewhere (git stash -u; git branch <name> for "
            f"commits), put the worktree back with git reset --keep {head}, then run apipe run again")


class _DispatchMixin:
    """Scheduling, lease, session-package, checkpoint, supervised-resource, recovery, routing, telemetry and escalation methods."""

    def _require_dependency_worktree_current(self, conn: sqlite3.Connection, feature: sqlite3.Row, milestone: sqlite3.Row) -> None:
        from . import controller as _hub  # tests patch _git_source_is_current on agentic_pipeline.controller
        if not json.loads(milestone["depends_on_json"]):
            return
        worktree, head = Path(feature["canonical_worktree"]), feature["head_sha"]
        receipts = self._owned_receipt_paths(conn, feature)
        if _hub._git_source_is_current(worktree, head, receipts):
            return
        why = self._not_own_leftovers(conn, feature, milestone["milestone_id"])
        if why is None:  # #826: what this milestone's own ended worker left; the recorded head does not move
            return
        raise ControllerError("stale_dependency_worktree", "$.canonical_worktree",
                              "clean worktree on the recorded prerequisite head", feature["canonical_worktree"],
                              category="ACCEPTANCE_GAP", retryable=False,
                              required_action=_stale_worktree_action(worktree, head, receipts, why))

    def _not_own_leftovers(self, conn: sqlite3.Connection, feature: sqlite3.Row, milestone_id: str) -> str | None:
        """#826: None when a worktree off its recorded head can only hold what this milestone's own ended worker
        left: the latest worker lease of the worktree is the milestone's, that worker provably ended, and HEAD is or
        descends from the recorded head. Otherwise why not. Edits someone else made there cannot be told apart."""
        lease = self._last_worker_lease(conn, feature["canonical_worktree"])
        if lease is None:
            return "no worker of this milestone is recorded for this worktree"
        if lease["feature_id"] != feature["feature_id"] or lease["milestone_id"] != milestone_id:
            return (f"the latest worker here was that of milestone {lease['milestone_id']} of feature "
                    f"{lease['feature_id']}, not of {milestone_id}")
        if not self._worker_ended(conn, lease):
            return f"the worker of lease {lease['lease_id']} is not proven to have ended"
        try:
            descends = run_git(feature["canonical_worktree"],
                               ["merge-base", "--is-ancestor", feature["head_sha"], "HEAD"]).returncode == 0
        except (OSError, subprocess.SubprocessError):
            descends = False
        return None if descends else "HEAD does not descend from the recorded head"

    def _last_worker_lease(self, conn: sqlite3.Connection, worktree: str) -> sqlite3.Row | None:
        """The latest lease on ``worktree`` under which something may have run: a take-over lease (or one for
        supervised starts) with no start recorded is passed over."""
        for lease in conn.execute("SELECT * FROM leases ORDER BY lease_seq DESC"):
            if (_worktree_paths_overlap(lease["canonical_worktree"], worktree)
                    and not self._nothing_started(conn, lease["lease_id"])):
                return lease
        return None

    def _worker_ended(self, conn: sqlite3.Connection, lease: sqlite3.Row) -> bool:
        """#826: the lease ended and its workers are proven ended, as for the release of its worktree hold."""
        return lease["status"] != "ACTIVE" and (
            (self._writers_terminated(lease) and not self._start_unaccounted(conn, lease["lease_id"]))
            or self._stranded_hold_released(conn, lease))

    def lease_worker_ended(self, lease_id: str) -> bool:
        """#826: True only when the worker started under the lease is proven to have ended."""
        with self._connect() as conn:
            lease = conn.execute("SELECT * FROM leases WHERE lease_id = ?", (lease_id,)).fetchone()
            return lease is not None and not self._nothing_started(conn, lease_id) and self._worker_ended(conn, lease)

    def interrupted_worker(self, feature_id: str) -> dict[str, Any] | None:
        """#826: the latest worker of the feature's worktree whose result no run has accepted, or None.

        It is this feature's, provably ended, dispatched on the present head and contract, and no lease of its
        milestone has been released (checkpoint, verification request) since. Returns its ``lease_id``,
        ``milestone_id``, ``run_id`` and the untracked ``receipts`` the controller owns in the worktree."""
        with self._connect() as conn:
            feature = self._require_feature_row(conn, feature_id)
            lease = self._last_worker_lease(conn, feature["canonical_worktree"])
            if lease is None or lease["feature_id"] != feature_id or not self._worker_ended(conn, lease):
                return None
            if conn.execute("SELECT 1 FROM leases WHERE feature_id = ? AND milestone_id = ? AND status = 'RELEASED' "
                            "AND lease_seq >= ?", (feature_id, lease["milestone_id"], lease["lease_seq"])).fetchone():
                return None
            taken = conn.execute(
                "SELECT source_head_sha, contract_hash FROM journal_events WHERE lease_id = ? "
                "AND event_type = 'MILESTONE_LEASE_ACQUIRED'",  # g0:allow:secrets public journal event name
                (lease["lease_id"],)).fetchone()
            if taken is None or (taken["source_head_sha"], taken["contract_hash"]) != (
                    feature["head_sha"], feature["contract_sha256"]):
                return None
            return {"lease_id": lease["lease_id"], "milestone_id": lease["milestone_id"], "run_id": lease["run_id"],
                    "receipts": sorted(self._owned_receipt_paths(conn, feature))}

    def worker_leases(self, feature_id: str) -> list[dict[str, Any]]:
        """#826: every worker lease of the feature under its present contract, oldest first, as the journal shows it.

        ``started`` is False where no process was ever started under the lease. ``ended`` is True once the lease is
        over and, where a worker was started under it, that worker is proven to have ended. A lease taken before the
        owner last resolved a failure of its milestone is left out."""
        with self._connect() as conn:
            feature = self._require_feature_row(conn, feature_id)
            resolved = {r["milestone_id"]: r["seq"] for r in conn.execute(
                "SELECT milestone_id, MAX(seq) AS seq FROM journal_events WHERE feature_id = ? "
                "AND event_type = 'FAILURE_DECISION_RESOLVED' GROUP BY milestone_id", (feature_id,))}  # g0:allow:secrets public journal event name
            rows = conn.execute(
                "SELECT seq, milestone_id, source_head_sha, lease_id FROM journal_events WHERE feature_id = ? "
                "AND contract_hash = ? AND event_type = 'MILESTONE_LEASE_ACQUIRED' ORDER BY seq",  # g0:allow:secrets public journal event name
                (feature_id, feature["contract_sha256"])).fetchall()
            found = []
            for r in rows:
                if r["seq"] <= resolved.get(r["milestone_id"], 0):
                    continue
                lease = conn.execute("SELECT * FROM leases WHERE lease_id = ?", (r["lease_id"],)).fetchone()
                started = not self._nothing_started(conn, r["lease_id"])
                found.append({"lease_id": r["lease_id"], "milestone_id": r["milestone_id"], "run_id": lease["run_id"],
                              "head_sha": r["source_head_sha"], "status": lease["status"], "started": started,
                              "ended": lease["status"] != "ACTIVE" and (not started or self._worker_ended(conn, lease))})
            return found

    def record_worker_note(self, feature_id: str, note: str, *, milestone_id: str | None,
                           details: dict[str, Any], idempotency_key: str) -> None:
        """#826: journal what a run knows about a worker and a later run cannot read from anywhere else. It changes
        no state; the first row of a key stands."""
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                feature = self._require_feature_row(conn, feature_id)
                if conn.execute("SELECT 1 FROM journal_events WHERE idempotency_key = ?",
                                (idempotency_key,)).fetchone() is None:
                    body = {**details, "note": note}
                    self._append_journal(
                        conn, feature_id=feature_id, milestone_id=milestone_id,
                        event_type="WORKER_NOTE_RECORDED",  # g0:allow:secrets public journal event name
                        actor_role="controller", run_id=None, lease_id=None,
                        expected_revision=feature["revision"], new_revision=feature["revision"],
                        source_head_sha=feature["head_sha"], contract_hash=feature["contract_sha256"],
                        evidence_ids=[], idempotency_key=idempotency_key,
                        payload_for_idempotency={"op": "record_worker_note", **body}, details=body,
                        result_snapshot={})
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise

    def _earliest_ready_milestone(self,conn: sqlite3.Connection, feature_id: str) -> str | None:
        from . import controller as _hub  # tests patch _milestone_evidence_current on agentic_pipeline.controller
        _evidence_current = _hub._milestone_evidence_current  # bound here: a nested genexpr would make _hub a cell variable
        feature = self._require_feature_row(conn, feature_id)
        rows = conn.execute(
            "SELECT * FROM milestones WHERE feature_id = ? ORDER BY ordinal ASC",
            (feature_id,),
        ).fetchall()
        by_id = {r["milestone_id"]: r for r in rows}
        for r in rows:
            if r["state"] in {"QUEUED", "CHECKPOINTED", "FAILED_RETRYABLE"}:
                deps = json.loads(r["depends_on_json"])
                if all(d in by_id and _evidence_current(conn, feature, feature["head_sha"], d) for d in deps):
                    return r["milestone_id"]
        return None

    def schedule_next_milestone(
        self,
        feature_id: str,
        *,
        expected_revision: int,
        idempotency_key: str,
    ) -> dict[str, Any]:
        from . import controller as _hub  # tests patch _milestone_evidence_current on agentic_pipeline.controller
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
                _refuse_unanswered_defects(conn, row)
                next_mid = self._earliest_ready_milestone(conn, feature_id)
                if next_mid is not None:
                    milestone = conn.execute("SELECT * FROM milestones WHERE feature_id = ? AND milestone_id = ?",
                                             (feature_id, next_mid)).fetchone()
                    self._require_dependency_worktree_current(conn, row, milestone)
                new_rev = int(row["revision"]) + 1
                if next_mid is not None:
                    new_f_state = "ACTIVE"
                elif row["feature_state"] != "QA_DEFECTS" and _hub._milestone_evidence_current(conn, row, row["head_sha"]):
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
        expired_ids: list[str] = []
        stopped: set[str] | None = None
        if self.process_supervisor is not None:
            reading = lease_clock.read(now_epoch)
            with self._connect() as conn:
                due = _due_leases(conn, reading)
            stopped = {d["lease_id"] for d in due}
            for d in due:
                self._terminate_supervised_before_txn(d["feature_id"], d["milestone_id"], d["lease_id"],
                                                      idempotency_key=None, expected_revision=None)
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if stopped is None:
                    reading = lease_clock.read(now_epoch)  # inside the write transaction: no newer lease exists
                now = reading[0]
                rows = [r for r in _due_leases(conn, reading) if stopped is None or r["lease_id"] in stopped]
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
        repair: bool = False,
        ci_fix: bool = False,
        takeover: bool = False,
        supervised_starts: bool = False,
    ) -> dict[str, Any]:
        """Lease a milestone to one worker.

        ``repair=True`` (#746) is the only way to lease a VERIFIED milestone: the feature must be QA_DEFECTS with
        recorded defects and a repair round left (#823). The feature stays QA_DEFECTS and its head is unchanged, so
        ``record_repair`` still applies once the lease is released. While it applies, a plain lease and
        ``schedule_next_milestone`` are refused as ``repair_lease_required`` (#763).

        ``ci_fix=True`` (#756) leases a VERIFIED milestone after failed CI on the current head, before any review.
        The result goes through ``request_milestone_verification`` like any worker's: a new head invalidates the old
        head's evidence, so every milestone is verified again and CI is observed again.

        ``takeover=True`` (#824) is for a lease that takes over a finished worker's run and starts none itself. The
        caller starts processes for it through ``spawn_supervised_process`` only, which records each start before
        the process exists. While none is recorded the lease holds the worktree only as long as it is ACTIVE.
        ``supervised_starts=True`` (#826) says the same of a lease whose caller will start its worker; it is recorded
        like a take-over and is no part of the idempotency payload.
        """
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
            **({"repair": True} if repair else {}),
            **({"ci_fix": True} if ci_fix else {}),
            **({"takeover": True} if takeover else {}),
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
                if repair:
                    allowed, named = {"QA_DEFECTS"}, "QA_DEFECTS"
                elif ci_fix:
                    allowed, named = {"INTEGRATION_READY", "ACTIVE"}, "INTEGRATION_READY or ACTIVE"
                else:
                    allowed, named = {"READY", "ACTIVE", "QA_DEFECTS"}, "READY, ACTIVE, or QA_DEFECTS"
                if f_row["feature_state"] not in allowed:
                    raise ControllerError("illegal_feature_transition", "$.feature_state", named,
                                          f_row["feature_state"])
                if repair:
                    _require_repair_eligible(conn, f_row)
                elif not ci_fix:
                    _refuse_unanswered_defects(conn, f_row)
                if ci_fix:
                    _require_ci_fix_eligible(conn, f_row)
                self._require_worktree_available(conn, f_row["canonical_worktree"])  # no owner exemption: a second lease is a second writer
                self._require_no_verification_reservation(conn, f_row["canonical_worktree"])
                m_row = conn.execute(
                    "SELECT * FROM milestones WHERE feature_id = ? AND milestone_id = ?",
                    (feature_id, milestone_id),
                ).fetchone()
                if m_row is None:
                    raise ControllerError("milestone_not_found", "$.milestone_id", "existing milestone", milestone_id)
                if repair:
                    leasable = m_row["state"] in {"VERIFIED", "CHECKPOINTED"}
                elif ci_fix:
                    leasable = m_row["state"] == "VERIFIED"
                else:
                    leasable = can_transition_milestone(m_row["state"], "LEASED") or m_row["state"] == "CHECKPOINTED"
                if not leasable:
                    raise ControllerError(
                        "illegal_milestone_transition",
                        "$.milestone.state",
                        "VERIFIED or CHECKPOINTED" if repair else
                        "VERIFIED" if ci_fix else "QUEUED, CHECKPOINTED, or FAILED_RETRYABLE",
                        m_row["state"],
                    )
                self._require_verified_dependencies(conn, feature_id, m_row)
                self._require_dependency_worktree_current(conn, f_row, m_row)
                self._require_product_direction(conn, f_row, milestone_id, worker_id)
                self._require_spec_verification(conn, f_row, worker_id.strip())
                self._require_failure_decision_clear(conn, f_row, milestone_id)
                now, boot = lease_clock.read()
                lifetime = max(1, int(ttl_seconds))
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
                            now + lifetime,
                        ),
                    )
                    lease_clock.record(conn, lease_id, boot, lifetime)
                    if takeover or supervised_starts:
                        conn.execute("INSERT INTO takeover_leases VALUES (?, ?)",
                                     (lease_id, json.dumps(_process_identity(), sort_keys=True)))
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
                       SET feature_state = ?,
                           worker_attempts = worker_attempts + 1,
                           revision = ?,
                           updated_at = ?
                     WHERE feature_id = ?
                    """,
                    ("QA_DEFECTS" if repair else "ACTIVE", new_rev, _now_iso(), feature_id),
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
                    "expires_at": now + lifetime,
                    **({"repair": True} if repair else {}),
                    **({"ci_fix": True} if ci_fix else {}),
                    **({"takeover": True} if takeover else {}),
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
            or lease_clock.is_over(conn, lease_id, l_row["acquired_at"], l_row["expires_at"], lease_clock.read())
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

    def latest_lease_end(self, feature_id: str) -> float | None:
        """When the feature's last ACTIVE lease ends, as a wall-clock instant seen now; None without one."""
        reading = lease_clock.read()
        with self._connect() as conn:
            return max((lease_clock.ends_at(conn, r["lease_id"], r["acquired_at"], r["expires_at"], reading)
                        for r in conn.execute("SELECT * FROM leases WHERE feature_id = ? AND status = 'ACTIVE'",
                                              (feature_id,)).fetchall()), default=None)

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
            bdd_runner=_manifest_bdd_runner(self.root),
        )
        worktree = Path(f_row["canonical_worktree"])
        current_head = f_row["head_sha"]
        dirty = None
        if (worktree / ".git").exists():
            try:
                current_head = git_text(worktree, ["rev-parse", "HEAD"]).strip()
                dirty = bool(git_text(worktree, ["status", "--porcelain"]).strip())
            except Exception:
                dirty = None
        contract_part = _milestone_contract_part(f_row["contract_json"], json.loads(m_row["requirements_json"]),
                                                 json.loads(m_row["case_ids_json"]), milestone_id)
        return {
            "feature_id": feature_id,
            "contract": contract_part,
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
        stdout_path: str | Path | None = None,
    ) -> dict[str, Any]:
        """Launch a worker process through the trusted supervisor and record it for the active lease.

        With ``stdout_path`` the worker's stdout is appended to that regular file (created 0600, a symlink is
        refused), its stdin is closed and its stderr is discarded. A caller reads the stream from the file, so an
        unread pipe can never stall the worker. ``supervised_process_exit_status`` reports its exit.
        """
        sup = self.process_supervisor
        if sup is None or not sup.available:
            caps = sup.capabilities() if sup is not None else {"available": False, "reason": "no process supervisor"}
            raise ControllerError("process_supervision_unavailable", "$.process_supervisor",
                                  "available trusted process supervisor (Linux child subreaper)", caps.get("reason"),
                                  category="INFRA_WAIT", retryable=False,
                                  required_action="run the controller on Linux with a ProcessSupervisor; "
                                                  "caller-registered PIDs are never trusted")
        streams: dict[str, Any] = {}
        out_fd: int | None = None
        if stdout_path is not None:
            Path(stdout_path).parent.mkdir(parents=True, exist_ok=True)
            out_fd = os.open(str(stdout_path), os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
            streams = {"stdin": subprocess.DEVNULL, "stdout": out_fd, "stderr": subprocess.DEVNULL}
        intent_id = f"spawn-{sup.instance_id}:{uuid.uuid4()}"  # #826: whose start it is
        may_run = False  # whether a program of this start may still run
        try:
            # #824: committed on its own, before the process exists: a caller that dies from here on leaves it.
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    self._require_active_lease(conn, feature_id, milestone_id, lease_id)
                    self._require_no_other_worker(conn, lease_id, sup.instance_id)
                    conn.execute("INSERT INTO spawn_intents VALUES (?, ?)", (intent_id, lease_id))
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    self._require_active_lease(conn, feature_id, milestone_id, lease_id)
                    f_row = self._require_feature_row(conn, feature_id)
                    command, directory = list(argv), str(cwd or f_row["canonical_worktree"])
                    may_run = True
                    try:
                        proc = sup.spawn(lease_id, command, cwd=directory, env=env, **streams)
                    except Exception as exc:
                        may_run = getattr(exc, "no_process_remains", None) is not True  # #824: only its own word
                        raise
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
                        conn.execute("DELETE FROM spawn_intents WHERE intent_id = ?", (intent_id,))
                        conn.execute("COMMIT")
                    except BaseException:
                        # Never leave an unrecorded supervised writer running. The intent stays (#824): discard
                        # kills the root's group and does not attest that the tree ended.
                        sup.discard(proc)
                        raise
                except Exception:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                    raise
        finally:
            if out_fd is not None:
                os.close(out_fd)
            if not may_run:  # nothing was tried, or the supervisor stated that nothing of the start runs
                # A removal that fails keeps the hold; the start's own error is what the caller gets.
                with contextlib.suppress(sqlite3.Error), self._connect() as conn:
                    conn.execute("DELETE FROM spawn_intents WHERE intent_id = ?", (intent_id,))
        return {"resource_key": r_key, "lease_id": lease_id, "resource_type": "process",
                "resource_id": proc.handle_id, "status": "ACTIVE", "metadata": metadata}

    def _require_no_other_worker(self, conn: sqlite3.Connection, lease_id: str, instance: str) -> None:
        """#826: refuse a second worker while one that another supervisor instance started may live."""
        unrecorded = any(not r["intent_id"].startswith(f"spawn-{instance}:") for r in conn.execute(
            "SELECT intent_id FROM spawn_intents WHERE lease_id = ?", (lease_id,)))
        recorded = any(
            _is_supervised_metadata(r["metadata_json"])
            and json.loads(r["metadata_json"]).get("supervisor_instance") != instance
            for r in conn.execute("SELECT metadata_json FROM owned_resources WHERE lease_id = ? "
                                  "AND resource_type = 'process' AND status = 'ACTIVE'", (lease_id,)))
        if not (unrecorded or recorded):
            return
        how = (f"a worker start of an earlier run is recorded whose own process is not; {_NO_RELEASE}" if unrecorded
               else "an earlier run started a worker that is not recorded as ended; run apipe run again once it has")
        raise ControllerError(
            "lease_worker_may_run", "$.lease_id", "no worker of another run under the lease", lease_id,
            category="INFRA_WAIT", retryable=True,
            required_action=f"lease {lease_id}: no second worker is started: {how}. {_HOLD_PROCEDURE}")

    def lease_nothing_started(self, lease_id: str) -> bool:
        """#826: True only when the controller's record shows that no process was ever started under the lease."""
        with self._connect() as conn:
            return self._nothing_started(conn, lease_id)

    def supervised_process_exit_status(self, lease_id: str, resource_id: str) -> int | None:
        """Exit status of a process this controller's supervisor spawned, ``None`` while it runs.

        Read-only: the process is not reaped and nothing is signalled. A process another supervisor instance
        spawned, or an unknown id, also reports ``None``.
        """
        sup = self.process_supervisor
        return None if sup is None else sup.root_exit_status(lease_id, resource_id)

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
                        head_sha = git_text(worktree, ["rev-parse", "HEAD"]).strip()
                        porcelain = git_text(worktree, ["status", "--porcelain"]).splitlines()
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

    def release_stranded_worker_holds(self, feature_id: str, *, actor: str) -> list[dict[str, Any]]:
        """Release worktree holds whose recorded supervised worker provably ended (#735, #817).

        A hold is a lease whose supervised root belongs to a supervisor instance that no longer exists (a belt or
        controller process that exited). This instance cannot verify such a root, so the ordinary release keeps the
        hold. Two kinds of lease are released: one whose supervised roots are still ACTIVE, and an ended one
        (EXPIRED, FENCED, RELEASED) whose roots are CLEANED as ``terminated_verified`` by that other instance. In
        both, and in a mix of the two, ``prove_root_ended`` and ``prove_belt_ended`` must succeed now for every
        supervised root of the lease; a recorded outcome releases nothing by itself. An ACTIVE lease with a CLEANED
        root and anything incomplete or unknown leave the hold untouched, and ``stranded_hold_notes`` says why.
        One transaction per lease: ACTIVE rows become CLEANED with the proof, already CLEANED rows keep their
        termination record and get the proof beside it (``stranded_release``), a still ACTIVE lease is FENCED (its
        milestone returns to CHECKPOINTED, as at expiry), the feature revision advances and a
        ``RUN_EXITED_WITHOUT_TERMINAL`` event records actor, pid, start time and how the end was proven.
        Returns one entry per released lease.

        #826: a living process that carries the lease's supervision token keeps the hold.

        #824: an ACTIVE lease that was taken over without a worker (or for supervised starts only, #826), with no
        process start recorded for it, is released on the proof that the run holding it ended; its entry has no
        workers. Once such a lease has ended it holds nothing and is not looked at here.
        """
        from .process_supervisor import find_token_holder, prove_belt_ended, prove_root_ended
        self.stranded_hold_notes: list[str] = []  # #817: each hold that is kept, and why
        with self._connect() as conn:
            worktree = self._require_feature_row(conn, feature_id)["canonical_worktree"]
            candidates = [r["lease_id"] for r in conn.execute("SELECT lease_id, canonical_worktree FROM leases")
                          if _worktree_paths_overlap(r["canonical_worktree"], worktree)]
        released: list[dict[str, Any]] = []
        own = getattr(self.process_supervisor, "instance_id", None)
        for lease_id in candidates:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    entry = self._release_stranded_lease(conn, feature_id, lease_id, actor, own, prove_root_ended,
                                                         prove_belt_ended, find_token_holder)
                    conn.execute("COMMIT")
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
            if entry is not None:
                released.append(entry)
        return released

    def _release_stranded_lease(self, conn: sqlite3.Connection, feature_id: str, lease_id: str, actor: str,
                                own: str | None, prove: Any, prove_belt: Any,
                                find_token: Any) -> dict[str, Any] | None:
        lease = conn.execute("SELECT * FROM leases WHERE lease_id = ?", (lease_id,)).fetchone()
        if (lease is None or own is None or self._writers_terminated(lease) or self._stranded_hold_released(conn, lease)
                or self._ended_without_a_start(conn, lease)):
            return None  # nothing is held, or no supervisor to tell its own roots apart

        def keep(why: str) -> None:
            self.stranded_hold_notes.append(f"lease {lease_id}: the worktree hold is kept: {why}")

        rows: list[tuple[sqlite3.Row, dict[str, Any]]] = []
        for row in conn.execute("SELECT * FROM owned_resources WHERE lease_id = ? AND resource_type = 'process' "
                                "ORDER BY created_at, resource_key", (lease_id,)).fetchall():
            try:
                meta = json.loads(row["metadata_json"] or "{}")
            except ValueError:
                meta = None
            if not isinstance(meta, dict):
                return keep(f"incomplete record: resource row {row['resource_key']} has unreadable metadata")
            rows.append((row, meta))
        supervised = [meta for _, meta in rows if meta.get("supervised") is True]
        if any(meta.get("supervisor_instance") == own for meta in supervised):
            return None  # this instance's own root: its ordinary release applies
        started = conn.execute("SELECT 1 FROM spawn_intents WHERE lease_id = ?", (lease_id,)).fetchone() is not None
        if started:  # no recorded process stands for it: the intent of a recorded one is gone
            beside = "besides its recorded worker, " if supervised else ""
            return keep(f"{beside}a worker start is recorded for it whose own process is not (the run ended during "
                        f"that start, or the start failed without showing that nothing of it still runs); "
                        f"{_NO_RELEASE}")
        holder_proof = None
        if lease["status"] == "ACTIVE" and self._nothing_started(conn, lease_id):  # #824: proofs stays empty
            holder = conn.execute("SELECT holder_json FROM takeover_leases WHERE lease_id = ?", (lease_id,)).fetchone()
            holder_proof = prove_belt(json.loads(holder["holder_json"]))
            if holder_proof is None:
                return keep("no worker was started under it, it is still active, and the run that holds it is "
                            "not proven to have ended")
        elif not supervised:
            if lease["status"] == "ACTIVE" and lease["feature_id"] == feature_id:
                return keep("it is still active and no supervised worker is recorded for it (a run may have ended "
                            f"between taking the lease and recording its worker); {_NO_RELEASE}")
            return keep(f"incomplete record: no supervised worker process is recorded for it; {_NO_RELEASE}")
        if len(supervised) != len(rows):
            return keep("incomplete record: a process recorded for it is not a supervised worker")
        if lease["status"] == "ACTIVE":
            if any(row["status"] != "ACTIVE" for row, _ in rows):
                return keep("it is still active although a worker of it is recorded as ended; an active lease is "
                            "released only while all its workers are recorded as running")
        elif lease["status"] not in ("EXPIRED", "FENCED", "RELEASED"):
            return keep(f"incomplete record: unknown lease status {lease['status']!r}")
        proofs: list[tuple[sqlite3.Row, dict[str, Any], dict[str, Any]]] = []
        for row, meta in rows:
            if row["status"] == "CLEANED":
                if not (_verified_end_recorded(meta) or _stranded_release_recorded(meta)):
                    return keep(f"incomplete record: resource row {row['resource_key']} is CLEANED without a "
                                f"complete verified end")
            elif row["status"] != "ACTIVE":
                return keep(f"incomplete record: resource row {row['resource_key']} has status {row['status']!r}")
            proof = prove(meta)
            # The belt process that owns the hold must have ended too, else it may still verify or retry (#735).
            belt_proof = prove_belt(meta) if proof is not None else None
            if proof is None or belt_proof is None:
                return keep(_unproven_reason(meta, root_proven=proof is not None))
            proofs.append((row, meta, {**proof, "belt": belt_proof}))
        carrier = find_token(lease_id)  # #826: a child that left the worker's session and group
        if carrier is not None:
            return keep(f"process pid {carrier} is running and carries the lease's supervision token; "
                        "the hold clears after that process ended")
        pending = self._unfinished_verification(conn, lease["canonical_worktree"])
        if pending:  # #817: the reservation's lapse does not prove that a killed run's verifier ended
            return keep(pending)
        f_row = self._require_feature_row(conn, lease["feature_id"])
        now = time.time()
        for row, meta, proof in proofs:
            release = {"outcome": "foreign_proven_ended", "actor": actor, "proof": proof,
                       "supervisor_instance": meta.get("supervisor_instance"), "released_at": now}
            cleaned_at = row["cleaned_at"]
            if row["status"] == "ACTIVE":
                meta["termination"], cleaned_at = release, now
            elif not _stranded_release_recorded(meta):
                meta["stranded_release"] = release  # #817: beside the original termination record
            conn.execute("UPDATE owned_resources SET status = 'CLEANED', cleaned_at = ?, metadata_json = ? "
                         "WHERE resource_key = ?", (cleaned_at, json.dumps(meta, sort_keys=True), row["resource_key"]))
        if lease["status"] == "ACTIVE":
            conn.execute("UPDATE leases SET status = 'FENCED', fenced_reason = 'stranded_worker_ended' WHERE lease_id = ?",
                         (lease_id,))
            conn.execute("UPDATE milestones SET active_lease_id = NULL, state = CASE WHEN state IN ('LEASED', 'RUNNING') "
                         "THEN 'CHECKPOINTED' ELSE state END WHERE feature_id = ? AND milestone_id = ? "
                         "AND active_lease_id = ?", (lease["feature_id"], lease["milestone_id"], lease_id))
        new_rev = int(f_row["revision"]) + 1
        conn.execute("UPDATE features SET revision = ?, updated_at = ? WHERE feature_id = ?",
                     (new_rev, _now_iso(), lease["feature_id"]))
        state = self._serialize_feature(conn, lease["feature_id"])
        workers = [{"pid": p["pid"], "start_time": p["start_time"], "how": p["how"],
                    "resource_id": r["resource_id"], "belt": p["belt"]} for r, _, p in proofs]
        self._append_journal(
            conn, feature_id=lease["feature_id"], milestone_id=lease["milestone_id"],
            event_type="RUN_EXITED_WITHOUT_TERMINAL",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
            actor_role="controller", run_id=lease["run_id"], lease_id=lease_id,
            expected_revision=f_row["revision"], new_revision=new_rev, source_head_sha=f_row["head_sha"],
            contract_hash=f_row["contract_sha256"], evidence_ids=[],
            idempotency_key="stranded-hold-release-" + str(uuid.uuid4()),
            payload_for_idempotency={"op": "release_stranded_worker_hold", "lease_id": lease_id},
            details={"outcome": "stranded_hold_released", "actor": actor, "workers": workers,
                     "lease_status_before": lease["status"],
                     **({"holder": holder_proof} if holder_proof else {})},
            result_snapshot=state)
        return {"lease_id": lease_id, "feature_id": lease["feature_id"], "workers": workers}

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
        # Read before the write lock is taken: it runs git and reads the policy file.
        trusted = trusted_allowlist(self.root, DEFAULT_CODEX_ALLOWLIST)
        # What the caller asked for: the decision it got (ids, times) is not part of a repeated call.
        idem_payload = {
            "op": "resolve_milestone_routing", "feature_id": feature_id, "milestone_id": milestone_id,
            "risk_scores": risk_scores, "requested_tier": requested_tier, "requested_model": requested_model,
            "requested_provider": requested_provider, "allowlist": allowlist, "user_override": user_override,
            "surfaces": surfaces, "rationale": rationale,
        }
        with self._connect() as conn:
            # One write transaction: stamps are taken under the lock, so they rise with seq (#860).
            conn.execute("BEGIN IMMEDIATE")
            try:
                if idempotency_key:  # inside the write transaction: a concurrent repeat waits, then reads (#820)
                    cached = self._check_idempotency(conn, idempotency_key, idem_payload)
                    if cached is not None:
                        conn.execute("COMMIT")
                        return cached
                feat = self._require_feature_row(conn, feature_id)
                eff_allowlist = narrow_allowlist(trusted, allowlist)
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
                    payload_for_idempotency=idem_payload,
                    details={"selection_id": selection_id},
                    result_snapshot=rec,
                )
                conn.execute(
                    "UPDATE features SET revision = revision + 1, updated_at = ? WHERE feature_id = ?",
                    (now, feature_id),
                )
                conn.execute("COMMIT")
                return rec
            except Exception:
                conn.execute("ROLLBACK")
                raise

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
        key = idempotency_key or f"dispatch-route-{run_id}"
        idem_payload = {"op": "record_dispatch_routing", "feature_id": feature_id, "milestone_id": milestone_id,
                        "routing": routing, "run_id": run_id, "lease_id": lease_id}
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                if self._check_idempotency(conn, key, idem_payload) is not None:
                    conn.execute("COMMIT")
                    return dict(routing)  # the payload matched, so this is the recorded record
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
                    idempotency_key=key,
                    payload_for_idempotency=idem_payload,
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
                conn.execute("COMMIT")
                return dict(routing)
            except Exception:
                conn.execute("ROLLBACK")
                raise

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
                    # the one recorded last, not the newest stamp: the clock can go back (#860)
                    "SELECT * FROM model_selections WHERE feature_id = ? AND milestone_id = ? ORDER BY rowid DESC LIMIT 1",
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
