"""Controller refusals are recorded in the ``refusals`` side table (#271, part of #265)."""
from __future__ import annotations

import contextlib
import inspect
import sys
import sqlite3
from pathlib import Path

import pytest

from agentic_pipeline import controller as controller_module, run_trace
from agentic_pipeline.cli import main
from agentic_pipeline.controller import Controller, ControllerError

HEAD = "a" * 40


def _make(tmp_path: Path, feature: str = "feat-a") -> tuple[Controller, Path]:
    db = tmp_path / "c.db"
    work = tmp_path / f"wt-{feature}"
    work.mkdir(exist_ok=True)
    ctl = Controller(db)
    ctl.create_feature(feature, repository="r", worktree_path=str(work), branch="b",
                       base_sha=HEAD, idempotency_key=f"create-{feature}")
    return ctl, db


def _rows(db: Path, sql: str = "SELECT * FROM refusals ORDER BY refusal_id") -> list[sqlite3.Row]:
    with contextlib.closing(sqlite3.connect(db)) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(sql).fetchall()


def _refuse(ctl: Controller, feature: str = "feat-a") -> ControllerError:
    # Same idempotency key as the creation, different payload: refused inside a rolled-back transaction.
    with pytest.raises(ControllerError) as info:
        ctl.create_feature(feature, repository="other", worktree_path=str(ctl.db_path.parent / f"wt-{feature}"),
                           branch="b", base_sha=HEAD, idempotency_key=f"create-{feature}")
    return info.value


def test_refusal_recorded_once_with_fields_and_no_payload(tmp_path):
    ctl, db = _make(tmp_path)
    err = _refuse(ctl)
    (row,) = _rows(db)
    assert (row["code"], row["field_path"], row["category"], row["retryable"]) == (
        err.code, err.field_path, err.category, int(err.retryable))
    assert (row["method"], row["feature_id"]) == ("create_feature", "feat-a")
    assert "other" not in " ".join(str(v) for v in tuple(row))  # the call's payload values are not stored


def test_context_takes_feature_milestone_and_actor_only():
    import inspect

    def sample(self, feature_id, milestone_id, *, actor_role, secret_value):
        return None

    ctx = controller_module._refusal_call_context(
        inspect.signature(sample), (None, "f1", "m1"), {"actor_role": "worker", "secret_value": "s3cret"})
    assert ctx == {"feature_id": "f1", "milestone_id": "m1", "actor": "worker"}


def test_cached_idempotent_success_is_not_a_refusal(tmp_path):
    ctl, db = _make(tmp_path)
    work = ctl.db_path.parent / "wt-feat-a"
    ctl.create_feature("feat-a", repository="r", worktree_path=str(work), branch="b",
                       base_sha=HEAD, idempotency_key="create-feat-a")
    assert _rows(db) == []


def test_replayed_refusal_is_recorded_once_per_call(tmp_path):
    ctl, db = _make(tmp_path)
    _refuse(ctl)
    _refuse(ctl)
    assert len(_rows(db)) == 2


def test_refusal_does_not_touch_state_and_replay_passes(tmp_path):
    ctl, db = _make(tmp_path)
    before = ctl.get_feature("feat-a")
    events = ctl.list_events("feat-a")
    _refuse(ctl)
    assert ctl.get_feature("feat-a") == before
    assert ctl.list_events("feat-a") == events
    assert ctl.verify_journal_replay("feat-a") is True


def test_unknown_feature_refusal_recorded_once(tmp_path):
    ctl, db = _make(tmp_path)
    with pytest.raises(ControllerError):
        ctl.get_feature("ghost")
    assert len(_rows(db)) == 1


def test_recorder_failure_does_not_mask_original_error(tmp_path, monkeypatch, caplog):
    ctl, db = _make(tmp_path)
    original = Controller._connect
    state = {"fail": False}

    def flaky(self):
        if state["fail"] and sys._getframe(1).f_code.co_name == "_journal_refusal":
            raise sqlite3.OperationalError("disk full")
        return original(self)

    monkeypatch.setattr(Controller, "_connect", flaky)
    # Only connections opened by the recorder fail; the method's own transaction works.
    state["fail"] = True
    err = _refuse(ctl)
    assert isinstance(err, ControllerError)
    assert err.code
    assert _rows(db) == []
    assert "could not journal refusal" in caplog.text


def test_report_counts_by_code_and_station_and_never_fired(tmp_path, capsys):
    ctl, db = _make(tmp_path)
    err = _refuse(ctl)
    rep = run_trace.build_report(db, "feat-a")
    assert rep["summary"]["controller_refusals_by_code"] == {err.code: 1}
    assert rep["summary"]["controller_refusals_by_station"] == {"spec": 1}
    assert any(e["kind"] == "refusal" and e["refusal_code"] == err.code for e in rep["timeline"])
    agg = run_trace.build_aggregate(db)
    assert err.code not in agg["refusal_codes_never_recorded"]
    capsys.readouterr()
    assert main(["run-trace", "--db", str(db), "report", "--all"]) == 0
    out = capsys.readouterr().out
    assert f"{err.code}: 1" in out
    assert "never fired in recorded features (not proof the rule is dead)" in out


def test_refusal_before_feature_exists_is_counted_in_aggregate(tmp_path):
    ctl, db = _make(tmp_path)
    with pytest.raises(ControllerError):
        ctl.get_feature("ghost")
    agg = run_trace.build_aggregate(db)
    assert sum(agg["summary"]["controller_refusals_by_code"].values()) == 1


def test_refusal_method_stations_name_real_methods():
    # dir(), not vars(): since #278 public methods live on mixins in Controller's MRO.
    public = {n for n in dir(Controller) if not n.startswith("_") and inspect.isfunction(getattr(Controller, n))}
    assert set(run_trace.REFUSAL_METHOD_STATIONS) <= public
    assert set(run_trace.REFUSAL_METHOD_STATIONS.values()) <= set(run_trace.STATIONS)
