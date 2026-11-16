"""Receipt-path helper and owned-receipt query equivalence (#187)."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from pathlib import Path

import pytest

from hermes_pipeline import controller as ctrl_mod
from hermes_pipeline.acceptance_executor import verify_artifacts


def test_receipt_path_helper_accepts_a_plain_path_and_refuses_a_symlinked_parent(tmp_path):
    worktree = tmp_path / "wt"
    (worktree / ".hermes").mkdir(parents=True)
    rec = worktree / ".hermes" / "artifacts" / "controller" / "M1-x.json"
    ctrl_mod._require_safe_receipt_path(worktree, rec)
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (worktree / ".hermes" / "artifacts").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("directory symlinks are unavailable")
    with pytest.raises(ctrl_mod.ControllerError) as denied:
        ctrl_mod._require_safe_receipt_path(worktree, rec)
    assert denied.value.code == "artifact_verification_failed"
    assert denied.value.category == "SECURITY_INCIDENT"


def _reference_owned_receipt_paths(conn, feature):
    """The pre-#187 implementation: one evidence query per journal event."""
    entries = conn.execute(
        "SELECT milestone_id, details_json FROM journal_events WHERE feature_id = ? AND event_type = 'MILESTONE_VERIFIED'",
        (feature["feature_id"],),
    ).fetchall()
    paths: set[str] = set()
    for entry in entries:
        try:
            details = json.loads(entry["details_json"])
            marker = details.get("controller_generated_artifacts")
            evidence = conn.execute(
                "SELECT artifacts_json FROM evidence_records WHERE feature_id = ? AND milestone_id = ? AND evidence_id = ?",
                (feature["feature_id"], entry["milestone_id"], details.get("evidence_id")),
            ).fetchone()
            if evidence is None or not isinstance(marker, list) or marker != json.loads(evidence["artifacts_json"]):
                continue
            generated = ctrl_mod._generated_receipt_paths(entry["milestone_id"], marker, None)
            if generated:
                verify_artifacts(Path(feature["canonical_worktree"]), marker)
                paths.update(generated)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
    return paths


def _seed(conn, worktree: Path, n: int):
    rows_j, rows_e = [], []
    for i in range(n):
        mid = f"M{i % 7}"
        rel = f".hermes/artifacts/controller/{mid}-{i:08x}-0000-0000-0000-000000000000.json"
        body = json.dumps({"i": i}).encode()
        (worktree / rel).parent.mkdir(parents=True, exist_ok=True)
        if i % 5 != 0:  # every 5th receipt file is missing: must be skipped
            (worktree / rel).write_bytes(body)
        digest = hashlib.sha256(body).hexdigest() if i % 11 else "0" * 64  # some mismatching
        art = [{"path": rel, "sha256": digest}]
        marker = art if i % 13 else [{"path": "other", "sha256": "0" * 64}]  # some marker mismatches
        eid = f"ev{i}"
        rows_e.append((eid, "f1", mid, "r", "h", 0, "c", "h", "f", "r", "s", "run", "unit", "e", "[]", "[]", 0,
                       json.dumps(art), 1, "now"))
        details = {"evidence_id": eid, "controller_generated_artifacts": marker}
        if i % 17 == 0:
            details = {"controller_generated_artifacts": marker}  # no evidence id
        rows_j.append((f"ev-{i}", "f1", mid, "MILESTONE_VERIFIED", "t", "a", None, None, 0, 0, None, None, "[]",
                       f"k{i}", "p", json.dumps(details), "{}"))
    rows_j.append(("bad", "f1", "M1", "MILESTONE_VERIFIED", "t", "a", None, None, 0, 0, None, None, "[]",
                   "kbad", "p", "not json", "{}"))
    conn.executemany("INSERT INTO evidence_records VALUES (" + ",".join("?" * 20) + ")", rows_e)
    conn.executemany(
        "INSERT INTO journal_events (event_id, feature_id, milestone_id, event_type, occurred_at, actor_role, run_id, "
        "lease_id, expected_revision, new_revision, source_head_sha, contract_hash, evidence_ids_json, idempotency_key, "
        "payload_sha256, details_json, result_snapshot_json) VALUES (" + ",".join("?" * 17) + ")", rows_j)


def test_owned_receipt_paths_match_the_per_event_query_on_many_receipts(tmp_path):
    worktree = tmp_path / "wt"
    worktree.mkdir()
    ctrl = ctrl_mod.Controller(tmp_path / "c.db")
    with ctrl._connect() as conn:
        _seed(conn, worktree, 600)
        feature = {"feature_id": "f1", "canonical_worktree": str(worktree)}
        t0 = time.perf_counter()
        expected = _reference_owned_receipt_paths(conn, feature)
        t_ref = time.perf_counter() - t0
        t0 = time.perf_counter()
        actual = ctrl._owned_receipt_paths(conn, feature)
        t_new = time.perf_counter() - t0
        assert expected, "fixture must produce owned receipts"
        assert len(expected) < 600, "fixture must also produce skipped receipts"
        assert actual == expected
        print(f"reference={t_ref:.4f}s new={t_new:.4f}s")
