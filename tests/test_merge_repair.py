"""Bounded regressions for the five round-one merge evidence defects."""
import json
import subprocess
from types import SimpleNamespace

import pytest

from agentic_pipeline import mergeauth, mergedecide, mergereview

HEAD = "a" * 40


def response(payload):
    return SimpleNamespace(returncode=0, stdout=json.dumps(payload), stderr="")


@pytest.mark.parametrize("key", ["workflow_runs", "jobs", "check_runs"])
@pytest.mark.parametrize("bad", [None, {}, {"id": None}, {"id": True}, {"id": "1"}])
def test_counted_pages_require_valid_ids_and_totals(key, bad):
    page = {"total_count": 1, key: [bad]}
    with pytest.raises(mergeauth.SourceError):
        mergeauth._rows_from_pages([page], key, "fixture")
    with pytest.raises(mergeauth.SourceError):
        mergeauth._rows_from_pages([{key: [{"id": 1}]}], key, "fixture")


@pytest.mark.parametrize("key", ["workflow_runs", "jobs", "check_runs"])
def test_later_counted_page_cannot_be_truncated(key):
    rows = [{"id": i + 1} for i in range(101)]
    assert mergeauth._rows_from_pages([
        {"total_count": 101, key: rows[:100]},
        {"total_count": 101, key: rows[100:]},
    ], key, "fixture") == rows
    with pytest.raises(mergeauth.SourceError):
        mergeauth._rows_from_pages([
            {"total_count": 101, key: rows[:100]}, {key: rows[100:]},
        ], key, "fixture")


@pytest.mark.parametrize("required", [[], [("build / check", None)]])
@pytest.mark.parametrize("bad_run", [{"head_sha": HEAD}, {"id": 1, "head_sha": "b" * 40}])
def test_green_wrong_head_or_missing_run_id_refuses(monkeypatch, required, bad_run):
    monkeypatch.setattr(mergeauth, "required_checks_for_branch", lambda *a: required)
    monkeypatch.setattr(mergeauth, "actions_runs_for_sha", lambda *a: [
        {**bad_run, "status": "completed", "conclusion": "success"}])
    monkeypatch.setattr(mergeauth, "run_job_outcomes", lambda *a: [
        {"id": 1, "run_id": 1, "head_sha": HEAD, "name": "build / check",
         "status": "completed", "conclusion": "success"}])
    assert not mergedecide._check_contexts("o/r", HEAD, sleep=lambda _: None).met


@pytest.mark.parametrize("field,value", [("head_sha", "b" * 40), ("run_id", 2)])
def test_job_must_belong_to_verified_run_and_head(monkeypatch, field, value):
    monkeypatch.setattr(mergeauth, "required_checks_for_branch", lambda *a: [("build", None)])
    monkeypatch.setattr(mergeauth, "actions_runs_for_sha", lambda *a: [{"id": 1, "head_sha": HEAD}])
    monkeypatch.setattr(mergeauth, "commit_statuses_for_sha", lambda *a: [])
    job = {"id": 1, "run_id": 1, "head_sha": HEAD, "name": "build",
           "status": "completed", "conclusion": "success", field: value}
    monkeypatch.setattr(mergeauth, "run_job_outcomes", lambda *a: [job])
    assert not mergedecide._check_contexts("o/r", HEAD, sleep=lambda _: None).met


def test_later_comments_negative_and_missing_id(monkeypatch):
    rows = [{"id": i + 1, "user": {"login": "qa"}, "body": "notes"} for i in range(100)]
    negative = {"id": 101, "user": {"login": "qa"}, "body": f"REQUEST CHANGES {HEAD}"}
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: response([rows, [negative]]))
    assert mergereview.issue_comments("o/r", 1)[-1] == negative
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: response([[{"body": "no id"}]]))
    with pytest.raises(mergereview.ReviewGhError):
        mergereview.issue_comments("o/r", 1)


@pytest.mark.parametrize("bad", [True, False])
def test_files_count_includes_deletions_and_later_workflows(monkeypatch, bad):
    rows = [{"filename": f"src/{i}.py", "status": "modified"} for i in range(100)]
    rows += [{"filename": ".github/workflows/check.yml", "status": "removed"}]
    def run(argv, **kw):
        if "/files" in argv[2]:
            return response([rows[:100], rows[100:] if not bad else []])
        return response({"changed_files": 101})
    monkeypatch.setattr(subprocess, "run", run)
    result = mergedecide.enforcement_diff_paths("o/r", 1)
    assert result["readable"] is (not bad)
    if not bad:
        assert result["workflow_or_gates"]


def test_actual_base_policy_wrong_app_green_cannot_mask_required_app(monkeypatch):
    calls = []
    def run(argv, **kw):
        endpoint = argv[2]
        calls.append(endpoint)
        if "/rules/branches/" in endpoint:
            return response([[]])
        if "/protection/" in endpoint:
            return response([{"contexts": ["build / check"], "checks": [
                {"context": "build / check", "app_id": 42}]}])
        if "/statuses?" in endpoint:
            return response([[]])
        if "/actions/runs?" in endpoint:
            return response([{"total_count": 1, "workflow_runs": [{"id": 1, "head_sha": HEAD}]}])
        if "/jobs?" in endpoint:
            return response([{"total_count": 0, "jobs": []}])
        if "/check-runs?" in endpoint:
            return response([{"total_count": 1, "check_runs": [{"id": 1,
                "name": "build / check", "app": {"id": 99}, "head_sha": HEAD,
                "status": "completed", "conclusion": "success"}]}])
        raise AssertionError(endpoint)
    monkeypatch.setattr(subprocess, "run", run)
    result = mergedecide._check_contexts("o/r", HEAD, base="release/2", sleep=lambda _: None)
    assert not result.met
    assert "missing" in result.evidence
    assert any("branches/release%2F2/protection/" in c for c in calls)


@pytest.mark.parametrize("malformed", [False, True])
def test_later_ruleset_policy_is_seen_or_refused(monkeypatch, malformed):
    rules = [{"ruleset_id": i + 1, "type": "deletion"} for i in range(100)]
    rule = {"ruleset_id": 101, "type": "required_status_checks", "parameters": {
        "required_status_checks": [{"context": "build / check", "integration_id": 42}]}}
    def run(argv, **kw):
        if "/rules/" in argv[2]:
            return response([rules, [None if malformed else rule]])
        return response([{"contexts": [], "checks": []}])
    monkeypatch.setattr(subprocess, "run", run)
    if malformed:
        with pytest.raises(mergeauth.SourceError):
            mergeauth.required_checks_for_branch("o/r", "release/2")
    else:
        assert mergeauth.required_checks_for_branch("o/r", "release/2") == [("build / check", 42)]


def test_branch_protection_is_single_complete_object_not_first_page(monkeypatch):
    def run(argv, **kw):
        if "/rules/" in argv[2]:
            return response([[]])
        return response([{"contexts": [], "checks": []},
                         {"contexts": ["build"], "checks": [{"context": "build", "app_id": 42}]}])
    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(mergeauth.SourceError):
        mergeauth.required_checks_for_branch("o/r", "release/2")


def test_actual_base_incomplete_app_policy_cannot_degrade_to_any_app(monkeypatch):
    def run(argv, **kw):
        endpoint = argv[2]
        if "/rules/" in endpoint:
            return response([[]])
        if "/protection/" in endpoint:
            policy = {"contexts": ["build / check"]}
            return response([policy] if "--slurp" in argv else policy)
        if "/actions/runs?" in endpoint:
            return response([{"total_count": 1, "workflow_runs": [{"id": 1, "head_sha": HEAD,
                "status": "completed", "conclusion": "success"}]}])
        if "/jobs?" in endpoint:
            return response([{"total_count": 1, "jobs": [{"id": 1, "run_id": 1, "head_sha": HEAD,
                "name": "build / check", "status": "completed", "conclusion": "success"}]}])
        raise AssertionError(endpoint)
    monkeypatch.setattr(subprocess, "run", run)
    result = mergedecide._check_contexts("o/r", HEAD, base="release/2", sleep=lambda _: None)
    assert result.blocked and not result.met


@pytest.mark.parametrize("pages", [[[], [{"id": 1}]], [[{"id": 1}], None], [[{"id": 1}, {}]]])
def test_malformed_or_truncated_comment_pages_refuse(monkeypatch, pages):
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: response(pages))
    with pytest.raises(mergereview.ReviewGhError):
        mergereview.issue_comments("o/r", 1)


def test_later_negative_vetoes_same_head_trusted_positive_with_shared_login(monkeypatch):
    rows = [{"id": i + 1, "user": {"login": "owner"}, "body": f"## QA review\nAPPROVE {HEAD}"}
            for i in range(100)]
    negative = {"id": 101, "user": {"login": "owner"}, "body": f"## QA review\nREQUEST CHANGES {HEAD}"}
    monkeypatch.setattr(mergereview, "pr_author", lambda *a: "owner")
    monkeypatch.setattr(mergedecide.mergeprovenance, "trusted_review", lambda *a: True)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: response([rows, [negative]]))
    result = mergedecide._check_review("o/r", 1, HEAD, sleep=lambda _: None)
    assert not result.met and "blocking verdict" in result.evidence


def test_required_job_in_later_workflow_page_is_not_lost(monkeypatch):
    runs = [{"id": i + 1, "head_sha": HEAD} for i in range(101)]
    monkeypatch.setattr(mergeauth, "required_checks_for_branch", lambda *a: [("build / check", None)])
    def run(argv, **kw):
        if "/actions/runs?" in argv[2]:
            return response([{"total_count": 101, "workflow_runs": runs[:100]},
                             {"total_count": 101, "workflow_runs": runs[100:]}])
        if "/statuses?" in argv[2]:
            return response([[]])
        if "/check-runs?" in argv[2]:
            return response([{"total_count": 0, "check_runs": []}])
        run_id = int(argv[2].split("/runs/")[1].split("/")[0])
        jobs = [{"id": run_id, "run_id": run_id, "head_sha": HEAD,
                 "name": "build / check" if run_id == 101 else "unrelated",
                 "status": "completed", "conclusion": "success"}]
        return response([{"total_count": 1, "jobs": jobs}])
    monkeypatch.setattr(subprocess, "run", run)
    assert mergedecide._check_contexts("o/r", HEAD, sleep=lambda _: None).met
