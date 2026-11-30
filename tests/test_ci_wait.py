import json
import sqlite3
import time
from types import SimpleNamespace

from agentic_pipeline import ci_wait


def _waiting_board(path, count=1):
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript("CREATE TABLE tasks(id TEXT, status TEXT, assignee TEXT); CREATE TABLE task_events(id INTEGER, task_id TEXT, kind TEXT, payload TEXT);")
    for i in range(count):
        task_id = f"task-{i}"
        conn.execute("INSERT INTO tasks VALUES (?, 'scheduled', 'implementer')", (task_id,))
        conn.execute("INSERT INTO task_events VALUES (?, ?, 'scheduled_wait', ?)",
                     (i + 1, task_id, json.dumps({"version": 1, "generation": i + 3,
                      "due_at": int(time.time()) - 1,
                      "consumer": {"repo": "acme/app", "pr": i + 10,
                                   "head": "a" * 40, "base": "main"},
                      "implementer": "implementer", "reviewer": "qa-judge"})))
    conn.commit()
    conn.close()


def _native(tmp_path, applied):
    db_path = tmp_path / "temporary-board.sqlite3"

    def connect():
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def apply(conn, task_id, **kwargs):
        applied.append((task_id, kwargs))
        return True

    return db_path, (SimpleNamespace(connect=connect), SimpleNamespace(apply_scheduled_wait_result=apply))


def test_tick_routes_passed_receipt_to_native_review_transition(monkeypatch, tmp_path):
    applied = []
    path, native = _native(tmp_path, applied)
    _waiting_board(path)
    monkeypatch.setattr(ci_wait, "_native", lambda: native)
    monkeypatch.setattr(ci_wait, "verdict", lambda *a: {"state": "passed", "head": "a" * 40, "base": "main"})

    result = ci_wait.tick()

    assert result == {"processed": 1, "results": [{"task": "task-0", "state": "passed"}]}
    task_id, args = applied[0]
    assert task_id == "task-0"
    assert args["verdict"] == "passed"
    assert args["reviewer"] == "qa-judge"
    assert args["expected_event_id"] == 1
    assert args["generation"] == 3
    assert args["expected_snapshot"]["status"] == "scheduled"


def test_tick_keeps_changed_pr_head_pending(monkeypatch, tmp_path):
    applied = []
    path, native = _native(tmp_path, applied)
    _waiting_board(path, count=2)
    monkeypatch.setattr(ci_wait, "_native", lambda: native)
    monkeypatch.setattr(ci_wait, "verdict", lambda *a: {"state": "passed", "head": "b" * 40, "base": "main"})

    result = ci_wait.tick(limit=1000)

    assert result["processed"] == 2
    assert [call[1]["verdict"] for call in applied] == ["pending", "pending"]
    assert all("head/base changed" in call[1]["error"] for call in applied)


def test_legacy_scheduled_tasks_do_not_starve_due_waits(monkeypatch, tmp_path):
    applied = []
    path, native = _native(tmp_path, applied)
    _waiting_board(path)
    conn = sqlite3.connect(path)
    conn.executemany("INSERT INTO tasks VALUES (?, 'scheduled', 'legacy')",
                     [(f"legacy-{i}",) for i in range(25)])
    conn.commit()
    conn.close()
    monkeypatch.setattr(ci_wait, "_native", lambda: native)
    monkeypatch.setattr(ci_wait, "verdict", lambda *a: {"state": "pending", "head": "a" * 40,
                                                          "base": "main", "retry_after": 60})

    result = ci_wait.tick(limit=1)

    assert result["results"] == [{"task": "task-0", "state": "pending"}]
    assert [call[0] for call in applied] == ["task-0"]


def test_observe_cli_is_read_only_and_emits_authoritative_receipt(monkeypatch, capsys):
    receipt = {"state": "pending", "head": "a" * 40, "base": "main"}
    monkeypatch.setattr(ci_wait, "verdict", lambda repo, number: receipt)
    monkeypatch.setattr(ci_wait, "_native", lambda: (_ for _ in ()).throw(AssertionError("must not import native writer")))
    assert ci_wait.main(["observe", "acme/app", "10"]) == 0
    assert json.loads(capsys.readouterr().out) == receipt


def test_observe_is_reachable_from_the_real_apipe_entrypoint(monkeypatch, capsys):
    from agentic_pipeline import cli, ci_wait
    receipt = {"state": "passed", "head": "a" * 40, "base": "main"}
    monkeypatch.setattr(ci_wait, "verdict", lambda repo, number: receipt)
    assert cli.main(["ci-wait", "observe", "acme/app", "10"]) == 0
    assert json.loads(capsys.readouterr().out) == receipt
