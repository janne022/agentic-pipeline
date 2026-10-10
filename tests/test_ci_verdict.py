import subprocess

import pytest

from hermes_pipeline import ci_verdict, mergeauth
from hermes_pipeline.mergeauth import SourceError


class Result:
    returncode = 1
    stdout = ""
    stderr = "gh: HTTP 403 Resource not accessible by personal access token"


def test_permission_403_is_not_retried_as_rate_limit(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: (calls.append(a) or Result()))
    sleeps = []
    with pytest.raises(SourceError, match="403"):
        # g0:allow:secrets t_3b550e05 synthetic endpoint string; no credential
        mergeauth.gh_api("repos/acme/project/actions/runs", sleep=sleeps.append)
    assert len(calls) == 1
    assert sleeps == []


def test_verdict_captures_head_base_and_never_returns_pass_for_unknown_ci(monkeypatch):
    heads = iter(["a" * 40, "a" * 40])
    bases = iter(["release/2", "release/2"])
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: next(heads))
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: next(bases))
    monkeypatch.setattr(ci_verdict.mergedecide, "_check_contexts", lambda *a, **k:
                        type("C", (), {"blocked": False, "met": False, "evidence": "required context missing"})())
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [])
    monkeypatch.setattr(ci_verdict.mergeauth, "check_runs_for_sha", lambda *a: [])
    result = ci_verdict.verdict("acme/project", 7)
    assert result["state"] == "pending"
    assert result["head"] == "a" * 40
    assert result["base"] == "release/2"


def test_unreadable_permission_is_auth_error(monkeypatch):
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: (_ for _ in ()).throw(SourceError("HTTP 403 permission denied")))
    result = ci_verdict.verdict("acme/project", 9)
    assert result["state"] == "auth_error"
    assert "permission denied" in result["diagnostic"]


def test_ci_error_classes_distinguish_rate_limit_and_permission():
    assert ci_verdict._classify("HTTP 403 permission denied") == "auth_error"
    assert ci_verdict._classify("API rate limit exceeded (HTTP 403)") == "transient_error"
    assert ci_verdict._classify("HTTP 503 service unavailable") == "transient_error"
    assert ci_verdict._classify("unexpected malformed evidence") == "pending"
    assert "[redacted]" in ci_verdict._safe_error(Exception("authorization=x"))


def test_current_head_terminal_failure_includes_job_reference(monkeypatch):
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: "b" * 40)
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "main")
    monkeypatch.setattr(ci_verdict.mergedecide, "_check_contexts", lambda *a, **k:
                        type("C", (), {"blocked": False, "met": False,
                                       "evidence": "required check: [('completed', 'failure')]"})())
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [{"id": 12, "head_sha": "b" * 40}])
    monkeypatch.setattr(ci_verdict.mergeauth, "check_runs_for_sha", lambda *a: [])
    monkeypatch.setattr(ci_verdict.mergeauth, "run_job_outcomes", lambda *a: [
        {"id": 15, "run_id": 12, "name": "unit", "status": "completed",
         "conclusion": "failure", "html_url": "https://github.com/acme/project/actions/runs/12"}
    ])
    result = ci_verdict.verdict("acme/project", 12)
    assert result["state"] == "failed"
    assert result["failed_jobs"][0]["id"] == 15
    assert result["head"] == "b" * 40


def test_head_change_during_read_invalidates_prior_green(monkeypatch):
    heads = iter(["c" * 40, "d" * 40])
    monkeypatch.setattr(ci_verdict.mergerepo, "pr_oid", lambda *a: next(heads))
    monkeypatch.setattr(ci_verdict.mergeauth, "pr_base_branch", lambda *a: "main")
    monkeypatch.setattr(ci_verdict.mergedecide, "_check_contexts", lambda *a, **k:
                        type("C", (), {"blocked": False, "met": True, "evidence": "green"})())
    monkeypatch.setattr(ci_verdict.mergeauth, "actions_runs_for_sha", lambda *a: [])
    monkeypatch.setattr(ci_verdict.mergeauth, "check_runs_for_sha", lambda *a: [])
    monkeypatch.setattr(ci_verdict.mergeauth, "run_job_outcomes", lambda *a: [])
    result = ci_verdict.verdict("acme/project", 12)
    assert result["state"] == "pending"
    assert result["diagnostic"] == "PR head/base changed during CI read"
