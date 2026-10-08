import json
import sqlite3

from hermes_pipeline.mergeprovenance import trusted_review


def test_trusted_review_requires_independent_completed_run_and_exact_binding(monkeypatch, tmp_path):
    db = tmp_path / "kanban.db"
    with sqlite3.connect(db) as conn:
        conn.executescript("""
            CREATE TABLE task_runs (
                id INTEGER, task_id TEXT, profile TEXT, status TEXT,
                outcome TEXT, ended_at TEXT, metadata TEXT
            );
            CREATE TABLE task_events (task_id TEXT, run_id INTEGER, kind TEXT, payload TEXT);
        """)
        conn.execute("INSERT INTO task_runs VALUES (1,'task','qa-judge','done','completed','now',?)", (
            json.dumps({"published_pr": "janne022/hermes-pipeline#9",
                        "reviewed_head": "a" * 40,
                        "review_comment_url": "https://example.test/review"}),))
        conn.execute("INSERT INTO task_events VALUES ('task',2,'review_requested',?)", (
            json.dumps({"implementer": "backend-worker", "reviewer": "qa-judge"}),))
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db))
    comment = {"html_url": "https://example.test/review"}
    assert not trusted_review("janne022/hermes-pipeline", 9, "a" * 40, comment)  # g0:allow:secrets t_28a25e85
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE task_events SET run_id=1")
    assert trusted_review("janne022/hermes-pipeline", 9, "a" * 40, comment)  # g0:allow:secrets t_28a25e85
    assert not trusted_review("janne022/hermes-pipeline", 9, "b" * 40, comment)  # g0:allow:secrets t_28a25e85
    assert not trusted_review("janne022/hermes-pipeline", 9, "a" * 40,  # g0:allow:secrets t_28a25e85
                              {"html_url": "https://example.test/other"})
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE task_runs SET profile='backend-worker'")
    assert not trusted_review("janne022/hermes-pipeline", 9, "a" * 40, comment)  # g0:allow:secrets t_28a25e85
