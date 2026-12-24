"""Controller policy for failed attempts (#151 part 2). Offline, deterministic."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from agentic_pipeline.testing_contracts import contract_hash as _contract_hash

from agentic_pipeline import _controller_features
from agentic_pipeline import failure_policy as fp
from agentic_pipeline import model_routing as mr
from agentic_pipeline import test_correction as tc
from agentic_pipeline.failure_handoff import HandoffConfig
from agentic_pipeline.run_trace import build_report
from test_controller import ATTESTING, TEST_REPO, _controller, _init_git_repo, _sample_contract

REPO_ROOT = Path(__file__).resolve().parents[2]
APPROVED = "TEST_CORRECTION_APPROVED"  # g0:allow:secrets #366 public event enum, not a credential
STRONG = ("openai-codex", "gpt-6.1-sol")
STANDARD = ("openai-codex", "gpt-6-luna")


def _router():
    data = json.loads((REPO_ROOT / ".apipe/model-policy.json").read_text(encoding="utf-8"))
    data["tiers"]["strong"] = {"provider": STRONG[0], "model": STRONG[1]}
    data["tiers"]["standard"] = {"provider": STANDARD[0], "model": STANDARD[1]}
    data["tiers"]["cheap"] = {"provider": STANDARD[0], "model": STANDARD[1]}
    avail = mr.StaticAvailability({"openai-codex": [STRONG[1], STANDARD[1]]})
    return mr.DispatchRouter(mr.validate_model_policy(data), avail)


def _git(repo, *a):
    return subprocess.check_output(["git", *a], cwd=repo, text=True).strip()


@pytest.fixture
def env(tmp_path):
    mod = _controller()
    repo = tmp_path / "repo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_a.py").write_text("def test_a():\n    assert 1\n")
    base = _init_git_repo(repo)
    ctrl = mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    state = ctrl.create_feature("f", repository=TEST_REPO, worktree_path=str(repo), branch="main", base_sha=base,
                                idempotency_key="create")
    contract = _sample_contract()
    state = ctrl.approve_contract("f", contract=contract, approver="planner", expected_revision=state["revision"],
                                  idempotency_key="approve")

    class E:
        pass
    e = E()
    e.mod, e.ctrl, e.repo, e.base, e.rev = mod, ctrl, repo, base, state["revision"]
    e.contract_hash = _contract_hash(contract)
    e.n = 0

    def fail(**kw):
        e.n += 1
        kw.setdefault("failing_ids", ["case-1"])
        return ctrl.record_failed_attempt("f", "M1", recorder="controller", idempotency_key=f"k{e.n}", **kw)

    def lease():
        e.n += 1
        return ctrl.acquire_lease("f", "M1", worker_id="w", run_id=f"r{e.n}",
                                  expected_revision=ctrl.get_feature("f")["revision"], idempotency_key=f"l{e.n}")
    e.fail, e.lease = fail, lease
    return e


def test_pure_decide_thresholds():
    cfg = fp.PolicyConfig()  # N=2, E=1
    assert [fp.decide("product", n, cfg) for n in (1, 2, 3)] == [
        fp.DECISION_RETRY, fp.DECISION_RETRY_STRONG, fp.DECISION_EXHAUSTED]
    for cls in ("infrastructure", "flaky"):
        assert fp.decide(cls, 99, cfg) == fp.DECISION_RETRY
    assert fp.decide("oracle", 1, cfg) == fp.DECISION_TEST_CORRECTION
    assert fp.decide("spec-ambiguity", 1, cfg) == fp.DECISION_OWNER


def test_attempts_recorded_and_audited(env):
    first = env.fail(output="boom 1")
    env.fail(output="boom 2")
    rows = env.ctrl.failure_attempts("f", "M1")
    assert [r["attempt_no"] for r in rows] == [1, 2] and first["handoff"]["excerpt"] == "boom 1"
    assert [r["product_streak"] for r in rows] == [1, 2]
    assert [r["decision"] for r in rows] == [fp.DECISION_RETRY, fp.DECISION_RETRY_STRONG]
    assert rows[1]["handoff"]["action"] == "escalate" and rows[1]["handoff"]["source_repair_attempts_used"] == 2
    # idempotent replay does not add an attempt
    env.ctrl.record_failed_attempt("f", "M1", recorder="controller", idempotency_key="k1", failing_ids=["case-1"])
    assert len(env.ctrl.failure_attempts("f")) == 2


def test_escalation_requests_strong_tier_and_exhaustion_blocks(env):
    env.fail()
    plan = env.ctrl.plan_retry("f", "M1", router=_router())
    assert plan["action"] == fp.DECISION_RETRY and plan["route"]["requested_tier"] == "standard"
    env.fail()
    plan = env.ctrl.plan_retry("f", "M1", router=_router())
    assert plan["action"] == fp.DECISION_RETRY_STRONG
    assert plan["route"]["requested_tier"] == "strong" and plan["route"]["resolved_model"] == STRONG[1]
    third = env.fail()  # the strong attempt also failed: budget exhausted
    assert third["decision"] == fp.DECISION_EXHAUSTED
    plan = env.ctrl.plan_retry("f", "M1", router=_router())
    assert plan == {"action": fp.DECISION_EXHAUSTED, "attempt": 3, "classification": "product", "retry": False}
    state = env.ctrl.get_feature("f")
    assert state["milestones"]["M1"]["state"] == "BLOCKED_EXTERNAL"
    with pytest.raises(env.mod.ControllerError):  # no completion path: no lease either
        env.lease()


def test_unavailable_strong_tier_is_not_downgraded(env):
    env.fail()
    env.fail()
    only_standard = mr.DispatchRouter(_router().policy, mr.StaticAvailability({"openai-codex": [STANDARD[1]]}))
    with pytest.raises(mr.ModelUnavailableError):
        env.ctrl.plan_retry("f", "M1", router=only_standard)


def test_owner_resolution_restarts_budget_and_keeps_evidence(env):
    for _ in range(3):
        env.fail()
    with pytest.raises(env.mod.ControllerError) as exc:
        env.ctrl.resolve_failure_decision("f", "M1", decider="controller", resolution="try again")
    assert exc.value.code == "self_resolution_refused"
    env.ctrl.resolve_failure_decision("f", "M1", decider="owner", resolution="granted one more try")
    assert env.fail()["product_streak"] == 1
    assert len(env.ctrl.failure_attempts("f", "M1")) == 4
    env.lease()  # lease works again


def test_infra_and_flake_neither_escalate_nor_consume_budget(env):
    env.fail()  # product 1
    for kw in ({"infrastructure_error": True}, {"passed_on_rerun": True}, {"infrastructure_error": True}):
        row = env.fail(**kw)
        assert row["decision"] == fp.DECISION_RETRY and row["consumed_budget"] == 0 and row["product_streak"] == 1
        assert row["handoff"]["action"] == "repair" and row["handoff"]["source_repair_attempts_used"] == 1
        plan = env.ctrl.plan_retry("f", "M1", router=_router())
        assert plan["retry"] and plan["route"]["requested_tier"] == "standard"
    # infra noise did not break or add to the streak: the second product failure is #2
    assert env.fail()["product_streak"] == 2


def test_product_failure_on_other_case_resets_streak(env):
    env.fail(failing_ids=["case-1"])
    assert env.fail(failing_ids=["case-2"])["product_streak"] == 1


def test_spec_ambiguity_is_a_decision_state_not_a_retry(env):
    row = env.fail(spec_ambiguous=True)
    assert row["decision"] == fp.DECISION_OWNER
    plan = env.ctrl.plan_retry("f", "M1", router=_router())
    assert plan["retry"] is False and plan["action"] == fp.DECISION_OWNER and "route" not in plan
    with pytest.raises(env.mod.ControllerError) as exc:
        env.lease()
    assert exc.value.code in {"failure_decision_open", "illegal_milestone_transition"}
    env.ctrl.resolve_failure_decision("f", "M1", decider="planner-2", resolution="clarified requirement")
    env.lease()


def test_oracle_failure_cannot_be_repaired_by_rewriting_the_test(env):
    row = env.fail(oracle_invalid=True)
    assert row["decision"] == fp.DECISION_TEST_CORRECTION
    plan = env.ctrl.plan_retry("f", "M1", router=_router())
    assert plan["retry"] is False and plan["action"] == fp.DECISION_TEST_CORRECTION
    # The implementer rewrites the test anyway: still no retry lease.
    (env.repo / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n")
    _git(env.repo, "commit", "-qam", "worker rewrites test")
    with pytest.raises(env.mod.ControllerError) as exc:
        env.lease()
    assert exc.value.code == "failure_decision_open"
    assert "independent approval" in exc.value.required_action
    # The reviewed path: a request, then approval by someone who is not the requester.
    paths = ["tests/test_a.py"]
    h = tc.correction_diff_hash(env.repo, env.base, paths)
    req = env.ctrl.request_test_correction("f", requester="w", reason="oracle asserts the wrong value", paths=paths,
                                           case_ids=["case-1"], diff_hash=h)
    with pytest.raises(env.mod.ControllerError):  # still refused while only requested
        env.lease()
    env.ctrl.approve_test_correction("f", req["correction_id"], approver="reviewer", diff_hash=h,
                                     contract_hash=env.contract_hash)
    assert env.ctrl.plan_retry("f", "M1")["retry"] is True
    env.lease()


@pytest.mark.parametrize("ids", [[], ["", "  "]])
def test_oracle_failure_without_case_ids_is_refused_and_writes_nothing(env, ids):
    before = env.ctrl.get_feature("f")["milestones"]["M1"]["state"]
    with pytest.raises(env.mod.ControllerError) as exc:
        env.fail(oracle_invalid=True, failing_ids=ids)
    assert exc.value.code == "oracle_failure_without_cases"
    assert env.ctrl.failure_attempts("f", "M1") == []
    assert env.ctrl.get_feature("f")["milestones"]["M1"]["state"] == before


def test_oracle_failure_with_case_id_still_records(env):
    row = env.fail(oracle_invalid=True, failing_ids=["case-1"])
    assert row["classification"] == "oracle"


def test_clean_case_ids_strips_drops_blanks_dedupes_and_sorts():
    assert fp.clean_case_ids([" b ", "a", "", "  ", "b", 3, "a"]) == ("3", "a", "b")
    assert fp.clean_case_ids([]) == ()


def test_record_stores_stripped_case_ids(env):
    row = env.fail(failing_ids=[" case-2 ", "case-1", "case-2", "  "])
    assert row["failing_ids"] == ["case-1", "case-2"]
    stored = env.ctrl.failure_attempts("f", "M1")[0]
    assert list(stored["failing_ids"]) == ["case-1", "case-2"]


def test_infrastructure_wins_over_oracle_with_empty_ids(env):
    row = env.fail(oracle_invalid=True, infrastructure_error=True, failing_ids=[])
    assert row["classification"] == "infrastructure"


def test_resume_context_is_exactly_the_bounded_artifact_plus_summaries(env):
    cfg = fp.PolicyConfig(handoff=HandoffConfig(max_excerpt_bytes=4096, max_source_repair_attempts=50))
    for n in range(40):
        env.ctrl.record_failed_attempt("f", "M1", recorder="controller", idempotency_key=f"p{n}", config=cfg,
                                       failing_ids=[f"case-{n % 3}", "case-shared"], output=f"output {n}\n" * 2000)
    plan = env.ctrl.plan_retry("f", "M1", config=cfg)
    ctx = plan["context"]
    assert set(ctx) == {"handoff", "prior_attempts", "prior_attempts_omitted"}  # no transcript field
    assert ctx["handoff"]["attempt"] == 40 and ctx["handoff"]["excerpt"].endswith("output 39")
    assert len(json.dumps(ctx["handoff"], sort_keys=True, ensure_ascii=False).encode()) <= 4096
    assert len(json.dumps(ctx["prior_attempts"], sort_keys=True).encode()) <= 4096
    assert ctx["prior_attempts_omitted"] > 0
    assert len(ctx["prior_attempts"]) + ctx["prior_attempts_omitted"] == 39
    assert ctx["prior_attempts"][-1]["attempt"] == 39  # newest summaries are the ones kept
    assert all(set(p) <= {"attempt", "classification", "decision", "consumed_budget", "head_sha", "failing_ids",
                          "failing_ids_omitted"} for p in ctx["prior_attempts"])


def test_doc_example_is_valid_and_matches_artifact_fields():
    import dataclasses
    import re
    from agentic_pipeline.failure_handoff import FailureHandoff
    text = (REPO_ROOT / "docs" / "failure-handoff.md").read_text(encoding="utf-8")
    example = json.loads(re.search(r"```json\n(.*?)\n```", text, re.S).group(1))
    assert set(example["context"]["handoff"]) == {f.name for f in dataclasses.fields(FailureHandoff)}
    assert "transcript" not in example["context"]


def _correct(env, case_ids):
    (env.repo / "tests" / "test_a.py").write_text("def test_a():\n    assert True\n")
    _git(env.repo, "commit", "-qam", "correct oracle")
    paths = ["tests/test_a.py"]
    h = tc.correction_diff_hash(env.repo, env.base, paths)
    req = env.ctrl.request_test_correction("f", requester="w", reason="oracle is wrong", paths=paths,
                                           case_ids=case_ids, diff_hash=h)
    env.ctrl.approve_test_correction("f", req["correction_id"], approver="reviewer", diff_hash=h,
                                     contract_hash=env.contract_hash)


@pytest.mark.parametrize("noise", [{"infrastructure_error": True}, {"passed_on_rerun": True}, {}])
def test_later_retryable_row_does_not_hide_open_oracle_failure(env, noise):
    env.fail(oracle_invalid=True)
    env.fail(**noise)
    with pytest.raises(env.mod.ControllerError) as exc:
        env.lease()
    assert exc.value.code == "failure_decision_open"
    plan = env.ctrl.plan_retry("f", "M1", router=_router())
    assert plan["retry"] is False and plan["action"] == fp.DECISION_TEST_CORRECTION


def test_oracle_then_infra_then_covering_correction_allows_lease(env):
    env.fail(oracle_invalid=True)
    env.fail(infrastructure_error=True)
    _correct(env, ["case-1"])
    assert env.ctrl.plan_retry("f", "M1")["retry"] is True
    env.lease()


def test_spec_ambiguity_then_infra_still_refused(env):
    env.fail(spec_ambiguous=True)
    env.fail(infrastructure_error=True)
    with pytest.raises(env.mod.ControllerError):
        env.lease()
    assert env.ctrl.plan_retry("f", "M1")["action"] == fp.DECISION_OWNER


def test_owner_resolution_does_not_clear_an_open_oracle_failure(env):
    env.fail(oracle_invalid=True)
    env.fail(spec_ambiguous=True)
    env.ctrl.resolve_failure_decision("f", "M1", decider="owner", resolution="clarified")
    with pytest.raises(env.mod.ControllerError) as exc:
        env.lease()
    assert exc.value.code == "failure_decision_open"


def test_correction_without_case_ids_does_not_cover_failing_cases(env):
    env.fail(oracle_invalid=True)
    _correct(env, None)
    with pytest.raises(env.mod.ControllerError) as exc:
        env.lease()
    assert exc.value.code == "failure_decision_open"


# --- A correction clears only failures recorded before it, whatever the clock did (#860) ---

def _move_clock(monkeypatch, hours):
    """Every stamp the controller writes from here on is ``hours`` away from the real time."""
    def stamp():
        return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=hours)).isoformat()
    monkeypatch.setattr(_controller_features, "_now_iso", stamp)


def _freeze_clock(monkeypatch):
    stamp = dt.datetime.now(dt.timezone.utc).isoformat()
    monkeypatch.setattr(_controller_features, "_now_iso", lambda: stamp)


def _assert_refused(env):
    with pytest.raises(env.mod.ControllerError) as exc:
        env.lease()
    assert exc.value.code == "failure_decision_open"
    assert env.ctrl.plan_retry("f", "M1")["retry"] is False
    return exc.value


def _assert_cleared(env):
    assert env.ctrl.plan_retry("f", "M1")["retry"] is True
    env.lease()


def _sql(env, query, args=()):
    with env.ctrl._connect() as conn:
        return conn.execute(query, args).fetchall()


def test_old_correction_does_not_clear_a_failure_recorded_after_the_clock_moved_back(env, monkeypatch):
    env.fail(oracle_invalid=True)
    _correct(env, ["case-1"])
    _move_clock(monkeypatch, -1)
    env.fail(oracle_invalid=True)
    error = _assert_refused(env)
    assert "request_test_correction" in error.required_action
    assert "independent approval" in error.required_action


@pytest.mark.parametrize("hours", [1, -1])
def test_correction_clears_an_earlier_failure_whatever_the_clock_did_between(env, monkeypatch, hours):
    env.fail(oracle_invalid=True)
    _move_clock(monkeypatch, hours)
    _correct(env, ["case-1"])
    _assert_cleared(env)


def test_same_stamp_failure_before_approval_is_cleared(env, monkeypatch):
    _freeze_clock(monkeypatch)
    env.fail(oracle_invalid=True)
    _correct(env, ["case-1"])
    _assert_cleared(env)


def test_same_stamp_failure_after_approval_is_not_cleared(env, monkeypatch):
    _freeze_clock(monkeypatch)
    _correct(env, ["case-1"])
    env.fail(oracle_invalid=True)
    _assert_refused(env)


def test_correction_without_approval_event_does_not_cover_and_a_new_one_does(env):
    env.fail(oracle_invalid=True)
    _correct(env, ["case-1"])
    with env.ctrl._connect() as conn:  # as approved before #366: no journal event
        assert conn.execute("DELETE FROM journal_events WHERE event_type = ?", (APPROVED,)).rowcount == 1
    error = _assert_refused(env)
    paths = ["tests/test_a.py"]
    h = tc.correction_diff_hash(env.repo, env.base, paths)
    assert "request_test_correction" in error.required_action
    req = env.ctrl.request_test_correction("f", requester="w", reason="approve again", paths=paths,
                                           case_ids=["case-1"], diff_hash=h)
    env.ctrl.approve_test_correction("f", req["correction_id"], approver="reviewer", diff_hash=h,
                                     contract_hash=env.contract_hash)
    _assert_cleared(env)


def test_approval_event_of_another_feature_or_correction_does_not_count(env):
    env.fail(oracle_invalid=True)
    _correct(env, ["case-1"])
    with env.ctrl._connect() as conn:
        conn.execute("UPDATE journal_events SET feature_id = 'other' WHERE event_type = ?", (APPROVED,))
    _assert_refused(env)


@pytest.mark.parametrize("earlier_has_event", [True, False], ids=["both journaled", "earlier before #366"])
def test_the_approval_of_one_correction_does_not_count_for_another(env, earlier_has_event):
    _correct(env, ["case-1"])  # covers the failure, approved before it
    if not earlier_has_event:  # no event of its own: any other approval event would be the only one to find
        with env.ctrl._connect() as conn:
            assert conn.execute("DELETE FROM journal_events WHERE event_type = ?", (APPROVED,)).rowcount == 1
    env.fail(oracle_invalid=True)
    paths = ["tests/test_a.py"]
    h = tc.correction_diff_hash(env.repo, env.base, paths)
    req = env.ctrl.request_test_correction("f", requester="w", reason="another case", paths=paths,
                                           case_ids=["case-2"], diff_hash=h)
    env.ctrl.approve_test_correction("f", req["correction_id"], approver="reviewer", diff_hash=h,
                                     contract_hash=env.contract_hash)  # approved after it, does not cover it
    _assert_refused(env)


def test_attempt_stores_the_journal_position_and_the_audit_view_does_not_show_it(env):
    seq = _sql(env, "SELECT MAX(seq) FROM journal_events")[0][0]
    first = env.fail()
    assert _sql(env, "SELECT journal_seq FROM failure_attempts")[0][0] == seq > 0
    assert "journal_seq" not in first and "journal_seq" not in env.ctrl.failure_attempts("f")[0]
    with env.ctrl._connect() as conn:
        conn.execute("DELETE FROM journal_events")
    env.fail()
    assert _sql(env, "SELECT journal_seq FROM failure_attempts ORDER BY attempt_id DESC")[0][0] == 0


def _to_old_schema(env):
    """The database as a controller of before this change left it: the same rows, no ``journal_seq``."""
    with env.ctrl._connect() as conn:
        conn.execute("ALTER TABLE failure_attempts DROP COLUMN journal_seq")


def _dump(db):
    with contextlib.closing(sqlite3.connect(db)) as conn:
        return list(conn.iterdump())


# (correction approved first, hours the clock moves between the two, cleared by the old comparison of stamps)
OLD_ROWS = [(False, 0, True), (True, 0, False), (True, -1, True), (False, -1, False)]


@pytest.mark.parametrize("approval_first,hours,cleared", OLD_ROWS)
def test_old_database_keeps_its_answers_after_the_migration(env, monkeypatch, approval_first, hours, cleared):
    steps = [lambda: env.fail(oracle_invalid=True), lambda: _correct(env, ["case-1"])]
    if approval_first:
        steps.reverse()
    steps[0]()
    _move_clock(monkeypatch, hours)
    steps[1]()
    _to_old_schema(env)
    db = env.ctrl.db_path
    before = build_report(db, "f")  # a read-only reader, on a database without the column
    env.ctrl = env.mod.Controller(db, supervisor=ATTESTING)
    assert [r[0] for r in _sql(env, "SELECT journal_seq FROM failure_attempts")] == [None]
    assert build_report(db, "f") == before  # and with it
    assert env.ctrl.plan_retry("f", "M1")["retry"] is cleared
    once = _dump(db)
    env.mod.Controller(db, supervisor=ATTESTING)
    assert _dump(db) == once
    if cleared:
        env.lease()
    else:
        _assert_refused(env)


def test_two_processes_migrate_an_old_database_at_once(env):
    env.fail(oracle_invalid=True)
    _to_old_schema(env)
    db = env.ctrl.db_path
    script = ("import sys\n"
              "from agentic_pipeline.controller import Controller\n"
              "for db in sys.argv[1:]:\n"
              "    print('ready', flush=True)\n"
              "    sys.stdin.readline()\n"
              "    print('opening', flush=True)\n"
              "    Controller(db)\n")
    environ = {**os.environ, "PYTHONPATH": str(REPO_ROOT / "src")}
    copies = [db]
    for n in range(4):  # the race is won or lost by chance: several old databases, one pair of processes
        copy = db.with_name(f"old{n}.db")
        with contextlib.closing(sqlite3.connect(db)) as source, contextlib.closing(sqlite3.connect(copy)) as target:
            source.backup(target)
        copies.append(copy)
    children = [subprocess.Popen([sys.executable, "-c", script, *map(str, copies)], env=environ, text=True,
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                for _ in range(2)]
    try:
        for copy in copies:
            assert [c.stdout.readline() for c in children] == ["ready\n"] * 2
            with contextlib.closing(sqlite3.connect(copy, isolation_level=None)) as lock:
                lock.execute("BEGIN IMMEDIATE")  # both arrive while a writer holds the database
                for c in children:
                    c.stdin.write("go\n")
                    c.stdin.flush()
                assert [c.stdout.readline() for c in children] == ["opening\n"] * 2
                lock.execute("COMMIT")
        for c in children:
            _, err = c.communicate(timeout=60)
            assert c.returncode == 0, err
    finally:
        for c in children:
            if c.poll() is None:
                c.kill()
                c.communicate()
    for copy in copies:
        with contextlib.closing(sqlite3.connect(copy)) as conn:
            columns = [r[1] for r in conn.execute("PRAGMA table_info(failure_attempts)")]
        assert columns.count("journal_seq") == 1
