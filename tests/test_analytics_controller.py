"""The controller database reader (#831): events, links, older versions."""
from __future__ import annotations

import contextlib
import json
import sqlite3
import time
from pathlib import Path

import pytest

from agentic_pipeline import run_trace
from agentic_pipeline.analytics import events, index, readers
from agentic_pipeline.analytics.command import analytics_main

JOURNAL = ("seq INTEGER PRIMARY KEY, event_id TEXT, feature_id TEXT, milestone_id TEXT, event_type TEXT, "
           "occurred_at TEXT, actor_role TEXT, run_id TEXT, lease_id TEXT, source_head_sha TEXT, contract_hash TEXT, "
           "evidence_ids_json TEXT, details_json TEXT")


def old_database(path: Path, rows: list[dict], features: bool = False) -> Path:
    """A database of an older version: a journal and nothing else."""
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE journal_events ({JOURNAL})")
    if features:
        conn.execute("CREATE TABLE features (feature_id TEXT, repository TEXT)")
    for n, row in enumerate(rows, 1):
        full = {"seq": n, "event_id": f"evt-{n}", "feature_id": "f1", "milestone_id": None,
                "occurred_at": f"2026-12-01T00:00:{n:02d}+00:00", "actor_role": "controller", "run_id": None,
                "lease_id": None, "source_head_sha": None, "contract_hash": None, "evidence_ids_json": "[]", **row}
        full["details_json"] = json.dumps(row.get("details", {}))
        full.pop("details", None)
        conn.execute(f"INSERT INTO journal_events ({', '.join(full)}) VALUES ({', '.join('?' * len(full))})",
                     list(full.values()))
    conn.commit()
    conn.close()
    return path


def read(path: Path) -> events.ReadResult:
    return readers.ControllerReader(path).read()


def by_kind(result: events.ReadResult, kind: str) -> list[events.Event]:
    return [e for e in result.events if e.kind == kind]


def test_an_older_journal_is_read_without_loss_and_says_what_is_absent(tmp_path):
    types = sorted(run_trace.EVENT_STATIONS)
    db = old_database(tmp_path / "old.db", [{"event_type": t} for t in [*types, "SOMETHING_NEW"]])
    before = db.read_bytes()
    result = read(db)
    assert result.status == "partial"
    assert {e.id.split("/")[0] for e in result.events} == {f"journal:evt-{n}" for n in range(1, len(types) + 2)}
    unknown = [e for e in result.events if e.key == "SOMETHING_NEW"]
    assert [e.station for e in unknown] == ["unknown"]
    assert result.skipped["the table refusals is absent"] == 1
    assert db.read_bytes() == before


def test_reading_a_wal_database_changes_no_record_and_sees_what_is_not_checkpointed(tmp_path):
    db = old_database(tmp_path / "c.db", [{"event_type": "FEATURE_CREATED"}])
    with contextlib.closing(sqlite3.connect(db)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("INSERT INTO journal_events (seq, event_id, event_type) VALUES (2, 'evt-2', 'X')")
        writer.commit()
        before = db.read_bytes()
        assert {e.id for e in read(db).events} == {"journal:evt-1", "journal:evt-2"}
        assert db.read_bytes() == before, "the database is not written; docs/analytics.md names the -wal and -shm files"


def _verification_run(db: Path, ends: float | None) -> Path:
    """A verification that is not recorded as finished; with ``ends`` 0, without its reservation."""
    old_database(db, [])
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE verification_runs (reservation_id, feature_id, milestone_id)")
        conn.execute("INSERT INTO verification_runs VALUES ('vres-1', 'f1', 'M1')")
        if ends is not None:
            conn.execute("CREATE TABLE verification_reservations (reservation_id, reserved_at, expires_at)")
            if ends:
                conn.execute("INSERT INTO verification_reservations VALUES ('vres-1', ?, ?)", (ends - 60, ends))
        conn.commit()
    return db


@pytest.mark.parametrize("ends, expected", [
    (time.time() + 3600, ("verification", "verification_running", "")),
    (time.time() - 3600, ("stop", "verification_unfinished", "stopped")),
    (0, ("stop", "verification_unfinished", "stopped")),
    (None, ("verification", "verification_not_finished", "")),
], ids=["reservation live", "reservation over", "reservation gone", "no reservations table"])
def test_a_running_verification_is_no_stop(tmp_path, ends, expected):
    (event,) = read(_verification_run(tmp_path / "c.db", ends)).events
    assert (event.kind, event.key, event.outcome) == expected


def test_the_index_is_rebuilt_when_a_running_verification_has_run_out(tmp_path, monkeypatch):
    ends = time.time() + 3600
    reader = readers.ControllerReader(_verification_run(tmp_path / "c.db", ends))
    assert [e.kind for e in index.ensure(tmp_path, [reader]).events] == ["verification"]
    assert not index.ensure(tmp_path, [reader]).refreshed
    monkeypatch.setattr(time, "time", lambda: ends + 1)
    again = index.ensure(tmp_path, [reader])
    assert again.refreshed and [e.kind for e in again.events] == ["stop"]


def test_a_missing_or_damaged_database_is_named(tmp_path):
    assert read(tmp_path / "none.db").status == "missing"
    bad = tmp_path / "bad.db"
    bad.write_bytes(b"x" * 200)
    assert read(bad).status == "unreadable"


def test_review_repair_and_targeted_verification_are_linked_by_what_was_recorded(tmp_path):
    finding = {"id": "F1", "severity": "blocking", "class": "fail-open", "escaped_from": "worker",
               "found_at": "qa-review", "disposition": "sent-back", "summary": "gate passes\x1b on a string",
               "evidence": ["a.py:3"]}
    db = old_database(tmp_path / "c.db", [
        {"event_type": "SUBSTANTIVE_DEFECT_RECORDED", "source_head_sha": "a" * 40,  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
         "details": {"defects": [finding, "legacy text"], "review_url": "https://github.com/o/r/pull/7#c"}},
        {"event_type": "REPAIR_RECORDED", "source_head_sha": "b" * 40,
         "details": {"old_head_sha": "a" * 40, "new_head_sha": "b" * 40, "affected_paths": ["a.py"],
                     "cited_defects": ["F1"]}},
        {"event_type": "TARGETED_VERIFICATION_RECORDED", "source_head_sha": "b" * 40},  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    ])
    result = read(db)
    structured, legacy = by_kind(result, "finding")
    assert (structured.station, structured.found_at, structured.key) == ("worker", "qa-review", "fail-open")
    assert structured.attribution == "reviewer" and structured.files == ("a.py",) and "\x1b" not in structured.summary
    assert (legacy.station, legacy.key) == ("unknown", "unclassified")
    links = {(x.src, x.type, x.dst) for x in result.links}
    assert (structured.id, "found-in", "journal:evt-1") in links
    assert (structured.id, "repaired-by", "journal:evt-2") in links
    assert (legacy.id, "repaired-by", "journal:evt-2") not in links, "an uncited finding gets no guessed repair"
    assert ("journal:evt-2", "followed-by", "journal:evt-3") in links


def test_refusals_attempts_verdicts_and_notes(tmp_path):
    db = old_database(tmp_path / "c.db", [
        {"event_type": "RUN_TRACE_NOTE", "details": {"kind": "defect", "station": "spec-verification",
                                                     "found_at": "qa-review", "reason": "rule missing",
                                                     "ref": "PR#9"}},
        {"event_type": "RUN_TRACE_NOTE", "details": {"kind": "intervention", "station": "worker",
                                                     "reason": "fixed by hand", "ref": "c" * 40}},
    ])
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE refusals (refusal_id INTEGER PRIMARY KEY, occurred_at TEXT, code TEXT, field_path TEXT,"
                 " category TEXT, retryable INTEGER, method TEXT, feature_id TEXT, milestone_id TEXT, actor TEXT)")
    conn.execute("INSERT INTO refusals VALUES (1, '2026-12-01T00:00:00Z', 'stale_head', '$.head', 'ACCEPTANCE_GAP', 1,"
                 " 'record_review_verdict', 'f1', NULL, NULL)")
    conn.execute("CREATE TABLE failure_attempts (attempt_id INTEGER PRIMARY KEY, feature_id TEXT, milestone_id TEXT,"
                 " attempt_no INTEGER, classification TEXT, decision TEXT, head_sha TEXT, contract_hash TEXT,"
                 " failing_ids_json TEXT, handoff_json TEXT, created_at TEXT)")
    conn.execute("INSERT INTO failure_attempts VALUES (1, 'f1', 'M1', 1, 'product', 'retry', ?, 'h', '[\"case-a\"]',"
                 " ?, '2026-12-01T00:00:00Z')", ("d" * 40, json.dumps({"output": "SECRET OUTPUT"})))
    conn.commit()
    conn.close()
    result = read(db)
    (refusal,) = by_kind(result, "refusal")
    assert (refusal.station, refusal.key, refusal.outcome) == ("qa-review", "stale_head", "sent-back")
    (failure,) = by_kind(result, "failure")
    assert (failure.station, failure.key, failure.attempt, failure.milestone) == ("worker", "product", "1", "M1")
    assert "case-a" in failure.summary and "SECRET" not in repr(result.events)
    (defect,) = by_kind(result, "finding")
    assert (defect.station, defect.found_at, defect.pr, defect.attribution) == ("spec-verification", "qa-review", 9, "person")
    (note,) = by_kind(result, "intervention")
    assert note.commit == "c" * 40 and note.attribution == "person"


def test_durations_come_only_from_recorded_pairs(tmp_path):
    db = old_database(tmp_path / "c.db", [
        {"event_type": "MILESTONE_LEASE_ACQUIRED", "milestone_id": "M1", "lease_id": "l1"},  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
        {"event_type": "REQUEST_MILESTONE_VERIFICATION", "milestone_id": "M1", "lease_id": "l1",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
         "source_head_sha": "a" * 40},
        {"event_type": "MILESTONE_VERIFIED", "milestone_id": "M1", "source_head_sha": "a" * 40},
        {"event_type": "MILESTONE_LEASE_ACQUIRED", "milestone_id": "M2", "lease_id": "l2"},  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    ])
    result = read(db)
    timed = {e.id: (e.timed, e.seconds) for e in result.events if e.seconds is not None}
    assert timed == {"journal:evt-1": ("worker", 1.0), "journal:evt-2": ("milestone-verification", 1.0)}
    links = {(x.src, x.type, x.dst) for x in result.links}
    assert ("journal:evt-2", "belongs-to", "journal:evt-1") in links
    assert ("journal:evt-3", "belongs-to", "journal:evt-2") in links


def test_a_defect_of_a_failed_targeted_review_is_a_finding(tmp_path):
    finding = {"id": "F1", "severity": "blocking", "class": "docs-drift", "escaped_from": "worker",
               "found_at": "qa-review", "disposition": "sent-back", "summary": "s", "evidence": []}
    db = old_database(tmp_path / "c.db", [
        {"event_type": "TARGETED_VERIFICATION_FAILED", "source_head_sha": "a" * 40, "details": {"defects": [finding]}},  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
        {"event_type": "REPAIR_RECORDED", "source_head_sha": "b" * 40,
         "details": {"old_head_sha": "a" * 40, "new_head_sha": "b" * 40, "cited_defects": ["F1"]}},
    ])
    result = read(db)
    (found,) = by_kind(result, "finding")
    links = {(x.src, x.type, x.dst) for x in result.links}
    assert (found.id, "repaired-by", "journal:evt-2") in links and (found.id, "found-in", "journal:evt-1") in links


def test_an_older_failed_targeted_review_takes_the_defects_from_its_repair(tmp_path):
    finding = {"id": "F1", "severity": "blocking", "class": "logic-bug", "escaped_from": "worker",
               "found_at": "qa-review", "disposition": "sent-back", "summary": "s", "evidence": []}
    db = old_database(tmp_path / "c.db", [
        {"event_type": "TARGETED_VERIFICATION_FAILED", "source_head_sha": "a" * 40},  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
        {"event_type": "REPAIR_RECORDED", "source_head_sha": "b" * 40,
         "details": {"old_head_sha": "a" * 40, "new_head_sha": "b" * 40, "cited_defects": ["F1"],
                     "defects": [finding]}},
    ])
    result = read(db)
    (found,) = by_kind(result, "finding")
    assert (found.id, "repaired-by", "journal:evt-2") in {(x.src, x.type, x.dst) for x in result.links}


def test_refusals_belong_to_their_feature_and_a_failure_to_the_request_of_its_head(tmp_path):
    db = old_database(tmp_path / "c.db", [
        {"event_type": "FEATURE_CREATED"},
        {"event_type": "REQUEST_MILESTONE_VERIFICATION", "milestone_id": "M1", "source_head_sha": "a" * 40},  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    ])
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE refusals (refusal_id INTEGER PRIMARY KEY, occurred_at TEXT, code TEXT, method TEXT,"
                 " field_path TEXT, category TEXT, feature_id TEXT)")
    conn.execute("INSERT INTO refusals VALUES (1, '2026-12-01T00:00:00Z', 'x', 'm', '$', 'c', 'f1')")
    conn.execute("CREATE TABLE failure_attempts (attempt_id INTEGER PRIMARY KEY, feature_id TEXT, milestone_id TEXT,"
                 " head_sha TEXT, contract_hash TEXT, created_at TEXT)")
    conn.execute("INSERT INTO failure_attempts VALUES (1, 'f1', 'M1', ?, 'h', '2026-12-01T01:00:00Z')", ("a" * 40,))
    conn.commit()
    conn.close()
    links = {(x.src, x.type, x.dst) for x in read(db).links}
    assert ("refusal:1", "belongs-to", "journal:evt-1") in links
    assert ("attempt:1", "belongs-to", "journal:evt-2") in links


@pytest.mark.parametrize("position, second_lease_at", [
    (1, "09:10"),  # the clock went back an hour after the failure
    (1, "11:10"),  # or forward
    (None, "10:10"),  # recorded before the position was stored: by stamps
    ("no column", "10:10"),
], ids=["clock back", "clock forward", "no position", "no column"])
def test_what_followed_a_failure_goes_by_the_journal_and_else_by_stamps(tmp_path, position, second_lease_at):
    lease = {"event_type": "MILESTONE_LEASE_ACQUIRED", "milestone_id": "M1"}  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    db = old_database(tmp_path / "c.db", [
        {**lease, "lease_id": "l1", "occurred_at": "2026-12-01T10:00:00+00:00"},  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
        {**lease, "lease_id": "l2", "occurred_at": f"2026-12-01T{second_lease_at}:00+00:00"},  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    ])
    row = {"attempt_id": 1, "feature_id": "f1", "milestone_id": "M1", "created_at": "2026-12-01T10:05:00+00:00"}
    if position != "no column":
        row["journal_seq"] = position
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(f"CREATE TABLE failure_attempts ({', '.join(row)})")
        conn.execute(f"INSERT INTO failure_attempts VALUES ({', '.join('?' * len(row))})", list(row.values()))
    followed = {x.dst for x in read(db).links if (x.src, x.type) == ("attempt:1", "followed-by")}
    assert followed == {"journal:evt-2"}


def test_ids_and_stations_from_a_source_are_cleaned(tmp_path):
    db = old_database(tmp_path / "c.db", [
        {"event_type": "RUN_TRACE_NOTE", "event_id": "e\x1b[2J", "feature_id": "f\x00",
         "details": {"kind": "defect", "station": "worker", "found_at": "\x1bnowhere", "reason": "r"}},
    ])
    (event,) = read(db).events
    assert "\x1b" not in event.id + event.found_at + event.feature and event.found_at == ""


@pytest.mark.parametrize("details", ['{"reasons": 5}', '{"defects": "F1"}', '{"affected_paths": {}}', "[1]",
                                     "{broken"])
def test_a_malformed_journal_row_is_a_named_skip(tmp_path, details):
    db = old_database(tmp_path / "c.db", [{"event_type": "FINAL_QA_REFUSED"}, {"event_type": "FEATURE_CREATED"}])
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE journal_events SET details_json = ? WHERE seq = 1", (details,))
        conn.commit()
    result = read(db)
    assert [e.id for e in result.events] == ["journal:evt-2"]
    assert result.skipped["a journal row that is not as the controller writes it"] == 1
    assert result.status == "partial" and "journal_events" in result.read


def test_a_journal_without_one_readable_row_was_not_read(tmp_path):
    db = old_database(tmp_path / "c.db", [{"event_type": "FEATURE_CREATED"}])
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE journal_events SET details_json = '7'")
        conn.commit()
    assert "journal_events" not in read(db).read


@pytest.mark.parametrize("window", [["--days", "100000"], ["--days", "0"], ["--until", "9999-12-31"],
                                    ["--since", "0001-01-01", "--until", "9000-01-01"]])
def test_a_time_window_out_of_range_exits_2_with_a_sentence(tmp_path, capsys, window):
    assert analytics_main(["patterns", *window, "--repo", str(tmp_path)]) == 2
    said = capsys.readouterr().err
    assert said.startswith("apipe analytics: ") and "Traceback" not in said


def test_without_the_refusals_table_no_rule_is_called_never_fired(tmp_path, capsys):
    db = tmp_path / ".apipe" / "artifacts" / "pipeline-v2" / "controller.db"
    db.parent.mkdir(parents=True)
    old_database(db, [{"event_type": "FEATURE_CREATED"}])
    assert analytics_main(["patterns", "--repo", str(tmp_path), "--json"]) == 0
    codes = json.loads(capsys.readouterr().out)["never_fired"]["refusal_codes"]
    assert codes["codes"] is None and "refusals" in codes["note"]


def test_station_time_is_the_median_and_the_90th_percentile_of_recorded_pairs(tmp_path, capsys):
    rows = []
    for n in range(1, 11):  # n seconds from lease to request
        for kind, second in (("MILESTONE_LEASE_ACQUIRED", 0), ("REQUEST_MILESTONE_VERIFICATION", n)):  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
            rows.append({"event_type": kind, "milestone_id": f"M{n}", "lease_id": f"l{n}",
                         "occurred_at": f"2026-12-01T{n:02d}:00:{second:02d}+00:00"})
    db = tmp_path / ".apipe" / "artifacts" / "pipeline-v2" / "controller.db"
    db.parent.mkdir(parents=True)
    old_database(db, rows)
    assert analytics_main(["stations", "--repo", str(tmp_path), "--json"]) == 0
    worker = next(s for s in json.loads(capsys.readouterr().out)["stations"] if s["station"] == "worker")
    assert (worker["time"]["median_s"], worker["time"]["p90_s"], worker["time"]["n"]["count"]) == (5.5, 9.0, 10)
