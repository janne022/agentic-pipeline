"""A database recorded before the controller split (#278 PR 2) still behaves identically.

The fixture and expected outputs come from tests/fixtures/make_controller_recorded.py,
run on the pre-split checkout.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
from pathlib import Path

from agentic_pipeline.controller import Controller

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def test_recorded_journal_replays_and_events_are_byte_identical(tmp_path):
    db = tmp_path / "recorded.db"
    shutil.copyfile(FIXTURES / "controller_recorded.db", db)
    ctl = Controller(db)
    assert ctl.verify_journal_replay("feat-rec") is True
    events = json.dumps(ctl.list_events("feat-rec"), sort_keys=True, indent=1)
    assert events == (FIXTURES / "controller_recorded_events.json").read_text(encoding="utf-8")
    conn = sqlite3.connect(db)
    try:
        assert conn.execute("SELECT code, method, feature_id FROM refusals").fetchall() == [
            ("idempotency_payload_conflict", "create_feature", "feat-rec")]
    finally:
        conn.close()


def test_fresh_controller_schema_matches_recorded_sqlite_master(tmp_path):
    Controller(tmp_path / "fresh.db")
    conn = sqlite3.connect(tmp_path / "fresh.db")
    try:
        dump = [list(r) for r in conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name")]
    finally:
        conn.close()
    assert dump == json.loads((FIXTURES / "controller_sqlite_master.json").read_text(encoding="utf-8"))
