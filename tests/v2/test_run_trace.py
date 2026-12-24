"""Run trace, intervention log and station report (#265 phase 0b)."""
from __future__ import annotations

import contextlib
import itertools
import json
import re
import sqlite3
import threading
from pathlib import Path

import pytest

from agentic_pipeline import _controller_core, _controller_dispatch, _controller_features, run_trace
from agentic_pipeline import controller as controller_module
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


# --- The order in which things happened, whatever the clock did (#860) ---

def _at(hhmm: str) -> str:
    return f"2026-12-01T{hhmm}:00+00:00"


def _set_clock(monkeypatch, hhmm: str) -> None:
    """Every stamp the controller writes from here on is ``hhmm`` of one fixed day."""
    for module in (_controller_core, _controller_features, controller_module):
        monkeypatch.setattr(module, "_now_iso", lambda: _at(hhmm))


def _say(db: Path, monkeypatch, hhmm: str, reason: str) -> None:
    _set_clock(monkeypatch, hhmm)
    assert _note(db, "--kind", "observation", "--station", "ci", "--reason", reason) == 0


def _insert(db: Path, table: str, **row) -> None:
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(f"INSERT INTO {table} ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                     list(row.values()))


def _attempt(db: Path, number: int, hhmm: str, after: int | None) -> None:
    _insert(db, "failure_attempts", feature_id="feat-a", milestone_id="M1", attempt_no=number,
            classification="product", decision="retry", consumed_budget=1, product_streak=1, head_sha="h",
            contract_hash="c", failing_ids_json="[]", handoff_json="{}", recorded_by="w",
            idempotency_key=f"a{number}", created_at=_at(hhmm), journal_seq=after)


def _refusal(db: Path, code: str, hhmm: str) -> None:
    _insert(db, "refusals", occurred_at=_at(hhmm), code=code, field_path="$", category="c", retryable=0,
            method="observe_ci", feature_id="feat-a")


def _verdict(db: Path, verdict: str, hhmm: str) -> None:
    _insert(db, "spec_verifications", feature_id="feat-a", contract_hash="c", schema_version=1, contract_version=1,
            verifier="v", planner="p", verdict=verdict, findings_json="[]", recorded_at=_at(hhmm))


def _names(report: dict) -> list[str]:
    """A short name for every entry but the stage changes."""
    out = []
    for e in report["timeline"]:
        if e["kind"] == "stage":
            continue
        if e["kind"] == "refusal":
            out.append(e["label"])
        elif e["kind"] == "verdict":
            out.append(e["verdict"])
        elif e["kind"] == "failure_attempt":
            out.append(e["label"].replace("M1 attempt ", "attempt "))
        else:
            out.append(e.get("reason") or e["label"])
    return out


def _marked(report: dict) -> list[str]:
    return _names({"timeline": [e for e in report["timeline"] if e.get("clock_back")]})


@pytest.fixture
def jumping(tmp_path, monkeypatch):
    """A database whose feature was created at 10:00."""
    _set_clock(monkeypatch, "10:00")
    return _db(tmp_path)


def test_a_clock_that_goes_back_does_not_reorder_the_journal(jumping, monkeypatch, capsys):
    _say(jumping, monkeypatch, "11:00", "one")
    _say(jumping, monkeypatch, "10:00", "two")
    report = run_trace.build_report(jumping, "feat-a")
    assert _names(report) == ["FEATURE_CREATED", "one", "two"]
    assert _marked(report) == ["two"]
    assert [e["at"] for e in report["timeline"]][-2:] == [_at("11:00"), _at("10:00")]
    assert all("clock_back" not in e for e in report["timeline"][:-1])
    text = run_trace.render_text(report).splitlines()
    assert [line for line in text if "clock-back" in line] == [
        f"    4 {_at('10:00')} clock-back [ci] observation RUN_TRACE_NOTE recorded_by=operator reason=two"]
    capsys.readouterr()
    assert main(["run-trace", "--db", str(jumping), "report", "--feature", "feat-a", "--json"]) == 0
    assert [e.get("clock_back") for e in json.loads(capsys.readouterr().out)["timeline"]][-1] is True


def test_a_clock_that_goes_forward_and_is_set_right_again(jumping, monkeypatch):
    _say(jumping, monkeypatch, "12:00", "ahead")
    assert not _marked(run_trace.build_report(jumping, "feat-a"))  # forward alone: nothing to say
    _say(jumping, monkeypatch, "11:00", "set right")
    report = run_trace.build_report(jumping, "feat-a")
    assert _names(report) == ["FEATURE_CREATED", "ahead", "set right"]
    assert _marked(report) == ["set right"]
    assert "clock-back" in run_trace.render_text(report)


def test_rows_of_the_other_tables_around_a_jump_back(jumping, monkeypatch):
    _verdict(jumping, "REJECTED", "10:30")
    _say(jumping, monkeypatch, "12:00", "one")  # journal seq 2
    _refusal(jumping, "before_jump", "12:05")
    _attempt(jumping, 1, "11:00", after=2)      # the clock went back an hour here
    _refusal(jumping, "after_jump", "11:05")
    _verdict(jumping, "ACCEPTED", "11:06")
    _say(jumping, monkeypatch, "11:10", "two")
    report = run_trace.build_report(jumping, "feat-a")
    # REJECTED: by its stamp. ACCEPTED: its table has no later stamp, so it is placed before "one".
    # The attempt: after journal seq 2. after_jump: not before before_jump, whose stamp it is compared with.
    assert _names(report) == ["FEATURE_CREATED", "REJECTED", "ACCEPTED", "one", "attempt 1", "two", "before_jump",
                              "after_jump"]
    assert sorted(_marked(report)) == ["after_jump", "two"]  # each against the entry before it from its source
    assert run_trace.build_report(jumping, "feat-a") == report


def test_an_attempt_stamped_far_ahead_stays_before_the_next_journal_event(jumping, monkeypatch):
    _say(jumping, monkeypatch, "10:10", "one")  # journal seq 2
    _attempt(jumping, 1, "23:00", after=2)
    _say(jumping, monkeypatch, "10:20", "two")
    _refusal(jumping, "later", "10:30")
    assert _names(run_trace.build_report(jumping, "feat-a")) == ["FEATURE_CREATED", "one", "attempt 1", "two", "later"]


def test_attempts_keep_their_own_order_with_and_without_a_position(jumping, monkeypatch):
    _attempt(jumping, 1, "09:00", after=None)   # recorded before the column existed
    _say(jumping, monkeypatch, "12:00", "one")  # journal seq 2
    _attempt(jumping, 2, "11:00", after=2)
    _say(jumping, monkeypatch, "11:10", "two")  # journal seq 3
    _attempt(jumping, 3, "10:30", after=None)   # an older process: not before attempt 2
    assert _names(run_trace.build_report(jumping, "feat-a")) == [
        "attempt 1", "FEATURE_CREATED", "one", "attempt 2", "attempt 3", "two"]


def test_an_attempt_goes_by_its_position_when_it_shares_a_stamp_with_the_next_event(jumping, monkeypatch):
    _say(jumping, monkeypatch, "10:10", "one")
    _attempt(jumping, 1, "10:20", after=2)
    _say(jumping, monkeypatch, "10:20", "two")
    assert _names(run_trace.build_report(jumping, "feat-a")) == ["FEATURE_CREATED", "one", "attempt 1", "two"]


ROUTING = {
    "resolve": lambda ctl: ctl.resolve_milestone_routing("feat-a", "M1"),
    "dispatch": lambda ctl: ctl.record_dispatch_routing("feat-a", "M1", {"resolved_model": "m"}, run_id="run-1"),
}


def _tick(monkeypatch) -> None:
    """A healthy clock: every stamp from here on is a second after the one before it."""
    ticks = itertools.count()
    for module in (_controller_core, _controller_dispatch, _controller_features, controller_module):
        monkeypatch.setattr(module, "_now_iso", lambda: f"2026-12-01T10:00:{next(ticks):02d}+00:00")


def _on_statement(monkeypatch, ctl: Controller, seen) -> None:
    """``seen(sql)`` runs as each statement of ``ctl`` starts, before it waits for any lock."""
    connect = ctl._connect

    def traced():
        conn = connect()
        conn.set_trace_callback(lambda sql: seen(sql.lstrip()))
        return conn

    monkeypatch.setattr(ctl, "_connect", traced)


def _journal_other(conn: sqlite3.Connection, ctl: Controller) -> None:
    """What another writer of the database journals, on its own connection."""
    ctl._append_journal(
        conn, feature_id="feat-a", milestone_id=None, event_type="RUN_TRACE_NOTE", actor_role="operator", run_id=None,
        lease_id=None, expected_revision=1, new_revision=1, source_head_sha=None, contract_hash=None, evidence_ids=[],
        idempotency_key="other", payload_for_idempotency={},
        details={"kind": "observation", "station": "ci", "reason": "other", "recorded_by": "operator"},
        result_snapshot={})


def _assert_no_mark(db: Path) -> None:
    stamps = [e["occurred_at"] for e in _events(db)]
    assert len(stamps) == 3  # created, routed, the other writer's
    assert stamps == sorted(stamps)
    assert not _marked(run_trace.build_report(db, "feat-a"))


@pytest.mark.parametrize("method", ROUTING)
def test_a_routing_call_that_waits_for_another_writer_is_not_marked(jumping, monkeypatch, method):
    _tick(monkeypatch)
    ctl, holder = Controller(jumping, root=jumping.parent), Controller(jumping)
    waiting = threading.Event()
    _on_statement(monkeypatch, ctl, lambda sql: sql.startswith(("BEGIN IMMEDIATE", "INSERT")) and waiting.set())
    with holder._connect() as other:
        other.execute("BEGIN IMMEDIATE")
        call = threading.Thread(target=ROUTING[method], args=(ctl,))
        call.start()
        assert waiting.wait(20)
        _journal_other(other, holder)
        other.execute("COMMIT")
    call.join(60)
    assert not call.is_alive()
    _assert_no_mark(jumping)


@pytest.mark.parametrize("method", ROUTING)
def test_another_writer_cannot_get_between_the_statements_of_a_routing_call(jumping, monkeypatch, method):
    _tick(monkeypatch)
    ctl, holder = Controller(jumping, root=jumping.parent), Controller(jumping)
    wrote: list[bool] = []

    def write_other() -> None:
        with contextlib.closing(sqlite3.connect(jumping, timeout=0, isolation_level=None)) as other:
            try:
                other.execute("BEGIN IMMEDIATE")
            except sqlite3.OperationalError:
                return  # the routing call holds the lock
            _journal_other(other, holder)
            other.execute("COMMIT")
            wrote.append(True)

    _on_statement(monkeypatch, ctl,
                  lambda sql: sql.startswith("INSERT INTO journal_events") and not wrote and write_other())
    ROUTING[method](ctl)
    if not wrote:
        write_other()
    assert wrote
    _assert_no_mark(jumping)


def _stored(db: Path) -> tuple:
    with contextlib.closing(sqlite3.connect(db)) as conn:
        return conn.execute("SELECT (SELECT COUNT(*) FROM model_selections), (SELECT COUNT(*) FROM journal_events), "
                            "(SELECT revision FROM features WHERE feature_id = 'feat-a')").fetchone()


@pytest.mark.parametrize("failing", ["INSERT ON journal_events", "UPDATE ON features"])
@pytest.mark.parametrize("method", ROUTING)
def test_a_crash_inside_a_routing_call_leaves_nothing(jumping, method, failing):
    ctl = Controller(jumping, root=jumping.parent)
    with contextlib.closing(sqlite3.connect(jumping)) as conn, conn:
        conn.execute(f"CREATE TRIGGER crash BEFORE {failing} BEGIN SELECT RAISE(ABORT, 'crash'); END")
    before = _stored(jumping)
    with pytest.raises(sqlite3.IntegrityError, match="crash"):
        ROUTING[method](ctl)
    assert _stored(jumping) == before


@pytest.mark.parametrize("method", ROUTING)
def test_a_replayed_routing_call_fails_and_leaves_nothing(jumping, method):
    ctl = Controller(jumping, root=jumping.parent)
    ROUTING[method](ctl)
    before = _stored(jumping)
    with pytest.raises(sqlite3.IntegrityError, match="idempotency_key" if method == "dispatch" else "UNIQUE"):
        if method == "dispatch":
            ROUTING[method](ctl)
        else:  # its default key names the new selection, so only a caller's key repeats
            ctl.resolve_milestone_routing("feat-a", "M1", idempotency_key=_events(jumping)[-1]["idempotency_key"])
    assert _stored(jumping) == before


def test_a_refused_routing_call_leaves_only_its_refusal(jumping):
    ctl = Controller(jumping, root=jumping.parent)
    before = _stored(jumping)
    with pytest.raises(ControllerError) as refused:
        ctl.resolve_milestone_routing("feat-a", "M1", requested_model="no-such-model")
    assert refused.value.code == "unauthorized_model"
    assert _stored(jumping) == before
    assert [e["label"] for e in run_trace.build_report(jumping, "feat-a")["timeline"]
            if e["kind"] == "refusal"] == ["unauthorized_model"]


def test_without_a_jump_the_report_is_what_it_was(jumping, monkeypatch):
    _verdict(jumping, "ACCEPTED", "10:05")
    _say(jumping, monkeypatch, "10:10", "one")
    _attempt(jumping, 1, "10:15", after=2)
    _refusal(jumping, "stale_head", "10:16")
    _say(jumping, monkeypatch, "10:20", "two")
    text = run_trace.render_text(run_trace.build_report(jumping, "feat-a")).split("summary:")[0]
    assert text.splitlines()[2:] == [
        f"    1 {_at('10:00')} [spec] event FEATURE_CREATED actor=controller",
        f"    2 {_at('10:00')} [spec] stage - -> DRAFT",
        f"    3 {_at('10:05')} [spec-verification] verdict spec verification ACCEPTED actor=v verdict=ACCEPTED",
        f"    4 {_at('10:10')} [ci] observation RUN_TRACE_NOTE recorded_by=operator reason=one",
        f"    5 {_at('10:15')} [worker] failure_attempt M1 attempt 1 actor=w classification=product decision=retry",
        f"    6 {_at('10:16')} [ci] refusal stale_head refusal_code=stale_head method=observe_ci",
        f"    7 {_at('10:20')} [ci] observation RUN_TRACE_NOTE recorded_by=operator reason=two",
    ]
