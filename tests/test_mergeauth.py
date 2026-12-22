"""mergeauth: the live evidence reads, their failure modes, and the seams.

Every acceptance-critical property (t_690fe63b):

- The read is LIVE: it uses the GitHub CLI/REST surface the pipeline runs
  on, and the verdict is computed from what the read returned at call time.
  A test pins the exact endpoints (head_sha in the Actions query, sha in
  the jobs path) because a wrong endpoint caused the parent card's whole
  class of collected-only evidence.

- Failure modes are NAMED, never silent. A read that cannot produce its
  fact raises `SourceError("blocked: ...")` rather than returning anything
  a caller could mistake for clean.

- Rate-limit-shaped failures retry a bounded number of times with a growing
  pause (measured live: gh API search endpoints rate-limit at 30 req/min;
  the message text is "API rate limit exceeded ... (HTTP 403)").
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import gh_run, mergeauth
from agentic_pipeline.mergeauth import (
    SourceError,
    actions_runs_for_sha,
    gh_api,
    merge_sha_after_rebase,
    pr_mergeability,
    run_job_outcomes,
)

REPO = "janne022/agentic-pipeline"  # g0:allow:secrets t_690fe63b

# A real historical run on PR 15's head (measured during recon):
# ci run 36203564291 at 759120c..., job "unit" completed/success.
PR15_HEAD = "759120c6c5451893bbe2de5d004701b540f9ab1a"  # g0:allow:secrets t_690fe63b


def _run(args):
    return subprocess.run(args, capture_output=True, text=True, check=False)


def _is_gh_authed() -> bool:
    return _run(["gh", "auth", "status"]).returncode == 0


requires_gh = pytest.mark.skipif(not _is_gh_authed(), reason="gh not authenticated")


class RecordingClock:
    """A sleep seam that records, so backoff behavior is asserted."""

    def __init__(self):
        self.calls: list[float] = []

    def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


class _Completed:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class FakeGh:
    """Scripted `subprocess.run` seam: a list of outcomes per call."""

    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls: list[list[str]] = []

    def __call__(self, args, **kwargs):
        self.calls.append(list(args))
        assert (
            "gh" == args[0]
        ), f"mergeauth must shell out to `gh`, saw argv[0]={args[0]!r}"
        if not self.outcomes:
            raise AssertionError("unexpected extra gh invocation")
        return self.outcomes.pop(0)


class TestGhApi:
    def test_success_returns_parsed_json(self, monkeypatch):
        fake = FakeGh([_Completed(stdout=json.dumps({"total_count": 0}))])
        monkeypatch.setattr(gh_run, "run", fake)
        assert gh_api("repos/x/y") == {"total_count": 0}

    def test_endpoint_survives_in_the_error(self, monkeypatch):
        fake = FakeGh([
            _Completed(returncode=8, stderr="gh: Not Found (HTTP 404)\n")
        ])
        monkeypatch.setattr(gh_run, "run", fake)
        with pytest.raises(SourceError) as ei:
            gh_api("repos/janne022/agentic-pipeline/compare/a...b")
        message = str(ei.value)
        assert "repos/janne022/agentic-pipeline/compare/a...b" in message
        assert "404" in message

    def test_rate_limit_retries_with_backoff_then_names_blocked(
        self, monkeypatch
    ):
        rate = _Completed(
            returncode=1,
            stderr="gh: API rate limit exceeded for user ID 1 ... (HTTP 403)",
        )
        clock = RecordingClock()
        fake = FakeGh([rate] * 7)  # more failures than the retry budget
        monkeypatch.setattr(gh_run, "run", fake)
        with pytest.raises(SourceError) as ei:
            gh_api("repos/x/y", attempts=6, sleep=clock)
        assert "blocked" in str(ei.value)
        assert "rate-limited" in str(ei.value)
        assert len(fake.outcomes) == 1, "one invocation left: the 6th failed"
        assert clock.calls == [2.0, 4.0, 6.0, 8.0, 10.0]

    def test_rate_limit_recovers_when_a_later_attempt_succeeds(
        self, monkeypatch
    ):
        rate = _Completed(
            returncode=1,
            stderr="gh: API rate limit exceeded ... (HTTP 403)",
        )
        clock = RecordingClock()
        fake = FakeGh([rate, rate, _Completed(stdout=json.dumps({"ok": 1}))])
        monkeypatch.setattr(gh_run, "run", fake)
        assert gh_api("repos/x/y", sleep=clock) == {"ok": 1}
        assert clock.calls == [2.0, 4.0]

    def test_permanent_failure_raises_the_first_time(self, monkeypatch):
        fake = FakeGh([
            _Completed(returncode=4, stderr="gh: Not Found (HTTP 404)")
        ])
        clock = RecordingClock()
        monkeypatch.setattr(gh_run, "run", fake)
        with pytest.raises(SourceError) as ei:
            gh_api("repos/x/y", sleep=clock)
        assert clock.calls == [], "a permanent failure must not sleep"
        assert "404" in str(ei.value)


class TestActionsRunsForSha:
    @requires_gh
    def test_live_sha_with_runs_returns_that_sha(self):
        runs = actions_runs_for_sha(REPO, PR15_HEAD)
        assert all(r["head_sha"] == PR15_HEAD for r in runs)
        assert any(r["name"] == "ci" for r in runs)

    @requires_gh
    def test_live_sha_with_runs_does_not_leak_other_branches_into_the_list(self):
        # PR 12's head had `mergeable: UNKNOWN` in recon but ONE ci run at
        # that head (run 36209807065). The list is SHA-scoped: every row
        # must carry that exact head_sha, no branch aggregate.
        runs = actions_runs_for_sha(
            REPO, "fe59d237cc17db96211fc0b587d2d9c4c179f845"  # g0:allow:secrets t_690fe63b
        )
        assert runs, "expected the recon'd ci run at this sha"
        assert all(
            r["head_sha"] == "fe59d237cc17db96211fc0b587d2d9c4c179f845"  # g0:allow:secrets t_690fe63b
            for r in runs
        )

    @requires_gh
    def test_live_sha_with_no_runs_returns_an_empty_list_not_an_error(self):
        # A blank public repo, arbitrary sha: 200 with zero runs (measured
        # live on octocat/Hello-World), NOT an exception.
        runs = actions_runs_for_sha(
            "octocat/Hello-World",
            "0000000000000000000000000000000000000000",
        )
        assert runs == []

    def test_actions_runs_combines_all_pages(self, monkeypatch):
        pages = [
            {"total_count": 2, "workflow_runs": [{"id": 1}]},
            {"total_count": 2, "workflow_runs": [{"id": 2}]},
        ]
        fake = FakeGh([_Completed(stdout=json.dumps(pages))])
        monkeypatch.setattr(gh_run, "run", fake)
        assert actions_runs_for_sha(REPO, PR15_HEAD) == [{"id": 1}, {"id": 2}]
        assert "--paginate" in fake.calls[0]

    def test_duplicate_ids_across_pages_refuse_partial_or_corrupt_evidence(self, monkeypatch):
        payload = [
            {"total_count": 2, "workflow_runs": [{"id": 7}]},
            {"total_count": 2, "workflow_runs": [{"id": 7}]},
        ]
        monkeypatch.setattr(subprocess, "run", FakeGh([
            _Completed(stdout=json.dumps(payload))]))
        monkeypatch.setattr(gh_run, "run", FakeGh([
            _Completed(stdout=json.dumps(payload))]))
        with pytest.raises(SourceError, match="duplicate id"):
            actions_runs_for_sha(REPO, PR15_HEAD)

    def test_query_carries_head_sha(self, monkeypatch):
        fake = FakeGh([_Completed(stdout=json.dumps([{"total_count": 0, "workflow_runs": []}]))])
        monkeypatch.setattr(gh_run, "run", fake)
        actions_runs_for_sha(REPO, PR15_HEAD)
        endpoint = fake.calls[0][2]
        assert f"head_sha={PR15_HEAD}" in endpoint
        assert endpoint.startswith(f"repos/{REPO}/actions/runs")

    @requires_gh
    def test_empty_repo_head_sha_reads_empty_not_exception(self):
        # Blank public repo, arbitrary sha: 200 with zero runs (measured
        # live on octocat/Hello-World), NOT an exception.
        assert actions_runs_for_sha(
            "octocat/Hello-World",
            "0000000000000000000000000000000000000000",
        ) == []


class TestPrMergeability:
    @requires_gh
    def test_live_mergeable_pr_resolves_without_polling(self):
        out = pr_mergeability(
            REPO, 15, sleep=RecordingClock(), initial_wait=0.0
        )
        assert out["mergeable"] in {"MERGEABLE", "CONFLICTING", "UNKNOWN"}
        assert "polls" in out

    def test_unknown_polls_until_resolved_then_says_how_many_rounds(
        self, monkeypatch
    ):
        clock = RecordingClock()
        rows = [
            _Completed(stdout=json.dumps({"mergeable": None, "mergeStateStatus": "UNKNOWN"})),
            _Completed(stdout=json.dumps({"mergeable": None, "mergeStateStatus": "UNKNOWN"})),
            _Completed(stdout=json.dumps({"mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"})),
        ]
        fake = FakeGh(rows)
        monkeypatch.setattr(gh_run, "run", fake)
        out = pr_mergeability(REPO, 27, sleep=clock, initial_wait=0.0)
        assert out == {"mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN", "polls": 2}
        assert len(clock.calls) == 2  # one re-poll sleep per UNKNOWN round

    def test_never_resolving_raises_blocked_with_the_states_it_saw(
        self, monkeypatch
    ):
        clock = RecordingClock()
        rows = [
            _Completed(stdout=json.dumps({"mergeable": None, "mergeStateStatus": "UNKNOWN"}))
            for _ in range(3)
        ]
        fake = FakeGh(rows)
        monkeypatch.setattr(gh_run, "run", fake)
        with pytest.raises(SourceError) as ei:
            pr_mergeability(
                REPO, 99, sleep=clock, initial_wait=0.0, rounds=3
            )
        assert "blocked: mergeable never resolved" in str(ei.value)
        assert "#99" in str(ei.value)

    def test_argv_names_the_pr_and_repo(self, monkeypatch):
        fake = FakeGh([
            _Completed(stdout=json.dumps({"mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}))
        ])
        monkeypatch.setattr(gh_run, "run", fake)
        pr_mergeability(REPO, 15, initial_wait=0.0)
        argv = fake.calls[0]
        assert "pr" in argv and "view" in argv
        assert "15" in argv and REPO in argv
        assert "--json" in argv


class TestRunJobOutcomes:
    @requires_gh
    def test_live_run_jobs_name_unit_and_its_conclusion(self):
        jobs = run_job_outcomes(REPO, 36203564291)
        by_name = {j["name"]: j for j in jobs}
        assert "unit" in by_name
        assert by_name["unit"]["status"] == "completed"
        assert by_name["unit"]["conclusion"] == "success"

    def test_jobs_endpoint_names_owner_and_run_id(self, monkeypatch):
        fake = FakeGh([_Completed(stdout=json.dumps([{"total_count": 0, "jobs": []}]))])
        monkeypatch.setattr(gh_run, "run", fake)
        assert run_job_outcomes("octocat", 42) == []
        endpoint = fake.calls[0][2]
        assert endpoint == "repos/octocat/actions/runs/42/jobs?per_page=100&filter=all"


class TestMergeShaAfterRebase:
    def test_returns_none_before_merge_lands(self, monkeypatch):
        clock = RecordingClock()
        rows = [
            _Completed(stdout=json.dumps({"mergeCommit": None, "state": "OPEN", "mergedAt": None})),
        ] * 2
        fake = FakeGh(rows)
        monkeypatch.setattr(gh_run, "run", fake)
        assert merge_sha_after_rebase(
            REPO, 15, PR15_HEAD, sleep=clock, rounds=2
        ) is None

    def test_returns_the_new_oid_once_it_moves(self, monkeypatch):
        clock = RecordingClock()
        new_oid = "0" * 40
        rows = [
            _Completed(stdout=json.dumps({"mergeCommit": None, "state": "OPEN", "mergedAt": None})),
            _Completed(stdout=json.dumps({"mergeCommit": {"oid": new_oid}, "state": "MERGED", "mergedAt": "t"})),
        ]
        fake = FakeGh(rows)
        monkeypatch.setattr(gh_run, "run", fake)
        out = merge_sha_after_rebase(
            REPO, 15, PR15_HEAD, sleep=clock, rounds=5
        )
        assert out == new_oid
@pytest.mark.parametrize("last", [
    _Completed(returncode=1, stderr="error connecting to api.github.com"),
    _Completed(stdout="<html>"),
    _Completed(stdout="{}"),
    _Completed(stdout=json.dumps({"mergeCommit": None, "state": "MERGED", "mergedAt": None})),
], ids=["network", "unreadable", "no-state", "merged-without-commit"])
def test_a_last_read_that_does_not_say_is_not_reported_as_not_merged(monkeypatch, last):
    open_row = _Completed(stdout=json.dumps({"mergeCommit": None, "state": "OPEN", "mergedAt": None}))
    monkeypatch.setattr(gh_run, "run", FakeGh([open_row, last]))
    with pytest.raises(mergeauth.MergeStateUnknown):
        merge_sha_after_rebase(REPO, 15, PR15_HEAD, sleep=RecordingClock(), rounds=2)


def test_required_checks_include_branch_protection_contexts(monkeypatch):
    calls = []

    def pages(endpoint, **kwargs):
        calls.append(endpoint)
        if "/rules/" in endpoint:
            return [[]]
        return [{"contexts": ["build / check"], "checks": [
            {"context": "build / check", "app_id": 42}]}]

    monkeypatch.setattr(mergeauth, "_gh_api_pages", pages)

    assert mergeauth.required_checks_for_branch("o/r", "release/2") == [
        ("build / check", 42)]
    assert any("branches/release%2F2/protection/required_status_checks" in c
               for c in calls)


def test_repository_rulesets_and_legacy_protection_are_both_read(monkeypatch):
    calls = []

    def pages(endpoint, **kwargs):
        calls.append(endpoint)
        if "/rules/" in endpoint:
            return [[{"ruleset_id": 23960963, "type": "required_status_checks",
                      "parameters": {"required_status_checks": [
                          {"context": "unit", "integration_id": 15368}]}}]]
        return [{"contexts": ["security"], "checks": [{"context": "security", "app_id": 42}]}]

    monkeypatch.setattr(mergeauth, "_gh_api_pages", pages)
    assert mergeauth.required_checks_for_branch("janne022/agentic-pipeline", "main") == [  # g0:allow:secrets t_068b4c5f non-secret test repository identifier
        ("security", 42), ("unit", 15368)]
    assert len(calls) == 2
    assert "/rules/branches/main" in calls[0]  # g0:allow:secrets t_068b4c5f non-secret ruleset endpoint path
    assert "/protection/required_status_checks" in calls[1]  # g0:allow:secrets #132 public GitHub API path


@pytest.mark.parametrize("status", ["HTTP 403", "HTTP 404"])
@pytest.mark.parametrize("protected", [True, False])
def test_unreadable_legacy_policy_only_accepted_for_proven_unprotected_branch(monkeypatch, status, protected):
    def pages(endpoint, **kwargs):
        if "/rules/" in endpoint:
            return [[]]
        raise mergeauth.SourceError(status)

    monkeypatch.setattr(mergeauth, "_gh_api_pages", pages)
    monkeypatch.setattr(mergeauth, "gh_api", lambda *args, **kwargs: {"name": "main", "protected": protected})
    if protected:
        with pytest.raises(mergeauth.SourceError, match=status):
            mergeauth.required_checks_for_branch("o/r", "main")
    else:
        assert mergeauth.required_checks_for_branch("o/r", "main") == []


def test_ruleset_only_branch_requires_independent_empty_classic_rule_evidence(monkeypatch):
    def pages(endpoint, **kwargs):
        if "/rules/" in endpoint:
            return [[{"ruleset_id": 1, "type": "required_status_checks",
                      "parameters": {"required_status_checks": [{"context": "unit", "integration_id": 42}]}}]]
        raise mergeauth.SourceError("HTTP 404")

    monkeypatch.setattr(mergeauth, "_gh_api_pages", pages)
    monkeypatch.setattr(mergeauth, "gh_api", lambda *args: {
        "name": "main", "protected": True, "protection": {"enabled": False}})
    monkeypatch.setattr(mergeauth, "_no_classic_rules", lambda repo: True)
    assert mergeauth.required_checks_for_branch("o/r", "main") == [("unit", 42)]
    monkeypatch.setattr(mergeauth, "_no_classic_rules", lambda repo: False)
    with pytest.raises(mergeauth.SourceError, match="HTTP 404"):
        mergeauth.required_checks_for_branch("o/r", "main")


@pytest.mark.parametrize("rules,permission,expected", [
    ({"totalCount": 0, "nodes": [], "pageInfo": {"hasNextPage": False}}, "ADMIN", True),
    ({"totalCount": 1, "nodes": [{"pattern": "main"}], "pageInfo": {"hasNextPage": False}}, "ADMIN", False),
    ({"totalCount": 0, "nodes": [], "pageInfo": {"hasNextPage": True}}, "ADMIN", False),
    ({"totalCount": 0, "nodes": [], "pageInfo": {"hasNextPage": False}}, "READ", None),
    ({"totalCount": False, "nodes": [], "pageInfo": {"hasNextPage": False}}, "ADMIN", None),
])
def test_classic_rule_absence_requires_complete_admin_response(monkeypatch, rules, permission, expected):
    monkeypatch.setattr(mergeauth, "_run_gh", lambda args: json.dumps({"data": {"repository": {
        "viewerPermission": permission, "branchProtectionRules": rules}}}))  # g0:allow:secrets #132 public GraphQL fields
    if expected is None:
        with pytest.raises(mergeauth.SourceError):
            mergeauth._no_classic_rules("o/r")
    else:
        assert mergeauth._no_classic_rules("o/r") is expected


def test_commit_statuses_use_sha_and_preserve_newest_first(monkeypatch):
    seen = []
    monkeypatch.setattr(mergeauth, "_gh_api_pages", lambda endpoint: seen.append(endpoint) or [[
        {"id": 2, "context": "unit", "state": "success"},
        {"id": 1, "context": "unit", "state": "failure"},
    ]])
    rows = mergeauth.commit_statuses_for_sha("o/r", PR15_HEAD)
    assert [row["id"] for row in rows] == [2, 1]
    assert seen == [f"repos/o/r/commits/{PR15_HEAD}/statuses?per_page=100"]


@pytest.mark.parametrize("row", [
    {"id": 1, "context": "", "state": "success"},
    {"id": 1, "context": "unit", "state": "unknown"},
    {"id": None, "context": "unit", "state": "success"},
])
def test_malformed_commit_status_fails_closed(monkeypatch, row):
    monkeypatch.setattr(mergeauth, "_gh_api_pages", lambda endpoint: [[row]])
    with pytest.raises(mergeauth.SourceError):
        mergeauth.commit_statuses_for_sha("o/r", PR15_HEAD)
