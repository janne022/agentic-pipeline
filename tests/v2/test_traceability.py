"""Read-only requirement-to-evidence ledger (#150 PR 1)."""
from __future__ import annotations

import contextlib
import hashlib
import json
import sqlite3
from pathlib import Path

import pytest

from agentic_pipeline.cli import main
from agentic_pipeline.controller import Controller
from agentic_pipeline.traceability import TraceError, build_ledger

HEAD = "1" * 40
SHA = "a" * 64
FEATURE = "feat-trace"


def _contract(reqs: dict[str, str]) -> dict:
    return {
        "id": FEATURE, "version": 1, "contract_sha256": SHA,
        "requirements": [{"id": r, "description": r, "assurance": []} for r in reqs],
        "coverage": [{"requirement_id": r, "case_ids": [c], "layer": "unit"} for r, c in reqs.items()],
        "milestones": [{"id": "M1", "requirements": list(reqs), "case_ids": list(reqs.values())}],
    }


def _seed(tmp_path: Path, reqs: dict[str, str]) -> tuple[Path, Path]:
    db = tmp_path / "c.db"
    Controller(db)
    work = tmp_path / "wt"
    work.mkdir()
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO features (feature_id, repository, worktree_path, canonical_worktree, branch, base_sha,"
            " head_sha, feature_state, qa_state, ci_state, contract_version, contract_sha256, contract_json,"
            " created_at, updated_at) VALUES (?, 'r', ?, ?, 'b', ?, ?, 'ACTIVE', 'NONE', 'NONE', 2, ?, ?, 't', 't')",
            (FEATURE, str(work), str(work), "0" * 40, HEAD, SHA, json.dumps(_contract(reqs))))
    return db, work


def _evidence(db: Path, work: Path, eid: str, case: str, *, head: str = HEAD, contract: str = SHA,
              write_artifact: bool = True, tamper: bool = False, exit_code: int = 0) -> None:
    body = b"receipt " + eid.encode()
    rel = f"{eid}.json"
    if write_artifact:
        (work / rel).write_bytes(body + (b"x" if tamper else b""))
    row = [{"path": rel, "sha256": hashlib.sha256(body).hexdigest()}]
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(
            "INSERT INTO evidence_records VALUES (?, ?, 'M1', 'r', ?, 0, ?, ?, ?, ?, ?, 'run', 'unit', 'env', '[]', ?, ?, ?, 1, 't')",
            (eid, FEATURE, head, contract, SHA, SHA, SHA, SHA, json.dumps([case]), exit_code, json.dumps(row)))


def _states(db: Path) -> dict[str, str]:
    return {r["requirement_id"]: r["state"] for r in build_ledger(db, FEATURE)["requirements"]}


def test_complete_chain_is_verified(tmp_path):
    db, work = _seed(tmp_path, {"R1": "case-1"})
    _evidence(db, work, "ev-1", "case-1")
    ledger = build_ledger(db, FEATURE)
    assert _states(db) == {"R1": "verified"}
    assert ledger["requirements"][0]["cases"][0]["receipts"][0]["evidence_id"] == "ev-1"
    assert ledger["contract_version"] == 2 and ledger["summary"]["verified"] == 1


def test_orphan_requirement_is_missing(tmp_path):
    db, work = _seed(tmp_path, {"R1": "case-1", "R2": "case-2"})
    _evidence(db, work, "ev-1", "case-1")
    assert _states(db) == {"R1": "verified", "R2": "missing"}


def test_stale_head(tmp_path):
    db, work = _seed(tmp_path, {"R1": "case-1"})
    _evidence(db, work, "ev-1", "case-1", head="2" * 40)
    assert _states(db) == {"R1": "stale"}


def test_stale_contract_version(tmp_path):
    db, work = _seed(tmp_path, {"R1": "case-1"})
    _evidence(db, work, "ev-1", "case-1", contract="b" * 64)
    assert _states(db) == {"R1": "stale"}


@pytest.mark.parametrize("kwargs", [{"write_artifact": False}, {"tamper": True}, {"exit_code": 1}])
def test_forged_link_is_unsupported_not_verified(tmp_path, kwargs):
    db, work = _seed(tmp_path, {"R1": "case-1"})
    _evidence(db, work, "ev-1", "case-1", **kwargs)
    assert _states(db) == {"R1": "unsupported"}


def test_receipt_from_unrelated_milestone_is_unsupported(tmp_path):
    db, work = _seed(tmp_path, {"R1": "case-1"})
    _evidence(db, work, "ev-1", "case-1")
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE evidence_records SET milestone_id = 'OTHER'")
    assert _states(db) == {"R1": "unsupported"}


def test_unknown_feature_and_missing_db_fail_closed(tmp_path):
    db, _ = _seed(tmp_path, {"R1": "case-1"})
    with pytest.raises(TraceError):
        build_ledger(db, "nope")
    with pytest.raises(TraceError):
        build_ledger(tmp_path / "absent.db", FEATURE)


def test_cli_distinguishes_four_states_and_is_read_only(tmp_path, capsys):
    db, work = _seed(tmp_path, {"R1": "c1", "R2": "c2", "R3": "c3", "R4": "c4"})
    _evidence(db, work, "ev-1", "c1")
    _evidence(db, work, "ev-3", "c3", head="2" * 40)
    _evidence(db, work, "ev-4", "c4", tamper=True)
    before = db.read_bytes()
    assert main(["trace", FEATURE, "--db", str(db), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert {r["requirement_id"]: r["state"] for r in data["requirements"]} == {
        "R1": "verified", "R2": "missing", "R3": "stale", "R4": "unsupported"}
    assert main(["trace", FEATURE, "--db", str(db)]) == 0
    text = capsys.readouterr().out
    for word in ("VERIFIED", "MISSING", "STALE", "UNSUPPORTED"):
        assert word in text
    assert db.read_bytes() == before
    assert main(["trace", "nope", "--db", str(db)]) == 2


def test_older_head_receipt_with_changed_artifacts_is_stale_not_unsupported(tmp_path):
    db, work = _seed(tmp_path, {"R1": "case-1"})
    _evidence(db, work, "ev-1", "case-1", head="2" * 40, tamper=True)
    assert _states(db) == {"R1": "stale"}


def test_symlinked_artifact_path_is_unsupported(tmp_path):
    db, work = _seed(tmp_path, {"R1": "case-1"})
    _evidence(db, work, "ev-1", "case-1")
    real = work / "ev-1.json"
    moved = tmp_path / "outside.json"
    real.rename(moved)
    try:
        real.symlink_to(moved)
    except OSError:
        pytest.skip("symlinks unavailable")
    assert _states(db) == {"R1": "unsupported"}


def test_receipt_from_another_feature_does_not_count(tmp_path):
    db, work = _seed(tmp_path, {"R1": "case-1"})
    _evidence(db, work, "ev-1", "case-1")
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE evidence_records SET feature_id = 'other-feature'")
    assert _states(db) == {"R1": "missing"}


def test_check_flag_exits_nonzero_unless_all_verified(tmp_path, capsys):
    db, work = _seed(tmp_path, {"R1": "c1", "R2": "c2"})
    _evidence(db, work, "ev-1", "c1")
    assert main(["trace", FEATURE, "--db", str(db), "--check"]) == 1
    _evidence(db, work, "ev-2", "c2")
    assert main(["trace", FEATURE, "--db", str(db), "--check"]) == 0
    capsys.readouterr()


# --- enforcement at final-QA admission and release evaluation (#150 PR 2) ---

def _final_qa(db: Path):
    ctrl = Controller(db)
    with contextlib.closing(sqlite3.connect(db)) as conn:
        rev = conn.execute("SELECT revision FROM features WHERE feature_id = ?", (FEATURE,)).fetchone()[0]
    return ctrl, ctrl.request_final_qa(FEATURE, head_sha=HEAD, pr_number=1, expected_revision=rev,
                                       idempotency_key="fq-1")


def _trace_reasons(reasons: list[str]) -> list[str]:
    return [r for r in reasons if r.startswith("TRACEABILITY_")]


def test_feature_with_missing_link_cannot_be_reported_complete(tmp_path):
    db, work = _seed(tmp_path, {"R1": "case-1", "R2": "case-2"})
    _evidence(db, work, "ev-1", "case-1")
    ctrl, res = _final_qa(db)
    assert res["admitted"] is False
    assert _trace_reasons(res["reasons"]) == ["TRACEABILITY_INCOMPLETE:R2:missing"]
    rel = ctrl.evaluate_release(FEATURE, expected_head_sha=HEAD)
    assert rel["eligible"] is False
    assert _trace_reasons(rel["reasons"]) == ["TRACEABILITY_INCOMPLETE:R2:missing"]


def test_stale_head_and_unsupported_block_completion(tmp_path):
    db, work = _seed(tmp_path, {"R1": "c1", "R2": "c2"})
    _evidence(db, work, "ev-1", "c1", head="2" * 40)
    _evidence(db, work, "ev-2", "c2", tamper=True)
    _, res = _final_qa(db)
    assert _trace_reasons(res["reasons"]) == ["TRACEABILITY_INCOMPLETE:R1:stale,R2:unsupported"]


def test_all_verified_has_no_traceability_refusal_and_list_is_bounded(tmp_path):
    db, work = _seed(tmp_path, {"R1": "c1"})
    _evidence(db, work, "ev-1", "c1")
    ctrl, res = _final_qa(db)
    assert _trace_reasons(res["reasons"]) == []
    assert _trace_reasons(ctrl.evaluate_release(FEATURE, expected_head_sha=HEAD)["reasons"]) == []
    many = {f"R{i}": f"c{i}" for i in range(30)}
    from agentic_pipeline.traceability import unverified_requirements
    ledger = {"requirements": [{"requirement_id": r, "state": "missing"} for r in many]}
    out = unverified_requirements(ledger)
    assert len(out) == 21 and out[-1] == "...+10 more"


def test_malformed_case_ids_json_is_refused_cleanly(tmp_path):
    db, work = _seed(tmp_path, {"R1": "c1"})
    _evidence(db, work, "ev-1", "c1")
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE evidence_records SET case_ids_json = '{not json'")
    _, res = _final_qa(db)
    assert res["admitted"] is False
    assert _trace_reasons(res["reasons"]) == ["TRACEABILITY_UNREADABLE:JSONDecodeError"]


def test_final_qa_head_mismatch_is_not_admitted_and_ledger_follows_feature_head(tmp_path):
    db, work = _seed(tmp_path, {"R1": "c1"})
    _evidence(db, work, "ev-1", "c1")
    ctrl = Controller(db)
    with contextlib.closing(sqlite3.connect(db)) as conn:
        rev = conn.execute("SELECT revision FROM features WHERE feature_id = ?", (FEATURE,)).fetchone()[0]
    res = ctrl.request_final_qa(FEATURE, head_sha="2" * 40, pr_number=1, expected_revision=rev,
                                idempotency_key="fq-mismatch")
    assert res["admitted"] is False
    # the ledger is read at the feature row's head, not the caller-supplied head
    assert _trace_reasons(res["reasons"]) == []
    # moving the feature row's head makes the recorded receipt stale
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE features SET head_sha = ? WHERE feature_id = ?", ("2" * 40, FEATURE))
    assert _states(db) == {"R1": "stale"}
