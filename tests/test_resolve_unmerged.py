"""``resolve-unmerged`` (#789): the owner leaves ``MERGING`` only when reads prove nothing was merged.

The real Controller; ``gh`` is scripted and any call but ``gh pr view`` fails the test.
"""
from __future__ import annotations

import json
import subprocess
from datetime import datetime

import pytest

from agentic_pipeline import gh_run
from agentic_pipeline.controller import ControllerError
from test_release_boundary import (
    AUTH, CLOSED, FEATURE, LANDED, NETWORK, OPEN, TIMEOUT, FakeMerge, _done, _eligible, _events, _real_merge, _submit,
)
from wall_jump import jump_wall_clock_on_every_read

RESOLVED = "RELEASE_UNMERGED_RESOLVED"  # g0:allow:secrets #789 public event enum, not a credential


def _view(head, state="OPEN", merged_at=None, commit=None, **extra):
    body = {"state": state, "mergedAt": merged_at, "mergeCommit": commit, "headRefOid": head,
            "autoMergeRequest": None, **extra}
    return _done(stdout=json.dumps(body))


def _gh(monkeypatch, reads):
    """``reads`` answers ``gh pr view`` in order and its last entry repeats."""
    seen: list[list[str]] = []
    left = list(reads)

    def run(argv, **_kw):
        assert argv[1:3] == ["pr", "view"], f"unexpected gh call: {argv}"
        seen.append(argv)
        answer = left.pop(0) if len(left) > 1 else left[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer

    monkeypatch.setattr(gh_run, "run", run)
    return seen


def _stuck(tmp_path):
    ctrl, head = _eligible(tmp_path)
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, FakeMerge(result={"ok": False, "refused": "unknown", "result_unknown": True}))
    assert exc.value.code == "release_merge_unresolved"
    assert "resolve-unmerged" in exc.value.required_action
    return ctrl, head


def _resolve(ctrl, *, key="res-1", approver="owner", revision=None, waits=None):
    revision = ctrl.get_feature(FEATURE)["revision"] if revision is None else revision
    waits = [] if waits is None else waits
    return ctrl.resolve_unmerged(FEATURE, expected_revision=revision, approver=approver, idempotency_key=key,
                                 sleep=waits.append)


def _refused(ctrl, code, **kwargs):
    before, events = ctrl.get_feature(FEATURE), _events(ctrl)
    with pytest.raises(ControllerError) as exc:
        _resolve(ctrl, **kwargs)
    assert exc.value.code == code, exc.value
    assert ctrl.get_feature(FEATURE) == before
    assert _events(ctrl) == events
    return exc.value


@pytest.mark.parametrize("state", ["OPEN", "CLOSED"])
def test_reads_that_show_the_pr_unmerged_return_the_feature_to_qa_approved(tmp_path, monkeypatch, state):
    ctrl, head = _stuck(tmp_path)
    seen, waits = _gh(monkeypatch, [_view(head, state)]), []
    revision = ctrl.get_feature(FEATURE)["revision"]
    res = _resolve(ctrl, waits=waits)
    assert len(seen) > 1 and len(waits) >= len(seen) - 1 and all(w > 0 for w in waits)
    after = ctrl.get_feature(FEATURE)
    assert (after["feature_state"], after["revision"]) == ("QA_APPROVED", revision + 1)
    assert res["state"]["feature_state"] == "QA_APPROVED"
    event = ctrl.list_events(FEATURE)[-1]
    assert (event["event_type"], event["actor_role"], event["source_head_sha"]) == (RESOLVED, "owner", head)
    proof = event.get("details") or json.loads(event["details_json"])
    assert (proof["approver"], proof["request_key"], proof["pr_number"]) == ("owner", "rel-1", 40)
    assert len(proof["reads"]) == len(seen)
    for read in proof["reads"]:
        assert datetime.fromisoformat(read["read_at"].replace("Z", "+00:00"))
        assert (read["state"], read["mergedAt"], read["mergeCommit"], read["headRefOid"]) == (state, None, None, head)
    assert ctrl.verify_journal_replay(FEATURE) is True


MERGED_READS = {
    "merged": {"state": "MERGED", "merged_at": "t", "commit": {"oid": LANDED}},
    "merged-without-a-commit": {"state": "MERGED"},
    "merged-at-only": {"merged_at": "t"},
    "merge-commit-only": {"commit": {"oid": LANDED}},
}


@pytest.mark.parametrize("case", MERGED_READS)
def test_a_merged_pr_is_refused_and_points_to_verify_landing(tmp_path, monkeypatch, case):
    ctrl, head = _stuck(tmp_path)
    _gh(monkeypatch, [_view(head, **MERGED_READS[case])])
    error = _refused(ctrl, "release_pr_merged")
    assert "verify-landing" in error.required_action


def test_a_merge_that_shows_up_on_a_later_read_is_refused(tmp_path, monkeypatch):
    ctrl, head = _stuck(tmp_path)
    _gh(monkeypatch, [_view(head), _view(head), _view(head, "MERGED", "t", {"oid": LANDED})])
    assert LANDED in _refused(ctrl, "release_pr_merged").required_action


def _without(head, field):
    body = json.loads(_view(head).stdout)
    del body[field]
    return _done(stdout=json.dumps(body))


UNPROVEN = {
    "other-head": lambda head: [_view("d" * 40)],
    "head-moves-later": lambda head: [_view(head), _view("d" * 40)],
    "no-head": lambda head: [_without(head, "headRefOid")],
    "no-time": lambda head: [_without(head, "mergedAt")],
    "no-commit": lambda head: [_without(head, "mergeCommit")],
    "no-auto": lambda head: [_without(head, "autoMergeRequest")],
    "auto-merge-armed": lambda head: [_view(head, autoMergeRequest={"mergeMethod": "REBASE"})],
    "unknown-state": lambda head: [_view(head, "QUEUED")],
    "timeout": lambda head: [TIMEOUT],
    "later-timeout": lambda head: [_view(head), TIMEOUT],
    "network": lambda head: [NETWORK],
    "one-failed-read": lambda head: [NETWORK, _view(head)],
    "not-json": lambda head: [_done(stdout="<html>")],
    "not-an-object": lambda head: [_done(stdout="[]")],
    "empty-object": lambda head: [_done(stdout="{}")],
    "gh-cannot-start": lambda head: [OSError("no gh")],
    "undecodable": lambda head: [UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")],
}


@pytest.mark.parametrize("case", UNPROVEN)
def test_anything_but_successful_unmerged_reads_changes_nothing(tmp_path, monkeypatch, case):
    ctrl, head = _stuck(tmp_path)
    _gh(monkeypatch, UNPROVEN[case](head))
    _refused(ctrl, "release_unmerged_unproven")


def test_an_unproven_read_passes_while_the_wall_clock_jumps(tmp_path, monkeypatch):
    """#854: the CI credential of the fixture was "expired" by a wall-clock jump."""
    jump_wall_clock_on_every_read(monkeypatch, AUTH)
    test_anything_but_successful_unmerged_reads_changes_nothing(tmp_path, monkeypatch, "timeout")


def test_the_reads_go_through_the_timed_gh_path(tmp_path, monkeypatch):
    ctrl, _head = _stuck(tmp_path)
    _gh(monkeypatch, [subprocess.TimeoutExpired("gh", 60)])
    assert "gh timed out" in str(_refused(ctrl, "release_unmerged_unproven").to_dict())


def test_a_wrong_revision_is_refused_without_reading(tmp_path, monkeypatch):
    ctrl, head = _stuck(tmp_path)
    seen = _gh(monkeypatch, [_view(head)])
    _refused(ctrl, "stale_revision", revision=ctrl.get_feature(FEATURE)["revision"] - 1)
    assert seen == []


def test_a_change_during_the_reads_is_refused(tmp_path, monkeypatch):
    ctrl, head = _stuck(tmp_path)

    def run(argv, **_kw):
        with ctrl._connect() as conn:
            conn.execute("UPDATE features SET revision = revision + 1 WHERE feature_id = ?", (FEATURE,))
        return _view(head)

    revision = ctrl.get_feature(FEATURE)["revision"]
    monkeypatch.setattr(gh_run, "run", run)
    with pytest.raises(ControllerError) as exc:
        _resolve(ctrl, revision=revision)
    assert exc.value.code == "stale_revision"
    assert ctrl.get_feature(FEATURE)["feature_state"] == "MERGING"
    assert RESOLVED not in _events(ctrl)


def test_a_state_other_than_merging_is_refused(tmp_path, monkeypatch):
    ctrl, head = _eligible(tmp_path)
    seen = _gh(monkeypatch, [_view(head)])
    _refused(ctrl, "release_not_merging")
    assert seen == []


def test_merging_without_a_release_request_is_refused(tmp_path, monkeypatch):
    ctrl, head = _eligible(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET feature_state = 'MERGING' WHERE feature_id = ?", (FEATURE,))
    seen = _gh(monkeypatch, [_view(head)])
    _refused(ctrl, "release_no_unresolved_request")
    assert seen == []


def test_a_recorded_merge_is_not_unresolved(tmp_path, monkeypatch):
    ctrl, head = _eligible(tmp_path)
    _submit(ctrl, head, FakeMerge(live_head=head))
    seen = _gh(monkeypatch, [_view(head)])
    assert "verify-landing" in _refused(ctrl, "release_no_unresolved_request").required_action
    assert seen == []


@pytest.mark.parametrize("column, value", [("head_sha", "d" * 40), ("pr_number", 41), ("qa_state", "ELIGIBLE")])
def test_a_feature_that_no_longer_matches_the_request_is_refused(tmp_path, monkeypatch, column, value):
    ctrl, head = _stuck(tmp_path)
    with ctrl._connect() as conn:
        conn.execute(f"UPDATE features SET {column} = ? WHERE feature_id = ?", (value, FEATURE))
    seen = _gh(monkeypatch, [_view(head)])
    _refused(ctrl, "release_request_stale")
    assert seen == []


@pytest.mark.parametrize("approver", ["", "  ", None])
def test_a_blank_approver_is_refused(tmp_path, monkeypatch, approver):
    ctrl, head = _stuck(tmp_path)
    _gh(monkeypatch, [_view(head)])
    _refused(ctrl, "invalid_approver", approver=approver)


def test_a_worker_of_the_feature_may_not_approve(tmp_path, monkeypatch):
    ctrl, head = _stuck(tmp_path)
    with ctrl._connect() as conn:
        conn.execute("INSERT INTO leases VALUES ('l1', ?, 'M1', ?, 'Alice', 'r1', 'RELEASED', 0, 1, NULL, 1)",
                     (FEATURE, str(tmp_path / "repo")))
    _gh(monkeypatch, [_view(head)])
    _refused(ctrl, "self_approval_refused", approver="alice")


def test_a_repeated_key_returns_the_record_without_reading_again(tmp_path, monkeypatch):
    ctrl, head = _stuck(tmp_path)
    _gh(monkeypatch, [_view(head)])
    revision = ctrl.get_feature(FEATURE)["revision"]
    first = _resolve(ctrl, revision=revision)
    after, events = ctrl.get_feature(FEATURE), _events(ctrl)
    seen = _gh(monkeypatch, [TIMEOUT])
    assert _resolve(ctrl, revision=revision) == first
    assert seen == [] and ctrl.get_feature(FEATURE) == after and _events(ctrl) == events
    _refused(ctrl, "idempotency_payload_conflict", approver="someone-else")
    _refused(ctrl, "release_not_merging", key="res-2", approver="someone-else")


def test_a_refused_attempt_may_be_repeated_with_the_same_key(tmp_path, monkeypatch):
    ctrl, head = _stuck(tmp_path)
    _gh(monkeypatch, [NETWORK])
    _refused(ctrl, "release_unmerged_unproven")
    _gh(monkeypatch, [_view(head)])
    assert _resolve(ctrl)["state"]["feature_state"] == "QA_APPROVED"


def test_after_resolving_only_a_new_key_merges_and_all_checks_run_again(tmp_path, monkeypatch):
    ctrl, head = _stuck(tmp_path)
    _gh(monkeypatch, [_view(head)])
    _resolve(ctrl)
    fake = FakeMerge(live_head=head)
    with pytest.raises(ControllerError) as old:
        _submit(ctrl, head, fake)
    assert old.value.code == "release_resolved_unmerged" and fake.calls == []
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET ci_state = 'PENDING' WHERE feature_id = ?", (FEATURE,))
    with pytest.raises(ControllerError) as red:
        _submit(ctrl, head, fake, key="rel-2")
    assert red.value.code == "release_ci_not_green" and fake.calls == []
    with ctrl._connect() as conn:
        conn.execute("UPDATE features SET ci_state = 'SUCCESS' WHERE feature_id = ?", (FEATURE,))
    assert _submit(ctrl, head, fake, key="rel-2")["merged"] is True and fake.merges == 1
    assert ctrl.verify_journal_replay(FEATURE) is True


def test_a_release_that_is_still_running_cannot_be_resolved(tmp_path, monkeypatch):
    ctrl, head = _eligible(tmp_path)
    seen = _gh(monkeypatch, [_view(head)])
    inner: list[str] = []

    def merge_exec(*_a, **_k):
        with pytest.raises(ControllerError) as exc:
            _resolve(ctrl)
        inner.append(exc.value.code)
        return {"ok": False, "refused": "unknown", "result_unknown": True}

    with pytest.raises(ControllerError):
        _submit(ctrl, head, merge_exec)
    assert inner == ["release_in_progress"] and seen == []
    assert _resolve(ctrl)["state"]["feature_state"] == "QA_APPROVED"


def test_cli_resolve_unmerged(tmp_path, monkeypatch, capsys):
    from agentic_pipeline import mergeauth
    from agentic_pipeline.cli import main
    ctrl, head = _stuck(tmp_path)
    _gh(monkeypatch, [_view(head)])
    monkeypatch.setattr(mergeauth, "_sleep", lambda _: None)
    revision = str(ctrl.get_feature(FEATURE)["revision"])
    argv = ["controller", "--db", str(ctrl.db_path), "resolve-unmerged", "--feature", FEATURE,
            "--expected-revision", revision, "--approver", "owner", "--idempotency-key", "cli-res"]
    assert main(argv) == 0, capsys.readouterr().err
    assert ctrl.get_feature(FEATURE)["feature_state"] == "QA_APPROVED"
    argv[argv.index(revision)] = str(ctrl.get_feature(FEATURE)["revision"])
    assert main([*argv[:-1], "cli-res-2"]) == 1
    assert "release_not_merging" in capsys.readouterr().err


# --- what merge-exec reports (#789, requirements 4 and 5) ---------------------

def _counted(monkeypatch, head, merge, reads):
    merge_exec = _real_merge(monkeypatch, head, merge, reads)
    scripted, views = gh_run.run, []

    def run(argv, **kwargs):
        if argv[1:3] == ["pr", "view"]:
            views.append(argv)
        return scripted(argv, **kwargs)

    monkeypatch.setattr(gh_run, "run", run)
    return merge_exec, views


@pytest.mark.parametrize("signal", [-9, -15])
def test_a_merge_command_killed_by_a_signal_is_unknown(tmp_path, monkeypatch, signal):
    ctrl, head = _eligible(tmp_path)
    merge_exec = _real_merge(monkeypatch, head, _done(signal, stderr="is not mergeable"), [OPEN])
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, merge_exec)
    assert exc.value.code == "release_merge_unresolved", exc.value
    assert ctrl.get_feature(FEATURE)["feature_state"] == "MERGING"
    assert "RELEASE_MERGE_REFUSED" not in _events(ctrl)


ORDINARY = [
    "X Pull request o/r#40 is not mergeable: the base branch policy prohibits the merge.",
    "GraphQL: Head branch was modified. Review and try the merge again. (mergePullRequest)",
    "GraphQL: Base branch was modified. Review and try the merge again. (mergePullRequest)",
    "GraphQL: Repository rule violations found (mergePullRequest)",
    "GraphQL: At least 1 approving review is required by reviewers with write access. (mergePullRequest)",
]


@pytest.mark.parametrize("message", ORDINARY)
def test_an_ordinary_refusal_is_reported_after_two_unmerged_reads(tmp_path, monkeypatch, message):
    ctrl, head = _eligible(tmp_path)
    merge_exec, views = _counted(monkeypatch, head, _done(1, stderr=message), [TIMEOUT, OPEN])
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, merge_exec)
    assert exc.value.code == "release_merge_refused", exc.value
    assert len(views) == 3  # the timed-out read does not count
    assert ctrl.get_feature(FEATURE)["feature_state"] == "QA_APPROVED"


@pytest.mark.parametrize("returncode, message", [
    (0, ""), (0, "is not mergeable"), (1, "HTTP 502: Bad Gateway"), (1, "GraphQL: Merge already in progress"),
    (1, ""), (1, "error connecting to api.github.com"),
])
def test_any_other_ending_reads_all_rounds(tmp_path, monkeypatch, returncode, message):
    ctrl, head = _eligible(tmp_path)
    merge_exec, views = _counted(monkeypatch, head, _done(returncode, stderr=message), [OPEN])
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, merge_exec)
    assert exc.value.code == "release_merge_unresolved", exc.value  # #829: GitHub may still perform it
    assert len(views) == 10
    assert ctrl.get_feature(FEATURE)["feature_state"] == "MERGING"
    assert "RELEASE_MERGE_REFUSED" not in _events(ctrl)


def test_an_ordinary_refusal_still_records_a_merge_a_read_shows(tmp_path, monkeypatch):
    ctrl, head = _eligible(tmp_path)
    merged = _view(head, "MERGED", "t", {"oid": LANDED})
    merge_exec, _ = _counted(monkeypatch, head, _done(1, stderr="is not mergeable"), [OPEN, merged])
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, merge_exec)
    assert exc.value.code == "release_merge_unresolved" and LANDED in exc.value.required_action


def test_a_closed_pr_after_an_ordinary_refusal_is_refused_after_one_read(tmp_path, monkeypatch):
    ctrl, head = _eligible(tmp_path)
    merge_exec, views = _counted(monkeypatch, head, _done(1, stderr="is not mergeable"), [CLOSED])
    with pytest.raises(ControllerError) as exc:
        _submit(ctrl, head, merge_exec)
    assert exc.value.code == "release_merge_refused" and len(views) == 1
