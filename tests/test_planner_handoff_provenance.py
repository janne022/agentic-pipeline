import json
from agentic_pipeline.mergeprovenance import trusted_review
from test_mergeprovenance import board, REPO, HEAD, COMMENT


def _planner_handoff(board):
    conn, task, implementer, reviewer = board
    conn.execute("UPDATE task_runs SET status='review' WHERE id=?", (reviewer,))
    conn.execute("UPDATE task_events SET kind='review_requested',payload=? WHERE run_id=? AND kind='completed'", (
        json.dumps({'phase':'planner_approval','implementer':'backend-worker','reviewer':'planner'}), reviewer,
    ))
    conn.execute("INSERT INTO task_runs VALUES(3,?,'planner','running',NULL,12,NULL,'{}')", (task,))
    conn.execute("INSERT INTO task_events VALUES(6,?,3,'claimed',?,12)", (task,json.dumps({'run_id':3,'source_status':'review'})))
    conn.commit()
    return conn, task


def test_planner_handoff_preserves_independent_qa_receipt(board):
    conn, _ = _planner_handoff(board)
    assert trusted_review(REPO, 9, HEAD, COMMENT)
    conn.execute("UPDATE task_runs SET profile='backend-worker' WHERE id=3")
    conn.commit()
    assert not trusted_review(REPO, 9, HEAD, COMMENT)


def test_planner_handoff_rejects_unknown_lifecycle_event(board):
    conn, task = _planner_handoff(board)
    assert trusted_review(REPO, 9, HEAD, COMMENT)
    conn.execute("INSERT INTO task_events VALUES(7,?,3,'reassigned','{}',13)", (task,))
    conn.commit()
    assert not trusted_review(REPO, 9, HEAD, COMMENT)
