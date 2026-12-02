"""Spec-verification verdict records (#148 PR 1).

A verdict is the independent spec-verifier's judgement of one approved
contract. It is bound to the contract hash, schema_version and contract
version it reviewed; any contract change makes it stale. Dispatch needs an
ACCEPTED verdict for the CURRENT contract.

Identity is a name string compared case-insensitively. It is NOT
authenticated (owner decision D1, 2026-11-16): the checks catch honest
mistakes and self-review, not a caller who lies about who it is. The
fields stay plain strings so an authenticated identity can replace them.

Contracts whose schema_version is not 2 are not gated: ``approve_contract``
has refused them since #147 PR 1, so only rows approved before that change
can have one, and gating them would strand in-flight features. They are
reported as ``not_gated`` rather than treated as verified.
"""
from __future__ import annotations

import json
from typing import Any

GATED_SCHEMA_VERSION = 2
VERDICTS = ("ACCEPTED", "REJECTED", "INCONCLUSIVE")

SCHEMA = """
CREATE TABLE IF NOT EXISTS spec_verifications (
    verification_id INTEGER PRIMARY KEY AUTOINCREMENT,
    feature_id TEXT NOT NULL,
    contract_hash TEXT NOT NULL,
    schema_version INTEGER NOT NULL,
    contract_version INTEGER NOT NULL,
    verifier TEXT NOT NULL,
    planner TEXT NOT NULL,
    verdict TEXT NOT NULL,
    findings_json TEXT NOT NULL,
    recorded_at TEXT NOT NULL
);
"""


def contract_schema_version(contract_json: str | None) -> int | None:
    """schema_version of a stored contract, or None when absent/unparseable."""
    try:
        value = json.loads(contract_json or "null").get("schema_version")
    except (ValueError, AttributeError):
        return None
    return value if type(value) is int else None


def requires_verdict(contract_json: str | None) -> bool:
    return contract_schema_version(contract_json) == GATED_SCHEMA_VERSION


def clean_name(value: Any) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


def validate_verdict(verdict: Any, findings: Any) -> str | None:
    """Return a refusal code, or None when the verdict and findings are well formed."""
    if verdict not in VERDICTS:
        return "invalid_spec_verdict"
    if not isinstance(findings, list) or not all(isinstance(f, str) and f.strip() for f in findings):
        return "invalid_spec_findings"
    if verdict != "ACCEPTED" and not findings:
        return "spec_findings_required"
    return None


def conflicting_roles(verifier: str, *, planner: str, approver: str | None, workers: set[str]) -> list[str]:
    """Roles the verifier would also hold: planner, contract approver, implementers."""
    name = verifier.strip().casefold()
    out = []
    if name == planner.strip().casefold():
        out.append("planner")
    if approver is not None and name == approver.strip().casefold():
        out.append("contract_approver")
    if name in {w.strip().casefold() for w in workers}:
        out.append("implementer")
    return out


def asvs_evidence(contract_json: str | None) -> dict[str, Any] | None:
    """In-scope ASVS categories a contract declares, for the verification record.

    None when the contract declares no ASVS scope. Coverage intent, not
    certification: the list says what the plan claims to cover, not that it passes.
    """
    from . import asvs

    from .testing_contracts import asvs_mapped_case_ids

    try:
        contract = json.loads(contract_json or "null")
        decl = contract.get("asvs")
    except (ValueError, AttributeError):
        return None
    if not isinstance(decl, dict) or not isinstance(decl.get("in_scope"), list):
        return None
    cats = [c for c in decl["in_scope"] if isinstance(c, str)]
    cases = asvs_mapped_case_ids(contract)
    note = (f"ASVS {decl.get('version')} in-scope categories ({asvs.DISCLAIMER}): {', '.join(cats)}; "
            f"mapped cases (no evidence can exist at spec verification): {', '.join(cases) or 'none'}")
    return {"version": decl.get("version"), "in_scope": cats, "case_ids": cases, "note": note}
