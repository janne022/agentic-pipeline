"""Run trace, intervention log and station report (#265 phase 0b)."""
from __future__ import annotations

import contextlib
import json
import re
import sqlite3
from pathlib import Path

import pytest

from agentic_pipeline import run_trace
from agentic_pipeline.cli import main
from agentic_pipeline.controller import Controller, ControllerError

_PKG = Path(run_trace.__file__).parent
SRC_FILES = [_PKG / "controller.py", *sorted(_PKG.glob("_controller_*.py"))]
HEAD = "a" * 40


def _db(tmp_path: Path, feature: str = "feat-a") -> Path:
    db = tmp_path / "c.db"
    work = tmp_path / f"wt-{feature}"
    work.mkdir()
    Controller(db).create_feature(feature, repository="r", worktree_path=str(work), branch="b",
                                  base_sha=HEAD, idempotency_key=f"create-{feature}")
    return db


def _note(db: Path, *args: str, feature: str = "feat-a") -> int:
    return main(["run-trace", "--db", str(db), "note", "--feature", feature, *args])


def _events(db: Path) -> list[sqlite3.Row]:
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute("SELECT * FROM journal_events ORDER BY seq").fetchall()


def test_every_emitted_event_type_is_mapped():
    text = "\n".join(p.read_text(encoding="utf-8") for p in SRC_FILES)
    emitted = set(re.findall(r'event_type\s*=\s*"([A-Z][A-Z_]+)"', text))
    assert len(emitted) >= 20  # the regex still sees the emit sites
    missing = emitted - set(run_trace.EVENT_STATIONS)
    assert not missing, f"map these new controller events to a station in run_trace.EVENT_STATIONS: {sorted(missing)}"
    assert set(run_trace.EVENT_STATIONS.values()) <= set(run_trace.STATIONS)
    assert run_trace.station_for_event("SOMETHING_NEW") == "unknown"


def test_note_is_journaled_append_only_and_replays(tmp_path, capsys):
    db = _db(tmp_path)
    before = Controller(db).list_events("feat-a")
    assert _note(db, "--kind", "intervention", "--station", "worker", "--reason", "fixed a lint by hand") == 0
    out = json.loads(capsys.readouterr().out)
    assert out["recorded"] is True
    events = _events(db)
    assert [e["event_type"] for e in events][-1] == "RUN_TRACE_NOTE"
    assert len(events) == len(before) + 1
    assert Controller(db).verify_journal_replay("feat-a") is True
    # same content is a replay, not a second record
    assert _note(db, "--kind", "intervention", "--station", "worker", "--reason", "fixed a lint by hand") == 0
    assert len(_events(db)) == len(before) + 1
    # explicit new key records the same words again; earlier rows are untouched
    first = _events(db)[-1]["event_id"]
    assert _note(db, "--kind", "intervention", "--station", "worker", "--reason", "fixed a lint by hand",
                 "--idempotency-key", "again") == 0
    assert len(_events(db)) == len(before) + 2 and _events(db)[len(before)]["event_id"] == first
    assert Controller(db).verify_journal_replay("feat-a") is True


def test_note_idempotency_conflict_and_validation(tmp_path, capsys):
    db = _db(tmp_path)
    assert _note(db, "--kind", "observation", "--station", "ci", "--reason", "one", "--idempotency-key", "k") == 0
    assert _note(db, "--kind", "observation", "--station", "ci", "--reason", "two", "--idempotency-key", "k") == 1
    assert "idempotency_payload_conflict" in capsys.readouterr().err
    with pytest.raises(run_trace.RunTraceError):
        run_trace.normalize_note(kind="intervention", station="nonsense", reason="x")
    with pytest.raises(run_trace.RunTraceError):
        run_trace.normalize_note(kind="defect", station="gate:Bad Name", reason="x")
    with pytest.raises(run_trace.RunTraceError):
        run_trace.normalize_note(kind="defect", station="worker", reason="  ")
    with pytest.raises(run_trace.RunTraceError):
        run_trace.normalize_note(kind="defect", station="worker", reason="x", found_at="elsewhere")
    assert _note(db, "--kind", "defect", "--station", "nowhere", "--reason", "x") == 2


def test_note_unknown_feature_is_refused(tmp_path):
    db = _db(tmp_path)
    with pytest.raises(ControllerError) as err:
        Controller(db).record_run_trace_note(
            "nope", note=run_trace.normalize_note(kind="observation", station="ci", reason="r"), idempotency_key="z")
    assert err.value.code == "feature_not_found"


def _seed_trial(db: Path) -> None:
    assert _note(db, "--kind", "defect", "--station", "spec-verification", "--found-at", "qa-review",
                 "--reason", "ambiguous requirement shipped", "--ref", "PR#9", "--code", "spec_ambiguous") == 0
    assert _note(db, "--kind", "defect", "--station", "gate:secrets", "--found-at", "gate:secrets",
                 "--reason", "caught where expected") == 0
    assert _note(db, "--kind", "defect", "--station", "planner-contract", "--found-at", "worker",
                 "--reason", "missing milestone") == 0
    assert _note(db, "--kind", "intervention", "--station", "worker", "--reason", "hand edit") == 0
    assert _note(db, "--kind", "intervention", "--station", "ci", "--reason", "reran job") == 0


def test_report_summary_counts_found_late(tmp_path):
    db = _db(tmp_path)
    _seed_trial(db)
    rep = run_trace.build_report(db, "feat-a")
    s = rep["summary"]
    assert s["interventions_by_station"] == {"ci": 1, "worker": 1}
    assert s["defects_by_escaping_station"] == {"gate:secrets": 1, "planner-contract": 1, "spec-verification": 1}
    assert s["defects_by_found_at"] == {"gate:secrets": 1, "qa-review": 1, "worker": 1}
    assert s["defects_found_late"] == 2  # qa-review and worker are both later than their escaping stations
    assert s["refusals_by_code"] == {"spec_ambiguous": 1}
    assert s["gates_recorded"] == {"gate:secrets": 1}
    assert s["unmapped_event_types"] == {}
    labels = [e["label"] for e in rep["timeline"]]
    assert labels[0] == "FEATURE_CREATED" and "RUN_TRACE_NOTE" in labels


def test_report_is_deterministic_text_and_json(tmp_path, capsys):
    db = _db(tmp_path)
    _seed_trial(db)
    capsys.readouterr()
    runs = []
    for flag in ([], ["--json"]):
        for _ in range(2):
            assert main(["run-trace", "--db", str(db), "report", "--feature", "feat-a", *flag]) == 0
            runs.append(capsys.readouterr().out)
    assert runs[0] == runs[1] and runs[2] == runs[3]
    assert "defects found late: 2" in runs[0] and "[spec-verification] defect" in runs[0]
    assert json.loads(runs[2])["summary"]["defects_found_late"] == 2


def test_report_includes_ledger_tables_and_unknown_event(tmp_path):
    db = _db(tmp_path)
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("INSERT INTO journal_events (event_id, feature_id, event_type, occurred_at, actor_role, "
                     "expected_revision, new_revision, evidence_ids_json, idempotency_key, payload_sha256, "
                     "details_json, result_snapshot_json) VALUES ('e-x', 'feat-a', 'FUTURE_EVENT', '2999-01-01T00:00:00', "
                     "'controller', 1, 1, '[]', 'k-x', 'h', '{}', '{}')")
        conn.execute("INSERT INTO journal_events (event_id, feature_id, event_type, occurred_at, actor_role, "
                     "expected_revision, new_revision, evidence_ids_json, idempotency_key, payload_sha256, "
                     "details_json, result_snapshot_json) VALUES ('e-q', 'feat-a', 'FINAL_QA_REFUSED', '2999-01-02T00:00:00', "
                     "'controller', 1, 1, '[]', 'k-q', 'h', ?, '{}')", (json.dumps({"reasons": ["NO_PR", "NO_PR"]}),))
        conn.execute("INSERT INTO failure_attempts (feature_id, milestone_id, attempt_no, classification, decision, "
                     "consumed_budget, product_streak, head_sha, contract_hash, failing_ids_json, handoff_json, "
                     "recorded_by, idempotency_key, created_at) VALUES ('feat-a', 'M1', 1, 'product', 'repair', 1, 1, "
                     "'h', 'c', '[]', '{}', 'w', 'fk', '2999-01-03T00:00:00')")
    s = run_trace.build_report(db, "feat-a")["summary"]
    assert s["unmapped_event_types"] == {"FUTURE_EVENT": 1}
    assert s["refusals_by_code"] == {"NO_PR": 2}
    assert s["failure_attempts_by_classification"] == {"product": 1}


def test_stage_transitions_from_snapshots(tmp_path):
    db = _db(tmp_path)
    rep = run_trace.build_report(db, "feat-a")
    stages = [e["label"] for e in rep["timeline"] if e["kind"] == "stage"]
    assert stages == ["- -> DRAFT"]


def test_aggregate_across_features_and_never_recorded_codes(tmp_path, capsys):
    db = _db(tmp_path, "feat-a")
    _db_second = tmp_path / "wt-feat-b"
    _db_second.mkdir()
    Controller(db).create_feature("feat-b", repository="r", worktree_path=str(_db_second), branch="b2",
                                  base_sha=HEAD, idempotency_key="create-b")
    assert _note(db, "--kind", "intervention", "--station", "worker", "--reason", "a") == 0
    assert _note(db, "--kind", "intervention", "--station", "worker", "--reason", "b", feature="feat-b") == 0
    assert _note(db, "--kind", "observation", "--station", "ci", "--reason", "c", "--code", "stale_revision",
                 feature="feat-b") == 0
    agg = run_trace.build_aggregate(db)
    assert agg["features"] == ["feat-a", "feat-b"]
    assert agg["summary"]["interventions_by_station"] == {"worker": 2}
    assert "stale_revision" not in agg["refusal_codes_never_recorded"]
    assert "idempotency_payload_conflict" in agg["refusal_codes_never_recorded"]
    capsys.readouterr()
    assert main(["run-trace", "--db", str(db), "report", "--all"]) == 0
    assert "never fired in recorded features (not proof the rule is dead)" in capsys.readouterr().out


def test_report_errors(tmp_path, capsys):
    assert main(["run-trace", "--db", str(tmp_path / "missing.db"), "report", "--feature", "x"]) == 2
    db = _db(tmp_path)
    assert main(["run-trace", "--db", str(db), "report", "--feature", "ghost"]) == 2
    assert "feature not found" in capsys.readouterr().err
