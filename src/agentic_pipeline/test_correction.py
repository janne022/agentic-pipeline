"""Test-correction requests for the protected acceptance set (#149 PR 2).

A protected test can be genuinely wrong. A worker then files a correction
request naming the protected paths (and case ids) and the hash of the exact
diff it proposes. An independent approver approves that request; the approval
is bound to the diff hash and the contract hash it reviewed, so any later
change to either makes it stale and the weakening findings are refused again.

Identity is a name string, NOT authenticated (owner decision D1, 2026-11-16).
The checks catch self-approval and honest mistakes, not a caller who lies
about who it is. The fields stay plain strings so an authenticated identity
can replace them later.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable

from ._controller_git import run_git
from .protected_set import Finding

SCHEMA = """
CREATE TABLE IF NOT EXISTS test_corrections (
    correction_id INTEGER PRIMARY KEY AUTOINCREMENT,
    feature_id TEXT NOT NULL,
    requester TEXT NOT NULL,
    reason TEXT NOT NULL,
    paths_json TEXT NOT NULL,
    case_ids_json TEXT NOT NULL,
    diff_hash TEXT NOT NULL,
    contract_hash TEXT NOT NULL,
    status TEXT NOT NULL,
    approver TEXT,
    requested_at TEXT NOT NULL,
    approved_at TEXT
);
"""


def _binary_files_in(text: bytes) -> bool:
    return any(ln.startswith(b"Binary files ") and ln.rstrip(b"\r").endswith(b" differ")
               for ln in text.split(b"\n"))


def correction_diff_hash(worktree: Any, base_sha: str, paths: Iterable[str]) -> str:
    """sha256 of the ``-U0`` diff ``base_sha``..HEAD restricted to ``paths``.

    The diff is taken with ``--no-textconv``, so a textconv driver cannot show the
    same text for two contents. For a diff that holds ``Binary files ... differ`` (a
    file marked ``binary`` or ``-diff``, or with a NUL) that text carries only
    abbreviated blob ids, which ``core.abbrev`` can cut to 4 hex digits, and two
    contents can share them; the hash then covers ``git diff --binary --full-index``
    instead (the whole content, full ids), with a prefix that no plain diff has.
    A plain text diff without a textconv driver gives the hash it always gave, so a
    request open before this change stays valid; a request whose diff had a binary
    file or ran through a textconv driver is stale and is refused as such, to be
    requested again.
    """
    if not base_sha or base_sha.startswith("-"):
        raise ValueError("invalid base revision")
    ordered = sorted(set(paths))
    if not ordered or any(not p or p.startswith("-") for p in ordered):
        raise ValueError("invalid paths")
    common = ["diff", "--no-renames", "--no-ext-diff", "--no-textconv"]
    tail = [base_sha, "HEAD", "--", *ordered]
    text = run_git(worktree, [*common, "-U0", *tail], check=True).stdout
    if _binary_files_in(text):
        text = b"full-index-binary\0" + run_git(
            worktree, [*common, "--binary", "--full-index", "-U0", *tail], check=True).stdout
    return hashlib.sha256(text).hexdigest()


OPEN_STATUS = "REQUESTED"
STATUSES = (OPEN_STATUS, "APPROVED", "REJECTED")


def correction_view(row: Any) -> dict[str, Any]:
    """One ``test_corrections`` row as plain JSON (no secrets live in the table)."""
    return {
        "correction_id": row["correction_id"], "feature_id": row["feature_id"], "status": row["status"],
        "requester": row["requester"], "reason": row["reason"], "paths": json.loads(row["paths_json"]),
        "case_ids": json.loads(row["case_ids_json"]), "diff_hash": row["diff_hash"],
        "contract_hash": row["contract_hash"], "approver": row["approver"],
        "requested_at": row["requested_at"], "approved_at": row["approved_at"],
    }


def list_corrections(conn: Any, feature_id: str, *, open_only: bool = False) -> list[dict[str, Any]]:
    """Corrections of a feature in request order; ``open_only`` keeps those still awaiting a decision.

    ``conn`` needs ``row_factory = sqlite3.Row``. Reads only.
    """
    sql = "SELECT * FROM test_corrections WHERE feature_id = ?"
    params: list[Any] = [feature_id]
    if open_only:
        sql += " AND status = ?"
        params.append(OPEN_STATUS)
    return [correction_view(r) for r in conn.execute(sql + " ORDER BY correction_id", params)]


def clean_strings(value: Any) -> list[str] | None:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        return None
    return sorted({v.strip() for v in value})


def row_covers(row: Any, finding: Finding) -> bool:
    """True when the approved correction row names this finding's path (and case ids)."""
    if finding.path not in json.loads(row["paths_json"]):
        return False
    if finding.mode == "narrowed_case_ids":
        return {s.strip() for s in finding.detail.split(",")} <= set(json.loads(row["case_ids_json"]))
    return True


def uncovered(findings: list[Finding], rows: Iterable[Any]) -> list[Finding]:
    """Findings not covered by any currently valid approved correction."""
    rows = list(rows)
    return [f for f in findings if not any(row_covers(r, f) for r in rows)]
