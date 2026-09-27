"""stuck-card-monitor.py: the three STUCK verdicts, and its read-only promise.

The monitor's whole value is that it names a card nobody can otherwise see: a
`running` row the reaper skips because its heartbeat is fresh. So the tests
assert the verdict per condition, and separately assert the board is unchanged
afterwards — a monitor that mutates the board is a reaper wearing a hat.
"""
import importlib.util
import json
import pathlib
import sqlite3
import subprocess
import sys
import time

_SCRIPTS = pathlib.Path(__file__).resolve().parent.parent / "scripts"
_TOOL = _SCRIPTS / "stuck-card-monitor.py"

spec = importlib.util.spec_from_file_location("stuck_card_monitor", _TOOL)
assert spec is not None and spec.loader is not None
mon = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mon)

# The columns the monitor reads, with the live board's real types.
SCHEMA = """
CREATE TABLE tasks (
    id TEXT PRIMARY KEY, title TEXT, status TEXT, started_at INTEGER,
    max_runtime_seconds INTEGER, last_heartbeat_at INTEGER, current_run_id INTEGER
);
CREATE TABLE task_runs (
    id INTEGER PRIMARY KEY, task_id TEXT, started_at INTEGER,
    max_runtime_seconds INTEGER, last_heartbeat_at INTEGER
);
"""

STALE = mon.STALE_TIMEOUT_SECONDS
GAP = mon.STALE_HEARTBEAT_GAP_SECONDS


def _board(tmp_path, now):
    """A board with one card per verdict plus a healthy one. Returns the path."""
    db = tmp_path / "kanban.db"
    con = sqlite3.connect(db)
    con.executescript(SCHEMA)
    rows = [
        # id, title, status, started_at, max_runtime, heartbeat, run
        ("t_unbound", "no cap at all", "running", now - 60, None, now - 10, None),
        ("t_overdue", "past its own cap", "running", now - 900, 600, now - 5, None),
        ("t_spinning", "ancient, still beating", "running", now - STALE - 120,
         100_000, now - 30, None),
        ("t_healthy", "young, in-bound, old beat", "running", now - 120, 3600,
         now - 2 * GAP, None),
        # the run's started_at wins over the task's, as the reaper's query has it
        ("t_runover", "task restarted, run is old", "running", now - 50, 600,
         now - 5, 1),
    ]
    con.executemany(
        "INSERT INTO tasks (id, title, status, started_at, max_runtime_seconds,"
        " last_heartbeat_at, current_run_id) VALUES (?,?,?,?,?,?,?)", rows)
    con.execute("INSERT INTO task_runs (id, task_id, started_at) VALUES (1,'t_runover',?)",
                (now - 1000,))
    con.commit()
    con.close()
    return db


def _verdicts(db, now):
    return {f["id"]: f["reason"] for f in mon.find_stuck(str(db), now=now)}


def _snapshot(db):
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        return (con.execute("SELECT count(*) FROM sqlite_master").fetchone(),
                con.execute("SELECT * FROM tasks ORDER BY id").fetchall(),
                con.execute("SELECT * FROM task_runs ORDER BY id").fetchall())
    finally:
        con.close()


def _run(*args):
    return subprocess.run([sys.executable, str(_TOOL), *args],
                          capture_output=True, text=True)


class TestVerdicts:
    def test_one_card_per_condition(self, tmp_path):
        now = int(time.time())
        v = _verdicts(_board(tmp_path, now), now)
        assert v == {"t_unbound": "UNBOUND", "t_overdue": "OVERDUE",
                     "t_spinning": "SPINNING", "t_runover": "OVERDUE"}

    def test_healthy_card_is_quiet(self, tmp_path):
        """Young + in-bound + old heartbeat: the reaper's case, not ours."""
        now = int(time.time())
        v = _verdicts(_board(tmp_path, now), now)
        assert "t_healthy" not in v

    def test_only_running_cards_are_judged(self, tmp_path):
        now = int(time.time())
        db = _board(tmp_path, now)
        con = sqlite3.connect(db)
        con.execute("UPDATE tasks SET status='ready' WHERE id='t_unbound'")
        con.commit()
        con.close()
        assert "t_unbound" not in _verdicts(db, now)

    def test_namings_carry_age_and_the_numbers(self, tmp_path):
        now = int(time.time())
        hit = {f["id"]: f for f in mon.find_stuck(str(_board(tmp_path, now)), now=now)}
        spin = hit["t_spinning"]
        assert spin["elapsed_seconds"] >= STALE
        assert spin["heartbeat_age_seconds"] < GAP
        assert round(spin["age_minutes"], 1) == round(
            spin["elapsed_seconds"] / 60, 1)
        assert hit["t_overdue"]["max_runtime_seconds"] == 600
        assert hit["t_unbound"]["max_runtime_seconds"] is None


class TestReadOnly:
    def test_the_board_is_not_modified(self, tmp_path):
        now = int(time.time())
        db = _board(tmp_path, now)
        before = _snapshot(db)
        assert mon.find_stuck(str(db), now=now)          # the inspection
        _run("--db", str(db))                             # the CLI, too
        assert _snapshot(db) == before


class TestCli:
    def test_json_is_one_object_per_offending_card(self, tmp_path):
        now = int(time.time())
        p = _run("--db", str(_board(tmp_path, now)), "--json")
        assert p.returncode == 1, p.stderr
        rows = json.loads(p.stdout)
        assert {r["id"] for r in rows} == {"t_unbound", "t_overdue",
                                           "t_spinning", "t_runover"}
        assert {r["reason"] for r in rows} == {"UNBOUND", "OVERDUE", "SPINNING"}

    def test_text_output_names_every_card(self, tmp_path):
        now = int(time.time())
        p = _run("--db", str(_board(tmp_path, now)))
        assert p.returncode == 1
        for tid in ("t_unbound", "t_overdue", "t_spinning"):
            assert tid in p.stdout, tid
        assert "t_healthy" not in p.stdout

    def test_clean_board_exits_zero(self, tmp_path):
        now = int(time.time())
        db = _board(tmp_path, now)
        con = sqlite3.connect(db)
        con.execute("DELETE FROM tasks")
        con.execute("INSERT INTO tasks (id, title, status, started_at,"
                    " max_runtime_seconds, last_heartbeat_at)"
                    " VALUES ('t_fine','ok','running',?,600,?)", (now - 10, now - 10))
        con.commit()
        con.close()
        p = _run("--db", str(db), "--json")
        assert p.returncode == 0, p.stderr
        assert json.loads(p.stdout) == []

    def test_missing_db_is_a_message_not_a_traceback(self, tmp_path):
        p = _run("--db", str(tmp_path / "nope.db"))
        assert p.returncode != 0
        assert "Traceback" not in p.stderr
        assert "nope.db" in p.stderr

    def test_a_file_that_is_not_a_board_is_a_message(self, tmp_path):
        junk = tmp_path / "junk.db"
        junk.write_text("not sqlite")
        p = _run("--db", str(junk))
        assert p.returncode != 0
        assert "Traceback" not in p.stderr
