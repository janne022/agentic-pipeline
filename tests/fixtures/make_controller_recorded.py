"""Regenerate controller_recorded.db and its expected outputs (run on a pre-split checkout).

Usage: python tests/fixtures/make_controller_recorded.py
Records one feature through a few transitions plus a refusal, and the
list_events / sqlite_master dumps the split tests compare against (#278).
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import tempfile
from pathlib import Path

from agentic_pipeline.controller import Controller, ControllerError

HERE = Path(__file__).resolve().parent
HEAD = "a" * 40


def sqlite_master_dump(db: Path) -> list[list[str]]:
    conn = sqlite3.connect(db)
    try:
        return [[r[0], r[1], r[2], r[3]] for r in conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name")]
    finally:
        conn.close()


def main() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "wt"
        work.mkdir()
        built = Path(tmp) / "built.db"
        ctl = Controller(built)
        ctl.create_feature("feat-rec", repository="r", worktree_path=str(work), branch="b",
                           base_sha=HEAD, idempotency_key="create-rec")
        ctl.update_feature_card("feat-rec", title="Title", description="desc",
                                expected_revision=1, idempotency_key="card-1")
        ctl.record_run_trace_note("feat-rec", note={"kind": "observation", "station": "ci", "reason": "r",
                                                    "recorded_by": "tester"}, idempotency_key="note-1")
        try:
            ctl.create_feature("feat-rec", repository="other", worktree_path=str(work), branch="b",
                               base_sha=HEAD, idempotency_key="create-rec")
        except ControllerError:
            pass
        else:
            raise SystemExit("expected a refusal")
        events = ctl.list_events("feat-rec")
        assert ctl.verify_journal_replay("feat-rec")
        # Single-file copy of the WAL database, so the fixture has no -wal/-shm side files.
        packed = Path(tmp) / "packed.db"
        conn = sqlite3.connect(built)
        conn.execute("VACUUM INTO ?", (str(packed),))
        conn.close()
        shutil.copyfile(packed, HERE / "controller_recorded.db")
        Controller(Path(tmp) / "fresh.db")
        master = sqlite_master_dump(Path(tmp) / "fresh.db")
    (HERE / "controller_recorded_events.json").write_text(
        json.dumps(events, sort_keys=True, indent=1), encoding="utf-8", newline="\n")
    (HERE / "controller_sqlite_master.json").write_text(
        json.dumps(master, indent=1), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
