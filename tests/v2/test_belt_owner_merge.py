"""#855: a merge the owner makes by hand is recorded, by ``apipe run`` and by ``verify-landing``.

The same real Belt, Controller and fake GitHub as ``test_belt_auto_merge.py``. No real ``gh`` command runs.
"""
from __future__ import annotations

import json
import sqlite3
import subprocess

import pytest

from agentic_pipeline import belt, cli, mergeauth
from agentic_pipeline._controller_release import _release_lock
from agentic_pipeline.analytics import readers
import test_belt_auto_merge as auto
from test_belt_auto_merge import FID, LANDED, OFF, ON, OTHER
from test_controller import TEST_REPO

pytestmark = pytest.mark.real_spec_verification
approved_run, station = auto.approved_run, auto.station  # its fixtures


def _owner_merges(s, by: str | None = "janne022") -> None:
    """On GitHub, or with ``merge-exec``: the controller hears nothing of it."""
    s.github.merged, s.github.merged_by = True, by


def _landing_event(s) -> dict:
    found = [e for e in s.ctrl.list_events(FID) if e["event_type"] == "LANDING_VERIFIED"]
    assert len(found) == 1, s.events()
    return found[0]["details"]


def _not_recorded(s) -> None:
    feature = s.ctrl.get_feature(FID)
    assert feature["feature_state"] == "QA_APPROVED" and not feature["landing_verified"]
    assert "LANDING_VERIFIED" not in s.events() and s.github.merges == []


def _verify(s, key: str = "by-hand", **kw):
    return s.ctrl.verify_landing(FID, landing_sha=LANDED, idempotency_key=key, **kw)


def _sql(s, statement: str, *args) -> None:
    conn = sqlite3.connect(s.tmp / "c.db")
    with conn:
        conn.execute(statement, args)
    conn.close()


# -- apipe run -------------------------------------------------------------------

@pytest.mark.parametrize("release, extra", [(ON, ()), (OFF, ()), (ON, ("--no-merge",)), ("", ())],
                         ids=["auto-merge", "setting-off", "no-merge", "release-off"])
def test_a_run_records_the_owners_merge(station, release, extra):
    s = station(release)
    _owner_merges(s)
    code, out, _ = s.run(*extra)
    assert code == 0 and out["outcome"] == "merged", out
    assert out["landing"] == {"pr": s.ctrl.get_feature(FID)["pr_number"], "head_sha": s.head, "landing_sha": LANDED}
    assert "the owner merged" in out["notes"][-1] and "janne022" in out["notes"][-1], out["notes"]
    assert s.state == "LANDED_VERIFIED" and s.github.merges == []
    assert "RELEASE_MERGE_REQUESTED" not in s.events()
    details = _landing_event(s)
    assert details["submitted_by_controller"] is False and details["merged_by"] == "janne022"
    assert "mergeable" not in json.dumps(details) and "merge_verdict" not in details

    code, out, _ = s.run(*extra)  # again: done, nothing is written twice
    assert code == 0 and out["outcome"] == "merged" and out["landing"]["landing_sha"] == LANDED
    assert s.events().count("LANDING_VERIFIED") == 1


def test_who_merged_may_be_unknown(station):
    s = station()
    _owner_merges(s, by=None)
    code, out, _ = s.run()
    assert out["outcome"] == "merged" and _landing_event(s)["merged_by"] is None, out


def test_a_merge_after_the_controller_refused_is_recorded(station):
    s = station()
    s.github.files = [{"filename": "CLAUDE.md", "status": "modified"}]
    code, out, _ = s.run()
    assert code == 1 and "apipe run" in out["decision"]["needed"] and "the owner checks" in out["decision"]["needed"]
    _owner_merges(s)
    code, out, _ = s.run()
    assert code == 0 and out["outcome"] == "merged", out
    assert s.github.merges == [] and _landing_event(s)["submitted_by_controller"] is False


def test_the_controllers_own_merge_says_that_it_submitted_it(station):
    s = station()
    code, out, _ = s.run()
    assert out["outcome"] == "merged" and len(s.github.merges) == 1
    details = _landing_event(s)
    assert details["submitted_by_controller"] is True and "merged_by" not in details


def test_a_merge_with_commits_added_after_the_approval_records_nothing(station):
    s = station()
    s.github.head = OTHER
    _owner_merges(s)
    for _ in range(2):
        code, out, _ = s.run()
        assert code == 1 and out["decision"]["reason"] == "owner_decision", out
        summary = out["decision"]["evidence"]["summary"]
        assert OTHER in summary and s.head in summary, summary
        assert out["decision"]["needed"]
        _not_recorded(s)


def test_a_pull_request_closed_without_a_merge_stops(station):
    s = station()
    s.github.pr_state = "CLOSED"
    code, out, _ = s.run()
    assert code == 1 and out["decision"]["reason"] == "owner_decision", out
    assert "closed without a merge" in out["decision"]["evidence"]["summary"]
    _not_recorded(s)


@pytest.mark.parametrize("answer", [(1, "", "HTTP 500"), (0, "not json", ""), (0, "{}", ""), (0, "[]", "")],
                         ids=["http-error", "not-json", "empty", "a-list"])
def test_an_unreadable_pull_request_goes_on_as_before_and_records_nothing(station, answer):
    s = station(OFF)
    _owner_merges(s)
    real = s.github.answer

    def fake(argv):
        if argv[1:3] == ["pr", "view"] and "state,mergedAt,mergeCommit,headRefOid" in argv:
            return subprocess.CompletedProcess(argv, *answer)
        return real(argv)

    s.github.answer = fake
    code, out, _ = s.run()
    assert code == 0 and out["outcome"] == "merge_decision", out
    _not_recorded(s)


def test_a_merged_pull_request_without_its_commit_stops(station):
    s = station()
    real = s.github.answer

    def fake(argv):
        if argv[1:3] == ["pr", "view"] and "state,mergedAt,mergeCommit,headRefOid" in argv:
            return subprocess.CompletedProcess(argv, 0, json.dumps(
                {"state": "MERGED", "mergedAt": "t", "mergeCommit": None, "headRefOid": s.head}), "")
        return real(argv)

    s.github.answer = fake
    code, out, _ = s.run()
    assert code == 1 and "merge commit" in out["decision"]["evidence"]["summary"], out
    _not_recorded(s)


def test_an_open_pull_request_is_decided_as_before_without_polling(station, monkeypatch):
    s = station(OFF)

    def never(*a, **k):
        raise AssertionError("polled for a merge commit")

    monkeypatch.setattr(mergeauth, "merge_sha_after_rebase", never)
    code, out, _ = s.run()
    assert code == 0 and out["outcome"] == "merge_decision" and not out["notes"], out
    _not_recorded(s)


def _content_differs(s) -> list[bool]:
    """Another pull request of the same batch changed the same file."""
    real, broken = s.github.answer, [True]

    def fake(argv):
        if broken and f"/git/trees/{LANDED}" in " ".join(argv):
            tree = [{"path": "test_pages.py", "mode": "100644", "type": "blob", "sha": "f" * 40}]
            return subprocess.CompletedProcess(argv, 0, json.dumps({"truncated": False, "tree": tree}), "")
        return real(argv)

    s.github.answer = fake
    return broken


def test_a_landing_that_cannot_be_verified_stops_and_stays_approved(station):
    s = station()
    _owner_merges(s)
    broken = _content_differs(s)
    for _ in range(2):
        code, out, _ = s.run()
        assert code == 1 and out["decision"]["reason"] == "owner_decision", out
        summary, needed = out["decision"]["evidence"]["summary"], out["decision"]["needed"]
        assert "differs at the landing commit" in summary and "not recorded" in summary, summary
        assert "verify-landing" in needed and LANDED in needed and s.head in needed, needed
        _not_recorded(s)
    broken.clear()
    code, out, _ = s.run()
    assert code == 0 and out["outcome"] == "merged", out


def test_a_merge_into_another_branch_than_the_default_is_not_recorded(station):
    s = station(OFF)
    s.github.base = "release-1"
    _owner_merges(s)
    code, out, _ = s.run()
    assert code == 1 and "not recorded" in out["decision"]["evidence"]["summary"], out
    _not_recorded(s)


def test_a_run_waits_for_a_running_release_operation(station):
    s = station()
    _owner_merges(s)
    with _release_lock(s.ctrl.db_path, FID):
        code, out, _ = s.run()
        assert code == 3 and out["outcome"] == "waiting", out
    _not_recorded(s)


# -- the controller and its command ----------------------------------------------

def test_the_command_records_the_owners_merge_once(station, capsys):
    s = station()
    _owner_merges(s)
    capsys.readouterr()
    argv = ["controller", "--db", str(s.tmp / "c.db"), "verify-landing", "--feature", FID, "--landing-sha", LANDED,
            "--idempotency-key", "cli"]
    assert cli.main(argv) == 0
    first = capsys.readouterr().out
    assert s.state == "LANDED_VERIFIED" and _landing_event(s)["submitted_by_controller"] is False
    assert cli.main(argv) == 0 and capsys.readouterr().out == first
    assert s.events().count("LANDING_VERIFIED") == 1
    assert s.ctrl.verify_journal_replay(FID)


def test_the_command_help_names_both_states(capsys):
    with pytest.raises(SystemExit):
        cli.main(["controller", "--help"])
    text = " ".join(capsys.readouterr().out.split())
    assert "merged by hand" in text and "QA_APPROVED" in text


def test_a_record_of_an_earlier_version_still_replays(station):
    s = station()
    _owner_merges(s)
    _verify(s)
    conn = sqlite3.connect(s.tmp / "c.db")
    old = json.loads(conn.execute("SELECT result_snapshot_json FROM journal_events WHERE idempotency_key = 'by-hand'"
                                  ).fetchone()[0])
    conn.close()
    del old["submitted_by_controller"], old["merged_by"]
    _sql(s, "UPDATE journal_events SET result_snapshot_json = ?, details_json = ? WHERE idempotency_key = 'by-hand'",
         json.dumps(old), json.dumps(old))
    assert _verify(s) == old


@pytest.mark.parametrize("state", ["INTEGRATION_READY", "CI_WAIT", "QA_READY", "QA_DEFECTS", "MERGE_READY",
                                   "MERGE_RETRY", "PAUSED", "BLOCKED_EXTERNAL", "ACTIVE", "CANCELLED"])
def test_a_merge_of_a_feature_that_is_not_approved_is_refused(station, state):
    s = station()
    _owner_merges(s)
    _sql(s, "UPDATE features SET feature_state = ? WHERE feature_id = ?", state, FID)
    with pytest.raises(belt.ControllerError) as refused:
        _verify(s)
    assert refused.value.code == "landing_not_submitted" and "QA_APPROVED" in str(refused.value)
    assert s.state == state and "LANDING_VERIFIED" not in s.events()


def _head_moved(s) -> None:
    s.github.head = OTHER
    _sql(s, "UPDATE features SET head_sha = ? WHERE feature_id = ?", OTHER, FID)


STALE_APPROVAL = {
    "head-moved-since": _head_moved,
    "contract-changed": lambda s: _sql(s, "UPDATE features SET contract_sha256 = ? WHERE feature_id = ?",
                                       "0" * 64, FID),
    "no-review-record": lambda s: _sql(s, "DELETE FROM journal_events WHERE event_type = 'REVIEW_APPROVED'"),
    "qa-not-approved": lambda s: _sql(s, "UPDATE features SET qa_state = 'INCONCLUSIVE' WHERE feature_id = ?", FID),
    "ci-not-green": lambda s: _sql(s, "UPDATE features SET ci_state = 'FAILED' WHERE feature_id = ?", FID),
    "evidence-invalid": lambda s: _sql(s, "UPDATE evidence_records SET valid = 0 WHERE feature_id = ?", FID),
}


@pytest.mark.parametrize("case", STALE_APPROVAL)
def test_an_approval_that_is_not_of_the_current_head_and_contract_is_refused(station, case):
    s = station()
    _owner_merges(s)
    STALE_APPROVAL[case](s)
    with pytest.raises(belt.ControllerError) as refused:
        _verify(s)
    assert refused.value.code == "landing_approval_not_current"
    _not_recorded(s)


def test_a_run_says_that_the_approval_is_not_current(station):
    s = station()
    _owner_merges(s)
    STALE_APPROVAL["no-review-record"](s)
    code, out, _ = s.run()
    assert code == 1 and "landing_approval_not_current" in out["decision"]["evidence"]["summary"], out
    _not_recorded(s)


def test_a_pull_request_that_is_not_merged_is_refused(station):
    s = station()
    with pytest.raises(belt.ControllerError) as refused:
        _verify(s)
    assert refused.value.code == "landing_readback_unverified"
    _not_recorded(s)


def test_a_merged_head_that_is_not_the_recorded_one_is_refused(station):
    s = station()
    s.github.head = OTHER
    _owner_merges(s)
    with pytest.raises(belt.ControllerError) as refused:
        _verify(s)
    assert refused.value.code == "landing_readback_unverified"
    _not_recorded(s)


@pytest.mark.parametrize("change, code", [
    ("revision = revision + 1", "stale_revision"),
    ("feature_state = 'ACTIVE'", "stale_landing_evidence"),
    (f"head_sha = '{OTHER}'", "stale_landing_evidence"),
    ("pr_number = pr_number + 1", "stale_landing_evidence"),
    ("repository = 'someone/else'", "stale_landing_evidence"),
], ids=["revision", "state", "head", "pr", "repository"])
def test_a_change_between_reading_and_writing_records_nothing(station, change, code):
    s = station()
    _owner_merges(s)
    real = s.github.answer

    def change_meanwhile(argv):
        if "/git/trees/" in " ".join(argv):
            _sql(s, f"UPDATE features SET {change} WHERE feature_id = '{FID}'")
        return real(argv)

    s.github.answer = change_meanwhile
    with pytest.raises(belt.ControllerError) as refused:
        _verify(s)
    assert refused.value.code == code
    assert "LANDING_VERIFIED" not in s.events()


def test_it_does_not_run_beside_a_release_operation_and_holds_its_lock(station):
    s = station()
    _owner_merges(s)
    with _release_lock(s.ctrl.db_path, FID), pytest.raises(belt.ControllerError) as refused:
        _verify(s)
    assert refused.value.code == "release_in_progress"
    _not_recorded(s)

    real, seen = s.github.answer, []

    def submit_meanwhile(argv):
        if "/git/trees/" in " ".join(argv) and not seen:
            with pytest.raises(belt.ControllerError) as busy:
                s.ctrl.submit_release(FID, expected_head_sha=s.head, idempotency_key="meanwhile")
            seen.append(busy.value.code)
        return real(argv)

    s.github.answer = submit_meanwhile
    _verify(s)
    assert seen == ["release_in_progress"] and s.github.merges == [] and s.state == "LANDED_VERIFIED"


def test_a_dependency_on_the_feature_is_held_as_after_the_controllers_own_merge(station):
    """The controller has no trusted completion of a predecessor: recording the landing does not release it."""
    s = station()
    other = s.ctrl.create_feature("dependent", repository=TEST_REPO, worktree_path=str(s.tmp), branch="next",
                                  base_sha="a" * 40, idempotency_key="create-dependent")
    s.ctrl.set_feature_dependencies("dependent", dependencies=[FID], expected_revision=other["revision"],
                                    idempotency_key="depend")
    _owner_merges(s)
    _verify(s)
    held = s.ctrl.get_feature("dependent")
    assert held["next_safe_action"] == "WAIT_FOR_DEPENDENCIES"  # g0:allow:secrets public state label
    with pytest.raises(belt.ControllerError) as refused:
        s.ctrl.schedule_next_milestone("dependent", expected_revision=held["revision"], idempotency_key="start")
    assert refused.value.code == "feature_dependencies_unverified"


def test_analytics_does_not_time_the_owners_landing_from_a_refused_request(station, tmp_path):
    s = station()
    s.github.files = [{"filename": "CLAUDE.md", "status": "modified"}]
    s.run()  # a request that was refused
    _owner_merges(s)
    s.run()
    assert s.state == "LANDED_VERIFIED"
    result = readers.ControllerReader(s.tmp / "c.db").read()
    assert not [e for e in result.events if e.timed == "release"]
