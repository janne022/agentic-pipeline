"""Read-only requirement-to-evidence traceability ledger (#150, PR 1).

Joins each requirement of a feature's testing contract to its acceptance cases
and to the evidence receipts that name those cases. A link is only ``verified``
when the receipt itself checks out: the recorded head and contract hash match the
feature, the receipt is clean and successful, and its artifact digests match
the bytes in the feature worktree. Rows are never trusted on their own.

States per case link and per requirement:
  verified     a receipt for the case passes every check
  stale        a receipt is intact but was recorded at another head/contract
  missing      no receipt names the case (or the requirement has no case)
  unsupported  receipts name the case but none verifies (forged or broken)
A requirement takes the worst state of its cases.

This module only reads; it never writes the DB or the worktree.
"""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from .acceptance_executor import verify_artifacts

STATES = ("verified", "missing", "stale", "unsupported")
_SEVERITY = {"verified": 0, "stale": 1, "missing": 2, "unsupported": 3}


class TraceError(ValueError):
    pass


def _receipt_state(row: sqlite3.Row, feature: sqlite3.Row, milestones: set[str]) -> tuple[str, str]:
    """Classify one evidence row against the feature; returns (state, reason)."""
    try:
        artifacts = json.loads(row["artifacts_json"])
    except ValueError:
        return "unsupported", "artifacts_json is not JSON"
    if not isinstance(artifacts, list) or not artifacts:
        return "unsupported", "no artifacts recorded"
    if row["milestone_id"] not in milestones:
        return "unsupported", "receipt milestone does not own this requirement"
    if row["repository"] != feature["repository"]:
        return "unsupported", "repository differs"
    if row["dirty"] or row["exit_code"] != 0:
        return "unsupported", "receipt is dirty or not a success"
    # Moved head/contract is checked before the digests: a later run legitimately
    # overwrites the old artifacts, which makes the old receipt stale, not forged.
    if row["head_sha"] != feature["head_sha"]:
        return "stale", "recorded head moved"
    if row["contract_sha256"] != feature["contract_sha256"]:
        return "stale", "contract version moved"
    if not row["valid"]:
        return "stale", "receipt invalidated"
    try:
        verify_artifacts(Path(feature["canonical_worktree"]), artifacts)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return "unsupported", f"artifact digest check failed: {exc}"
    return "verified", ""


def build_ledger(db_path: str | Path, feature_id: str) -> dict[str, Any]:
    path = Path(db_path)
    if not path.is_file():
        raise TraceError(f"controller database not found: {path}")
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        return ledger_from_connection(conn, feature_id)
    finally:
        conn.close()


def ledger_from_connection(conn: sqlite3.Connection, feature_id: str) -> dict[str, Any]:
    """Build the ledger from an open connection (``row_factory = sqlite3.Row``); only SELECTs."""
    try:
        feature = conn.execute("SELECT * FROM features WHERE feature_id = ?", (feature_id,)).fetchone()
        if feature is None:
            raise TraceError(f"unknown feature: {feature_id}")
        contract = json.loads(feature["contract_json"] or "{}")
        evidence = conn.execute("SELECT * FROM evidence_records WHERE feature_id = ?", (feature_id,)).fetchall()
    except (sqlite3.Error, ValueError) as exc:
        if isinstance(exc, TraceError):
            raise
        raise TraceError(f"cannot read controller database: {exc}") from exc
    cases_of: dict[str, list[str]] = {}
    for row in contract.get("coverage", []):
        known = cases_of.setdefault(row["requirement_id"], [])
        known.extend(c for c in row["case_ids"] if c not in known)
    owners: dict[str, set[str]] = {}
    for milestone in contract.get("milestones", []):
        for req in milestone.get("requirements", []):
            owners.setdefault(req, set()).add(milestone["id"])
    requirements = []
    for req in contract.get("requirements", []):
        rid = req["id"]
        links = []
        for case in cases_of.get(rid, []):
            receipts = []
            for row in evidence:
                if case in json.loads(row["case_ids_json"]):
                    state, reason = _receipt_state(row, feature, owners.get(rid, set()))
                    receipts.append({"evidence_id": row["evidence_id"], "state": state, "reason": reason,
                                     "head_sha": row["head_sha"], "contract_sha256": row["contract_sha256"]})
            states = {r["state"] for r in receipts}
            state = ("verified" if "verified" in states else "stale" if "stale" in states
                     else "unsupported" if states else "missing")
            links.append({"case_id": case, "state": state, "receipts": receipts})
        state = max((link["state"] for link in links), key=_SEVERITY.__getitem__, default="missing")
        requirements.append({"requirement_id": rid, "state": state, "cases": links})
    summary = {s: sum(1 for r in requirements if r["state"] == s) for s in STATES}
    return {"feature_id": feature_id, "head_sha": feature["head_sha"],
            "contract_version": feature["contract_version"], "contract_sha256": feature["contract_sha256"],
            "requirements": requirements, "summary": summary}


def render_text(ledger: dict[str, Any]) -> str:
    lines = [f"feature {ledger['feature_id']} head {ledger['head_sha']} "
             f"contract v{ledger['contract_version']} {ledger['contract_sha256']}"]
    for req in ledger["requirements"]:
        lines.append(f"{req['state'].upper():12} {req['requirement_id']}")
        for link in req["cases"]:
            lines.append(f"  {link['state']:12} {link['case_id']}")
            for rec in link["receipts"]:
                lines.append(f"    {rec['state']:10} {rec['evidence_id']} {rec['reason']}".rstrip())
        if not req["cases"]:
            lines.append("  (no acceptance case)")
    lines.append("summary " + " ".join(f"{s}={ledger['summary'][s]}" for s in STATES))
    return "\n".join(lines)



def unverified_requirements(ledger: dict[str, Any], limit: int = 20) -> list[str]:
    """``"<id>:<state>"`` for requirements that are not verified; bounded to ``limit`` plus a count marker."""
    bad = [f"{r['requirement_id']}:{r['state']}" for r in ledger["requirements"] if r["state"] != "verified"]
    return bad[:limit] + ([f"...+{len(bad) - limit} more"] if len(bad) > limit else [])
