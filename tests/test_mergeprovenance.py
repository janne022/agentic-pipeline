"""Portable lifecycle regressions; set HERMES_NATIVE_SOURCE for real native API probes."""
import json
import os
import sqlite3

import pytest

from hermes_pipeline.mergeprovenance import ProvenanceError, trusted_review

REPO = "janne022/hermes-pipeline"  # g0:allow:secrets t_2f8897a3 non-secret fixture repository identifier; authorized by t_28a25e85
HEAD = "a" * 40
PR_URL = "https://github.com/janne022/hermes-pipeline/pull/9"
COMMENT = {"id": 19, "html_url": "https://github.com/janne022/hermes-pipeline/pull/9#issuecomment-19"}
METADATA = {"published_pr": PR_URL, "reviewed_head": HEAD,
            "review_comment_id": COMMENT["id"], "review_comment_url": COMMENT["html_url"]}


@pytest.fixture
def board(monkeypatch, tmp_path):
    db = tmp_path / "native-test-board" / "kanban.db"
    db.parent.mkdir()
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db))
    monkeypatch.setenv("HERMES_HOME", str(tmp_path / "hermes-home"))
    for name in ("HERMES_KANBAN_TASK", "HERMES_KANBAN_BOARD", "HERMES_KANBAN_WORKSPACE"):  # g0:allow:secrets t_2f8897a3 non-secret environment variable identifiers; authorized by t_28a25e85
        monkeypatch.delenv(name, raising=False)
    native = None
    if source := os.environ.get("HERMES_NATIVE_SOURCE"):  # g0:allow:secrets t_2f8897a3 non-secret environment variable identifier; authorized by t_28a25e85
        monkeypatch.syspath_prepend(source)
        from hermes_cli import kanban_db as native
        native.init_db(db)
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    if native is not None:
        # Disable notifications only; the lifecycle and provenance writes are real.
        monkeypatch.setattr(native, "_fire_task_hook", lambda *a, **kw: None)
        task = native.create_task(conn, title="Native provenance regression", assignee="backend-worker",
                                  workspace_kind="scratch", completion_contract=REPO)
        implementer = native.claim_task(conn, task).current_run_id
        assert native.request_review(conn, task, summary="Ready for independent review",
                                     reviewer="qa-judge", expected_run_id=implementer)
        reviewer = native.claim_review_task(conn, task).current_run_id
        from hermes_cli import kanban_pr_acceptance_store
        monkeypatch.setattr(kanban_pr_acceptance_store, "collect_acceptance",
                            lambda contract, pr, **kw: {"ok": True, "classification": "accepted",
                                                       "pr_url": pr, "head_sha": HEAD, "checks": []})
        assert native.complete_task(conn, task, summary="Independent review approved",
                                    metadata=METADATA, expected_run_id=reviewer, fire_lifecycle_hook=False)
        kinds = [row[0] for row in conn.execute(
            "SELECT kind FROM task_events WHERE run_id=? ORDER BY id", (reviewer,))]
        assert kinds == ["claimed", "pr_acceptance", "completed"]
    else:
        # Native table/row shapes for CI, which does not install Hermes Agent.
        conn.executescript("""
            CREATE TABLE task_runs (id INTEGER PRIMARY KEY, task_id TEXT, profile TEXT,
                status TEXT, outcome TEXT, started_at INTEGER, ended_at INTEGER, metadata TEXT);
            CREATE TABLE task_events (id INTEGER PRIMARY KEY, task_id TEXT, run_id INTEGER,
                kind TEXT, payload TEXT, created_at INTEGER);
        """)
        task, implementer, reviewer = "task", 1, 2
        conn.execute("INSERT INTO task_runs VALUES (1,?,'backend-worker','review','review_requested',10,11,'{}')", (task,))
        conn.execute("INSERT INTO task_runs VALUES (2,?,'qa-judge','done','completed',11,12,?)", (task, json.dumps(METADATA)))
        for event_id, run, kind, payload, at in (
            (1, 1, "claimed", {"run_id": 1}, 10),
            (2, 1, "review_requested", {"implementer": "backend-worker", "reviewer": "qa-judge"}, 11),
            (3, 1, "pr_acceptance", {}, 11),
            (4, 2, "claimed", {"run_id": 2, "source_status": "review"}, 11),
            (5, 2, "completed", {}, 12),
        ):
            conn.execute("INSERT INTO task_events VALUES (?,?,?,?,?,?)", (event_id, task, run, kind, json.dumps(payload), at))
        conn.commit()
    assert implementer != reviewer
    yield conn, task, implementer, reviewer
    conn.close()


def test_native_review_chain_accepts_distinct_implementer_and_reviewer_runs(board):
    assert trusted_review(REPO, 9, HEAD, COMMENT)


def test_native_request_origin_status_is_accepted(board):
    conn, task, implementer, reviewer = board
    conn.execute("UPDATE task_runs SET status='review' WHERE id=?", (implementer,))
    conn.commit()
    assert trusted_review(REPO, 9, HEAD, COMMENT)


def test_native_ready_task_review_request_uses_synthesized_origin(board, monkeypatch):
    if not os.environ.get("HERMES_NATIVE_SOURCE"):  # g0:allow:secrets t_068b4c5f non-secret environment variable identifier
        pytest.skip("native producer lifecycle requires HERMES_NATIVE_SOURCE")
    from hermes_cli import kanban_db as native
    from hermes_cli import kanban_pr_acceptance_store

    conn, _, _, _ = board
    task = native.create_task(conn, title="Ready handoff provenance", assignee="backend-worker",
                              workspace_kind="scratch", completion_contract=REPO)
    assert native.request_review(conn, task, summary="Operator requests review from ready task",
                                 reviewer="qa-judge")
    implementer = conn.execute("SELECT run_id FROM task_events WHERE task_id=? AND kind='review_requested'",
                              (task,)).fetchone()[0]
    reviewer = native.claim_review_task(conn, task).current_run_id
    unique_comment = {"id": 29, "html_url": "https://github.com/janne022/hermes-pipeline/pull/9#issuecomment-29"}
    unique_metadata = {**METADATA, "review_comment_id": unique_comment["id"],
                       "review_comment_url": unique_comment["html_url"]}
    monkeypatch.setattr(kanban_pr_acceptance_store, "collect_acceptance",
                        lambda contract, pr, **kw: {"ok": True, "classification": "accepted",
                                                   "pr_url": pr, "head_sha": HEAD, "checks": []})
    assert native.complete_task(conn, task, summary="Independent review approved", metadata=unique_metadata,
                                expected_run_id=reviewer, fire_lifecycle_hook=False)
    origin = conn.execute("SELECT status,outcome FROM task_runs WHERE id=?", (implementer,)).fetchone()
    assert tuple(origin) == ("review_requested", "review_requested")
    assert trusted_review(REPO, 9, HEAD, unique_comment)


def test_ready_origin_run_is_not_accepted_as_a_completed_handoff(board):
    conn, task, implementer, reviewer = board
    conn.execute("UPDATE task_runs SET status='ready' WHERE id=?", (implementer,))
    conn.commit()
    assert not trusted_review(REPO, 9, HEAD, COMMENT)


def test_review_requested_origin_status_is_accepted_as_a_completed_handoff(board):
    conn, _, implementer, _ = board
    conn.execute("UPDATE task_runs SET status='review_requested' WHERE id=?", (implementer,))
    conn.commit()
    assert trusted_review(REPO, 9, HEAD, COMMENT)


@pytest.mark.parametrize("damage", [
    "unrelated_run", "prior_run", "superseded", "non_review_claim", "missing_claim",
    "ambiguous_claim", "missing_request_run", "wrong_request_profile", "wrong_request_outcome",
    "missing_claim_run", "payload_run_mismatch", "malformed_claim", "wrong_task",
    "self_review", "wrong_profile", "unfinished", "invalidated", "reopened",
    "claim_before_request", "completion_before_claim", "missing_completion", "ambiguous_completion",
    "changed_pr", "changed_head", "changed_comment_id", "changed_comment_url",
])
def test_review_chain_rejects_broken_linkage(board, damage):
    conn, task, implementer, reviewer = board
    request = conn.execute("SELECT * FROM task_events WHERE kind='review_requested'").fetchone()
    claim = conn.execute("SELECT * FROM task_events WHERE kind='claimed' AND run_id=?", (reviewer,)).fetchone()
    completion = conn.execute("SELECT * FROM task_events WHERE kind='completed'").fetchone()
    if damage in ("unrelated_run", "prior_run"):
        conn.execute("UPDATE task_events SET run_id=? WHERE id=?", (reviewer + 100, claim["id"]))
        if damage == "prior_run":
            conn.execute("UPDATE task_runs SET ended_at=0 WHERE id=?", (reviewer,))
    elif damage in ("superseded", "invalidated", "reopened"):
        kind = {"superseded": "review_requested", "invalidated": "changes_requested", "reopened": "promoted"}[damage]
        conn.execute("INSERT INTO task_events (task_id,run_id,kind,payload,created_at) VALUES (?,?,?,?,?)",
                     (task, implementer, kind, request["payload"], completion["created_at"]))
    elif damage in ("non_review_claim", "payload_run_mismatch", "malformed_claim"):
        payload = {"non_review_claim": '{"run_id": %d}' % reviewer,
                   "payload_run_mismatch": json.dumps({"run_id": implementer, "source_status": "review"}),
                   "malformed_claim": "[]"}[damage]
        conn.execute("UPDATE task_events SET payload=? WHERE id=?", (payload, claim["id"]))
    elif damage in ("missing_claim", "missing_completion"):
        conn.execute("DELETE FROM task_events WHERE id=?", ((claim if damage == "missing_claim" else completion)["id"],))
    elif damage in ("ambiguous_claim", "ambiguous_completion"):
        row = claim if damage == "ambiguous_claim" else completion
        conn.execute("INSERT INTO task_events (task_id,run_id,kind,payload,created_at) VALUES (?,?,?,?,?)",
                     tuple(row[k] for k in ("task_id", "run_id", "kind", "payload", "created_at")))
    elif damage == "missing_request_run":
        conn.execute("UPDATE task_events SET run_id=NULL WHERE id=?", (request["id"],))
    elif damage == "missing_claim_run":
        conn.execute("DELETE FROM task_runs WHERE id=?", (reviewer,))
    elif damage == "wrong_request_profile":
        conn.execute("UPDATE task_runs SET profile='other' WHERE id=?", (implementer,))
    elif damage == "wrong_request_outcome":
        conn.execute("UPDATE task_runs SET outcome='completed' WHERE id=?", (implementer,))
    elif damage == "wrong_task":
        conn.execute("UPDATE task_runs SET task_id='other' WHERE id=?", (reviewer,))
    elif damage in ("self_review", "wrong_profile"):
        conn.execute("UPDATE task_runs SET profile='backend-worker' WHERE id=?", (reviewer,))
        if damage == "self_review":
            conn.execute("UPDATE task_events SET payload=? WHERE id=?",
                         (json.dumps({"implementer": "backend-worker", "reviewer": "backend-worker"}), request["id"]))
    elif damage == "unfinished":
        conn.execute("UPDATE task_runs SET ended_at=NULL WHERE id=?", (reviewer,))
    elif damage == "claim_before_request":
        conn.execute("UPDATE task_events SET created_at=0 WHERE id=?", (claim["id"],))
    elif damage == "completion_before_claim":
        conn.execute("UPDATE task_runs SET ended_at=0 WHERE id=?", (reviewer,))
    else:
        metadata = dict(METADATA)
        key, value = {"changed_pr": ("published_pr", REPO + "#10"),
                      "changed_head": ("reviewed_head", "b" * 40),
                      "changed_comment_id": ("review_comment_id", 20),
                      "changed_comment_url": ("review_comment_url", COMMENT["html_url"] + "x")}[damage]
        metadata[key] = value
        conn.execute("UPDATE task_runs SET metadata=? WHERE id=?", (json.dumps(metadata), reviewer))
    conn.commit()
    try:
        assert not trusted_review(REPO, 9, HEAD, COMMENT)
    except ProvenanceError:
        pass  # Malformed evidence is also a fail-closed outcome for consumers.


def test_review_metadata_must_match_requested_pr_head_and_comment(board):
    assert not trusted_review(REPO, 10, HEAD, COMMENT)
    assert not trusted_review(REPO, 9, "b" * 40, COMMENT)
    assert not trusted_review(REPO, 9, HEAD, {"id": 20, "html_url": COMMENT["html_url"]})


@pytest.mark.parametrize("raw", ["[]", "null", "not-json"])
def test_malformed_run_metadata_fails_closed(board, raw):
    conn, task, implementer, reviewer = board
    conn.execute("UPDATE task_runs SET metadata=? WHERE id=?", (raw, reviewer))
    conn.commit()
    with pytest.raises(ProvenanceError):
        trusted_review(REPO, 9, HEAD, COMMENT)


def test_matching_prior_same_profile_run_cannot_replace_claimed_run(board):
    conn, task, implementer, reviewer = board
    conn.execute("UPDATE task_runs SET metadata='{}' WHERE id=?", (reviewer,))
    conn.execute("INSERT INTO task_runs (task_id,profile,status,outcome,started_at,ended_at,metadata) "
                 "VALUES (?,'qa-judge','done','completed',0,1,?)", (task, json.dumps(METADATA)))
    conn.commit()
    assert not trusted_review(REPO, 9, HEAD, COMMENT)


@pytest.mark.parametrize("kind", ["blocked", "status", "review_reopened", "reclaimed", "assigned"])
def test_later_transition_invalidates_review(board, kind):
    conn, task, implementer, reviewer = board
    conn.execute("INSERT INTO task_events (task_id,run_id,kind,payload,created_at) "
                 "SELECT task_id,run_id,?,'{}',created_at FROM task_events WHERE kind='completed'", (kind,))
    conn.commit()
    assert not trusted_review(REPO, 9, HEAD, COMMENT)


@pytest.mark.parametrize("kind", ["crashed", "rate_limited", "timed_out", "spawn_failed", "respawn_guarded", "delivery_refused"])
def test_post_review_failure_events_are_not_assumed_harmless(board, kind):
    conn, task, _, reviewer = board
    conn.execute("INSERT INTO task_events (task_id,run_id,kind,payload,created_at) VALUES (?,?,?,'{}',13)",
                 (task, reviewer, kind))
    conn.commit()
    assert not trusted_review(REPO, 9, HEAD, COMMENT)


@pytest.mark.parametrize("fingerprint", ["host|fingerprint", 123456])
def test_completed_reviewer_reap_preserves_receipt(board, fingerprint):
    conn, task, _, reviewer = board
    ended = conn.execute("SELECT ended_at FROM task_runs WHERE id=?", (reviewer,)).fetchone()[0]
    evidence = {"pid": 123, "prev_pid": 123, "worker_started_at": fingerprint,
                "host_local": True, "termination_attempted": True, "terminated": True}
    conn.execute("INSERT INTO task_events (task_id,run_id,kind,payload,created_at) VALUES (?,?,?,?,?)",
                 (task, reviewer, "terminal_worker_reaped", json.dumps(evidence), ended + 1))
    conn.commit()
    assert trusted_review(REPO, 9, HEAD, COMMENT)


def test_native_reaper_event_preserves_completed_review(board, monkeypatch):
    if not os.environ.get("HERMES_NATIVE_SOURCE"):  # g0:allow:secrets #138 public test configuration key
        pytest.skip("native producer lifecycle requires HERMES_NATIVE_SOURCE")
    from hermes_cli import kanban_db as native
    from hermes_cli import kanban_db_dispatch as dispatch

    conn, task, _, reviewer = board
    ended = conn.execute("SELECT ended_at FROM task_runs WHERE id=?", (reviewer,)).fetchone()[0]
    conn.execute("UPDATE task_runs SET worker_pid=123, worker_started_at=?, claim_lock=? WHERE id=?",
                 ("host|fingerprint", native._host_prefix() + "test", reviewer))
    conn.commit()
    monkeypatch.setattr(dispatch.time, "time", lambda: ended + dispatch.TERMINAL_WORKER_REAP_GRACE_SECONDS + 1)
    monkeypatch.setattr(dispatch, "_worker_alive", lambda *args: True)
    monkeypatch.setattr(dispatch, "_terminate_reclaimed_worker", lambda *args, **kwargs: {  # g0:allow:secrets #138 public test hook
        "prev_pid": 123, "host_local": True, "termination_attempted": True,
        "terminated": True, "sigkill": False,
    })
    assert dispatch.reap_terminal_workers(conn) == [task]
    assert conn.execute("SELECT COUNT(*) FROM task_events WHERE kind='terminal_worker_reaped' AND run_id=?",
                        (reviewer,)).fetchone()[0] == 1
    assert trusted_review(REPO, 9, HEAD, COMMENT)


@pytest.mark.parametrize("damage", ["wrong_run", "before_end", "before_completion", "no_fingerprint", "not_local", "not_terminated", "boolean_pid", "invalidating_event"])
def test_ambiguous_reap_or_later_transition_invalidates_receipt(board, damage):
    conn, task, implementer, reviewer = board
    ended = conn.execute("SELECT ended_at FROM task_runs WHERE id=?", (reviewer,)).fetchone()[0]
    evidence = {"pid": 123, "prev_pid": 123, "worker_started_at": "host|fingerprint",
                "host_local": True, "termination_attempted": True, "terminated": True}
    if damage == "no_fingerprint": evidence["worker_started_at"] = None
    if damage == "not_local": evidence["host_local"] = False
    if damage == "not_terminated": evidence["terminated"] = False
    if damage == "boolean_pid": evidence.update(pid=1, prev_pid=True)
    run_id = implementer if damage == "wrong_run" else reviewer
    timestamp = ended - 1 if damage == "before_end" else ended + 1
    if damage == "before_completion":
        conn.execute("UPDATE task_events SET created_at=? WHERE task_id=? AND run_id=? AND kind='completed'",
                     (ended + 2, task, reviewer))
    conn.execute("INSERT INTO task_events (task_id,run_id,kind,payload,created_at) VALUES (?,?,?,?,?)",
                 (task, run_id, "terminal_worker_reaped", json.dumps(evidence), timestamp))
    if damage == "invalidating_event":
        conn.execute("INSERT INTO task_events (task_id,run_id,kind,payload,created_at) VALUES (?,?,?,'{}',?)",
                     (task, reviewer, "review_reopened", ended + 2))
    conn.commit()
    assert not trusted_review(REPO, 9, HEAD, COMMENT)


@pytest.mark.parametrize("outcome", ["crashed", "rate_limited", "timed_out", "spawn_failed"])
@pytest.mark.parametrize("transition", [None, "status", "review_reopened", "blocked", "completed", "edited"])
def test_failed_review_retry_never_discards_other_events(board, outcome, transition):
    if os.environ.get("HERMES_NATIVE_SOURCE"):  # g0:allow:secrets #138 public test configuration key
        pytest.skip("portable historical event fixture")
    conn, task, _, _ = board
    conn.execute("UPDATE task_events SET id=id+10 WHERE id>=4")
    conn.execute("INSERT INTO task_runs VALUES (3,?,'qa-judge','review',?,11,11,'{}')", (task, outcome))
    conn.execute("INSERT INTO task_events VALUES (4,?,3,'claimed',?,11)",
                 (task, json.dumps({"run_id": 3, "source_status": "review"})))
    if transition:
        conn.execute("INSERT INTO task_events VALUES (5,?,3,?,'{}',11)", (task, transition))
    conn.execute("INSERT INTO task_events VALUES (6,?,3,?,'{}',11)", (task, outcome))
    conn.commit()
    assert trusted_review(REPO, 9, HEAD, COMMENT) is (transition is None)


def test_event_id_order_is_required_even_when_timestamps_tie(board):
    conn, task, implementer, reviewer = board
    conn.execute("UPDATE task_events SET id=-id WHERE kind='claimed' AND run_id=?", (reviewer,))
    conn.commit()
    assert not trusted_review(REPO, 9, HEAD, COMMENT)


@pytest.mark.parametrize("value", ["prefix " + REPO + "#9", REPO + "#9suffix"])
def test_published_pr_is_an_exact_identifier(board, value):
    conn, task, implementer, reviewer = board
    metadata = {**METADATA, "published_pr": value}
    conn.execute("UPDATE task_runs SET metadata=? WHERE id=?", (json.dumps(metadata), reviewer))
    conn.commit()
    assert not trusted_review(REPO, 9, HEAD, COMMENT)


def test_comment_only_event_does_not_invalidate_review(board):
    conn, task, implementer, reviewer = board
    conn.execute("INSERT INTO task_events (task_id,kind,payload,created_at) "
                 "SELECT task_id,'commented','{}',created_at FROM task_events WHERE kind='completed'")
    conn.commit()
    assert trusted_review(REPO, 9, HEAD, COMMENT)


@pytest.mark.parametrize("kind", ["heartbeat", "spawned"])
def test_worker_observations_do_not_invalidate_review(board, kind):
    conn, task, implementer, reviewer = board
    conn.execute("INSERT INTO task_events (task_id,run_id,kind,payload,created_at) "
                 "SELECT task_id,run_id,?, '{}',created_at FROM task_events WHERE kind='claimed' AND run_id=?",
                 (kind, reviewer))
    conn.commit()
    assert trusted_review(REPO, 9, HEAD, COMMENT)


def test_latest_valid_review_chain_survives_earlier_review_request(board):
    conn, task, implementer, reviewer = board
    conn.execute("INSERT INTO task_events (id,task_id,run_id,kind,payload,created_at) "
                 "SELECT -id,task_id,run_id,kind,payload,created_at-2 FROM task_events "
                 "WHERE kind='review_requested'")
    conn.commit()
    assert trusted_review(REPO, 9, HEAD, COMMENT)


@pytest.mark.parametrize("kind", ["claimed", "completed"])
def test_duplicate_linkage_before_request_is_ambiguous(board, kind):
    conn, task, implementer, reviewer = board
    conn.execute("INSERT INTO task_events (id,task_id,run_id,kind,payload,created_at) "
                 "SELECT -id,task_id,run_id,kind,payload,created_at FROM task_events "
                 "WHERE kind=? AND run_id=?", (kind, reviewer))
    conn.commit()
    assert not trusted_review(REPO, 9, HEAD, COMMENT)


@pytest.mark.parametrize("raw", ["[]", "null", "not-json"])
def test_malformed_request_fails_closed(board, raw):
    conn, task, implementer, reviewer = board
    conn.execute("UPDATE task_events SET payload=? WHERE kind='review_requested'", (raw,))
    conn.commit()
    with pytest.raises(ProvenanceError):
        trusted_review(REPO, 9, HEAD, COMMENT)


@pytest.mark.parametrize("damage", [None, "wrong_run", "before_completion", "unsafe_fields", "malformed", "changed_head"])
def test_post_completion_receipt_edit_preserves_only_valid_review(board, damage):
    conn, task, implementer, reviewer = board
    completion = conn.execute("SELECT * FROM task_events WHERE kind='completed' AND run_id=?", (reviewer,)).fetchone()
    # Reproduce a real reviewer completing before its operator transports publication.
    conn.execute("UPDATE task_runs SET metadata=? WHERE id=?", (json.dumps({**METADATA, "review_comment_id": None, "review_comment_url": None}), reviewer))
    conn.commit()
    assert not trusted_review(REPO, 9, HEAD, COMMENT)
    metadata = {**METADATA, "reviewed_head": "b" * 40} if damage == "changed_head" else METADATA
    conn.execute("UPDATE task_runs SET metadata=? WHERE id=?", (json.dumps(metadata), reviewer))
    fields = ["assignee"] if damage == "unsafe_fields" else ["result", "summary", "metadata"]
    payload = "[]" if damage == "malformed" else json.dumps({"fields": fields})
    at = completion["created_at"] - 1 if damage == "before_completion" else completion["created_at"]
    conn.execute("INSERT INTO task_events (task_id,run_id,kind,payload,created_at) VALUES (?,?,?,?,?)",
                 (task, implementer if damage == "wrong_run" else reviewer, "edited", payload, at))
    conn.commit()
    assert trusted_review(REPO, 9, HEAD, COMMENT) is (damage is None)


def test_aborted_qa_and_timed_out_planner_do_not_erase_completed_review(board):
    if os.environ.get("HERMES_NATIVE_SOURCE"):  # g0:allow:secrets t_ff4c1144 non-secret native-fixture selector
        pytest.skip("portable historical event fixture; native lifecycle is covered separately")
    conn, task, implementer, reviewer = board
    conn.execute("UPDATE task_events SET id=id+10 WHERE id>=4")
    conn.execute("UPDATE task_runs SET status='review' WHERE id=?", (reviewer,))
    conn.execute("UPDATE task_events SET kind='review_requested',payload=? WHERE id=15",
                 (json.dumps({'phase': 'planner_approval', 'implementer': 'backend-worker', 'reviewer': 'planner'}),))
    conn.execute("INSERT INTO task_runs VALUES (3,?,'qa-judge','review','reclaimed',11,11,'{}')", (task,))
    conn.execute("INSERT INTO task_runs VALUES (4,?,'planner','review','timed_out',12,13,'{}')", (task,))
    for event_id, run, kind, payload, at in (
        (4, 3, 'claimed', {'run_id': 3, 'source_status': 'review'}, 11),
        (5, 3, 'reclaimed', {}, 11),
        (6, None, 'gave_up', {}, 11),
        (7, None, 'unblocked', {}, 11),
        (17, 4, 'claimed', {'run_id': 4, 'source_status': 'review'}, 12),
        (18, 4, 'timed_out', {}, 13),
        (19, None, 'gave_up', {}, 13),
    ):
        conn.execute('INSERT INTO task_events VALUES (?,?,?,?,?,?)', (event_id, task, run, kind, json.dumps(payload), at))
    conn.commit()
    assert trusted_review(REPO, 9, HEAD, COMMENT)
    # A substantive earlier QA decision is not an aborted attempt.
    conn.execute("UPDATE task_runs SET outcome='changes_requested' WHERE id=3")
    conn.commit()
    assert not trusted_review(REPO, 9, HEAD, COMMENT)


@pytest.mark.parametrize("outcome", ["crashed", "rate_limited", "timed_out", "spawn_failed"])
@pytest.mark.parametrize("transition", [None, "status", "review_reopened", "blocked", "completed", "edited"])
def test_failed_review_retry_never_discards_other_events(board, outcome, transition):
    if os.environ.get("HERMES_NATIVE_SOURCE"):  # g0:allow:secrets #138 public test configuration key
        pytest.skip("portable historical event fixture; native lifecycle is covered separately")
    conn, task, _, _ = board
    conn.execute("UPDATE task_events SET id=id+10 WHERE id>=4")
    conn.execute("INSERT INTO task_runs VALUES (3,?,'qa-judge','review',?,11,11,'{}')", (task, outcome))
    conn.execute("INSERT INTO task_events VALUES (4,?,3,'claimed',?,11)",
                 (task, json.dumps({"run_id": 3, "source_status": "review"})))
    if transition:
        conn.execute("INSERT INTO task_events VALUES (5,?,3,?,'{}',11)", (task, transition))
    conn.execute("INSERT INTO task_events VALUES (6,?,3,?,'{}',11)", (task, outcome))
    conn.commit()
    assert trusted_review(REPO, 9, HEAD, COMMENT) is (transition is None)


def test_failed_claim_after_completed_review_is_not_treated_as_a_retry(board):
    if os.environ.get("HERMES_NATIVE_SOURCE"):  # g0:allow:secrets #138 public test configuration key
        pytest.skip("portable historical event fixture; native lifecycle is covered separately")
    conn, task, _, _ = board
    conn.execute("INSERT INTO task_runs VALUES (3,?,'qa-judge','review','crashed',13,14,'{}')", (task,))
    conn.execute("INSERT INTO task_events (task_id,run_id,kind,payload,created_at) VALUES (?,3,'claimed',?,13)",
                 (task, json.dumps({"run_id": 3, "source_status": "review"})))
    conn.execute("INSERT INTO task_events (task_id,run_id,kind,payload,created_at) VALUES (?,3,'crashed','{}',14)", (task,))
    conn.commit()
    assert not trusted_review(REPO, 9, HEAD, COMMENT)
