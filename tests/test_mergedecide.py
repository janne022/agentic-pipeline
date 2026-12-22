"""mergedecide: D-M1 — the five-condition merge decision (t_690fe63b).

Red-step tests: each names a behavior the rule requires. All reads go
through monkeypatched subprocess seams (no live network); the live API
probes that settled the designs live in test_mergeauth/test_mergerepo.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from merge_evidence_fixtures import api_payload

from agentic_pipeline import gh_run, mergedecide
from agentic_pipeline.mergeauth import SourceError
from agentic_pipeline.mergedecide import (
    BLOCKED,
    MERGEABLE,
    NOT_YET,
    PullNumberError,
    decide,
)
from agentic_pipeline.mergereview import SHA_RE

REPO = "janne022/agentic-pipeline"  # g0:allow:secrets t_690fe63b
HEAD = "5ea89e3" + "0" * 33
OTHER = "fe59d23" + "0" * 33

# The verdict comments actually posted on this repo, verbatim (t_7bbedf51).
# The head is derived from each body — see test_mergereview's fixture note.
VERDICT_FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures" / "verdict_comments.json").read_text()
)
APPROVALS = sorted(n for n, c in VERDICT_FIXTURES.items()
                   if c["expect"] == "positive")
REJECTIONS = sorted(n for n, c in VERDICT_FIXTURES.items()
                    if c["expect"] == "negative")


def cited_head(case):
    """The head the body names — the fixture stores it once, in the body."""
    shas = sorted(set(SHA_RE.findall(case["body"])))
    assert len(shas) == 1, f"PR #{case['pr']}: {len(shas)} heads cited"
    return shas[0]


class _Res:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _view(payload):
    return _Res(stdout=json.dumps(api_payload(payload)))


def make_script(monkeypatch, mapping):
    """subprocess.run seam: dispatch on the first mapping key found in argv."""
    mapping.setdefault("baseRefName", lambda a: _view({"baseRefName": "main"}))
    mapping.setdefault("/statuses?", lambda a: _view([]))
    mapping.setdefault("/check-runs?", lambda a: _Res(stdout=json.dumps([{"total_count": 0, "check_runs": []}])))
    def run(argv, **kw):
        text = " ".join(str(a) for a in argv)
        for key, responder in mapping.items():
            if key in text:
                out = responder(argv)
                if isinstance(out, Exception):
                    raise out
                return out
        return _Res(returncode=1, stderr=f"unmatched: {text}")
    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(gh_run, "run", run)
    return run


class StubLadder:
    """_run_ladder_in_worktree seam: records calls without running git."""

    def __init__(self, exit_code, checks):
        self.exit_code = exit_code
        self.checks = checks
        self.calls = []

    def __call__(self, repo_path, fetched, base):
        self.calls.append((repo_path, fetched, base))
        return self.exit_code, self.checks


def stub_ladder_exit(monkeypatch, exit_code, checks):
    stub = StubLadder(exit_code, checks)
    monkeypatch.setattr(mergedecide, "_run_ladder_in_worktree", stub)
    return stub


GOOD_JOB = [{"id": 1, "name": "unit", "status": "completed", "conclusion": "success"}]
GOOD_BODY = "## Requirements\nx\n\n## Acceptance\ny"


def _seams(monkeypatch, *, head=HEAD, review=None, mergeable=None,
           body=None, ladder=None, raise_head=None, runs=None,
           jobs=None, fetch=None, repo_slug=None, base_branch="main"):
    """All five evidence seams at once, plus head; each fresh per call."""
    monkeypatch.setattr(mergedecide.mergeprovenance, "trusted_review",
                        lambda repo, number, sha, comment: True)
    monkeypatch.setattr(mergedecide.mergeauth, "required_checks_for_branch",
                        lambda repo, base: ["unit"])
    ladder = ladder if ladder is not None else StubLadder(0, [("unit", "PASS")])
    monkeypatch.setattr(mergedecide, "_run_ladder_in_worktree", ladder)
    runs = runs if runs is not None else [
        {"name": "ci", "run_number": 3, "id": 700,
         "head_sha": head, "status": "completed", "conclusion": "success"}]
    jobs = jobs if jobs is not None else GOOD_JOB
    if fetch is not None:
        monkeypatch.setattr(mergedecide, "_PULL_FETCH_HEAD", fetch)
    if repo_slug is not None:
        monkeypatch.setattr(mergedecide, "_OVERRIDE_REPO", repo_slug)
    return make_script(monkeypatch, {
        "baseRefName": lambda a: _view({"baseRefName": base_branch}),
        "headRefOid": (
            (lambda a: (_ for _ in ()).throw(raise_head)) if raise_head else
            (lambda a: _view({"headRefOid": head}))
        ),
        "head_sha=": lambda a: _view({"workflow_runs": runs}),
        "/jobs": lambda a: _Res(stdout=json.dumps(api_payload({"jobs": jobs}, head))),
        "/comments": lambda a: _view(review if review is not None else []),
        "author": lambda a: _view({"author": {"login": "janne022"}}),
        "mergeable": lambda a: _view(mergeable if mergeable is not None else {
            "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}),
        '--json body': lambda a: _view({"body": body if body is not None else GOOD_BODY}),
    })


class TestVerdictShape:
    """The verdict names every condition, met or not, with evidence."""

    def test_five_conditions_present_in_order(self, monkeypatch):
        _seams(monkeypatch)
        verdict = decide(REPO, 16, sleep=lambda s: None)
        assert [c.name for c in verdict.conditions] == [
            "a-required-contexts", "b-review-comment", "c-mergeable",
            "d-ladder", "e-pr-body",
        ]

    def test_all_met_yields_mergeable(self, monkeypatch):
        _seams(monkeypatch, review=[
            {"user": {"login": "qa-judge"},
             "body": f"APPROVE, 0 blocking; reviewed {HEAD}"}],
            repo_slug=REPO, fetch=lambda p, repo, number: HEAD)
        verdict = decide(REPO, 16, repo_path=Path("."),
                         sleep=lambda s: None)
        assert verdict.decision == MERGEABLE
        assert all(c.met for c in verdict.conditions), \
            "\n".join(f"{c.name}: {c.evidence}" for c in verdict.conditions)

    def test_short_of_all_five_names_every_unmet(self, monkeypatch):
        _seams(monkeypatch, review=[], body="## Gate evidence only",
               repo_slug=REPO, fetch=lambda p, repo, number: HEAD)
        verdict = decide(REPO, 24, repo_path=Path("."),
                         sleep=lambda s: None)
        assert verdict.decision == NOT_YET
        unmet = [c.name for c in verdict.unmet()]
        assert set(unmet) == {"b-review-comment", "e-pr-body"}
        for cond in verdict.unmet():
            assert cond.evidence, f"{cond.name} carries no evidence"

    def test_head_sha_read_and_reported(self, monkeypatch):
        _seams(monkeypatch, body="")
        verdict = decide(REPO, 16, sleep=lambda s: None)
        assert verdict.head_sha == HEAD


class TestContextRule:
    """D-M1(a): required context green on the EXACT head SHA."""

    @pytest.mark.parametrize("state", ["failure", "error", "pending"])
    def test_required_failing_commit_status_blocks_green_check(self, monkeypatch, state):
        _seams(monkeypatch)
        monkeypatch.setattr(mergedecide.mergeauth, "commit_statuses_for_sha",
                            lambda repo, sha: [{"id": 10, "context": "unit", "state": state}])
        cond = mergedecide._check_contexts(REPO, HEAD, sleep=lambda _: None)
        assert not cond.met
        assert state in cond.evidence

    def test_latest_commit_status_for_context_wins(self, monkeypatch):
        _seams(monkeypatch)
        monkeypatch.setattr(mergedecide.mergeauth, "commit_statuses_for_sha", lambda repo, sha: [
            {"id": 11, "context": "unit", "state": "success"},
            {"id": 10, "context": "unit", "state": "failure"},
        ])
        assert mergedecide._check_contexts(REPO, HEAD, sleep=lambda _: None).met

    def test_commit_status_can_satisfy_unbound_required_context(self, monkeypatch):
        _seams(monkeypatch, runs=[])
        monkeypatch.setattr(mergedecide.mergeauth, "commit_statuses_for_sha",
                            lambda repo, sha: [{"id": 10, "context": "unit", "state": "success"}])
        assert mergedecide._check_contexts(REPO, HEAD, sleep=lambda _: None).met

    def test_unreadable_commit_statuses_block_even_if_check_is_green(self, monkeypatch):
        _seams(monkeypatch)
        def fail(*args):
            raise SourceError("HTTP 403 commit statuses unreadable")
        monkeypatch.setattr(mergedecide.mergeauth, "commit_statuses_for_sha", fail)
        result = mergedecide._check_contexts(REPO, HEAD, sleep=lambda _: None)
        assert result.blocked and not result.met

    def test_status_alone_does_not_prove_an_app_bound_context(self, monkeypatch):
        _seams(monkeypatch, runs=[])
        monkeypatch.setattr(mergedecide.mergeauth, "required_checks_for_branch", lambda *args: [("unit", 42)])
        monkeypatch.setattr(mergedecide.mergeauth, "commit_statuses_for_sha",
                            lambda repo, sha: [{"id": 10, "context": "unit", "state": "success"}])
        monkeypatch.setattr(mergedecide.mergeauth, "check_runs_for_sha", lambda *args: [])
        result = mergedecide._check_contexts(REPO, HEAD, sleep=lambda _: None)
        assert not result.met
        assert "missing required app" in result.evidence

    def test_green_context_returns_met(self, monkeypatch):
        _seams(monkeypatch, body="")
        verdict = decide(REPO, 16, sleep=lambda s: None)
        cond = [c for c in verdict.conditions
                if c.name == "a-required-contexts"][0]
        assert cond.met is True
        assert "success" in cond.evidence and HEAD[:12] in cond.evidence

    def test_decision_uses_fetched_pr_base_not_caller_default(self, monkeypatch):
        _seams(monkeypatch, base_branch="release/2")
        seen = []
        monkeypatch.setattr(mergedecide.mergeauth, "required_checks_for_branch",
                            lambda repo, base: seen.append(base) or ["unit"])
        decide(REPO, 16, sleep=lambda s: None)
        assert seen == ["release/2"]

    def test_head_change_during_evidence_collection_blocks_decision(self, monkeypatch):
        _seams(monkeypatch)
        heads = iter([HEAD, OTHER])
        monkeypatch.setattr(mergedecide.mergerepo, "pr_oid",
                            lambda repo, number: next(heads))
        verdict = decide(REPO, 16, sleep=lambda s: None)
        assert verdict.decision == BLOCKED
        assert "changed during" in verdict.conditions[-1].evidence

    def test_non_main_base_requires_its_configured_build_context(self, monkeypatch):
        _seams(monkeypatch, runs=[{"name": "build", "run_number": 3, "id": 700, "head_sha": HEAD}],
               jobs=[{"name": "build / check", "status": "completed",
                      "conclusion": "success"}])
        monkeypatch.setattr(mergedecide.mergeauth, "required_checks_for_branch",
                            lambda repo, base: ["build / check"])
        cond = mergedecide._check_contexts(REPO, HEAD, base="release/2",
                                           sleep=lambda s: None)
        assert cond.met is True
        assert "build / check" in cond.evidence

    def test_red_matching_job_cannot_be_masked_by_green_duplicate(self, monkeypatch):
        _seams(monkeypatch, runs=[{"name": "build", "run_number": 3, "id": 700, "head_sha": HEAD}],
               jobs=[{"name": "build / check", "status": "completed",
                      "conclusion": "success"},
                     {"name": "build / check", "status": "completed",
                      "conclusion": "failure"}])
        monkeypatch.setattr(mergedecide.mergeauth, "required_checks_for_branch",
                            lambda repo, base: ["build / check"])
        cond = mergedecide._check_contexts(REPO, HEAD, base="release/2",
                                           sleep=lambda s: None)
        assert cond.met is False
        assert "failure" in cond.evidence

    def test_app_bound_context_uses_only_that_apps_check_run(self, monkeypatch):
        _seams(monkeypatch)
        monkeypatch.setattr(mergedecide.mergeauth, "required_checks_for_branch",
                            lambda repo, base: [("build / check", 42)])
        monkeypatch.setattr(mergedecide.mergeauth, "check_runs_for_sha", lambda repo, sha: [
            {"id": 1, "name": "build / check", "head_sha": HEAD, "status": "completed",
             "conclusion": "failure", "app": {"id": 42}},
            {"id": 2, "name": "build / check", "head_sha": HEAD, "status": "completed",
             "conclusion": "success", "app": {"id": 99}},
        ])
        cond = mergedecide._check_contexts(REPO, HEAD, base="release/2",
                                           sleep=lambda s: None)
        assert cond.met is False
        assert "failure" in cond.evidence

    def test_no_runs_names_the_never_ran_context(self, monkeypatch):
        # Real shape from recon: PR 12 triggered no ci run at its head,
        # because the pipeline never ran there. The empty list is a fact
        # about THIS SHA, not an error.
        monkeypatch.setattr(mergedecide.mergeauth, "required_checks_for_branch",
                            lambda repo, base: ["unit"])
        script = make_script(monkeypatch, {
            "headRefOid": lambda a: _view({"headRefOid": HEAD}),
            "head_sha=": lambda a: _view({"workflow_runs": []}),
            "/comments": lambda a: _view([]),
            "author": lambda a: _view({"author": {"login": "janne022"}}),
            "mergeable": lambda a: _view({"mergeable": None}),
            '--json body': lambda a: _view({"body": ""}),
        })
        stub_ladder_exit(monkeypatch, 0, [])
        verdict = decide(REPO, 12, sleep=lambda s: None)
        cond = [c for c in verdict.conditions
                if c.name == "a-required-contexts"][0]
        assert cond.met is False
        assert "never run" in cond.evidence
        assert "unit" in cond.evidence

    def test_failing_job_is_not_met_with_its_conclusion(self, monkeypatch):
        monkeypatch.setattr(mergedecide.mergeauth, "required_checks_for_branch",
                            lambda repo, base: ["unit"])
        make_script(monkeypatch, {
            "headRefOid": lambda a: _view({"headRefOid": HEAD}),
            "head_sha=": lambda a: _view({"workflow_runs": [
                {"name": "ci", "run_number": 3, "id": 700}]}),
            "/jobs": lambda a: _view({"jobs": [
                {"name": "unit", "status": "completed", "conclusion": "failure"}]}),
            "/comments": lambda a: _view([]),
            "author": lambda a: _view({"author": {"login": "janne022"}}),
            "mergeable": lambda a: _view({"mergeable": None}),
            '--json body': lambda a: _view({"body": ""}),
        })
        stub_ladder_exit(monkeypatch, 0, [])
        verdict = decide(REPO, 16, sleep=lambda s: None)
        cond = [c for c in verdict.conditions
                if c.name == "a-required-contexts"][0]
        assert cond.met is False
        assert "failure" in cond.evidence

    def test_actions_runs_failure_is_blocked_not_not_yet(self, monkeypatch):
        def boom(argv):
            raise SourceError("blocked: rate-limited: repos/.../actions/runs")
        make_script(monkeypatch, {
            "headRefOid": lambda a: _view({"headRefOid": HEAD}),
            "head_sha=": boom,
            "/comments": lambda a: _view([]),
            "author": lambda a: _view({"author": {"login": "janne022"}}),
            "mergeable": lambda a: _view({"mergeable": None}),
            '--json body': lambda a: _view({"body": ""}),
        })
        stub_ladder_exit(monkeypatch, 0, [])
        verdict = decide(REPO, 16, sleep=lambda s: None)
        assert verdict.decision == BLOCKED
        cond = [c for c in verdict.unmet()
                if c.name == "a-required-contexts"][0]
        assert cond.blocked is True


class TestStaleReviewRule:
    """A PR whose head moved after review is `not yet` — stale review."""

    def test_moved_head_rejected_even_with_new_green(self, monkeypatch):
        # Review names the OLD head; the head has since moved. Green CI on
        # the new head does not rescue a stale review.
        _seams(monkeypatch, head=OTHER, review=[
            {"user": {"login": "qa-judge"}, "body": f"reviewed {HEAD}"}],
            repo_slug=REPO, fetch=lambda p, repo, number: OTHER)
        verdict = decide(REPO, 16, repo_path=Path("."),
                         sleep=lambda s: None)
        assert verdict.decision == NOT_YET
        cond = [c for c in verdict.conditions
                if c.name == "b-review-comment"][0]
        assert cond.met is False
        assert "stale" in cond.evidence.lower()
        assert HEAD[:12] in cond.evidence

    def test_review_of_the_current_head_is_met(self, monkeypatch):
        _seams(monkeypatch, review=[
            {"user": {"login": "qa-judge"},
             "body": f"APPROVE, 0 blocking; reviewed {HEAD}"}])
        verdict = decide(REPO, 16, sleep=lambda s: None)
        cond = [c for c in verdict.conditions
                if c.name == "b-review-comment"][0]
        assert cond.met is True

    def test_no_comments_names_the_author_exclusion(self, monkeypatch):
        # Author's own comments are not an independent review (gatekeeper
        # rule, card D-M1b). Only non-author comments count.
        _seams(monkeypatch, review=[
            {"user": {"login": "janne022"}, "body": f"reviewed {HEAD}"}, ],
            mergeable={"mergeable": None})
        verdict = decide(REPO, 16, sleep=lambda s: None)
        cond = [c for c in verdict.conditions
                if c.name == "b-review-comment"][0]
        assert cond.met is False
        assert "author" in cond.evidence


class TestBlockingVerdictRule:
    """t_7bbedf51: a NEGATIVE verdict citing the head does not open the gate.

    The gate counted any comment citing the head; a `REQUEST CHANGES` verdict
    naming the head therefore satisfied D-M1(b) — a blocking review read as an
    approval. These bodies are the real ones posted on this repo (PRs #40, #41).
    """

    def _b_condition(self, monkeypatch, review, head=HEAD):
        _seams(monkeypatch, review=review, head=head)
        verdict = decide(REPO, 16, sleep=lambda s: None)
        return [c for c in verdict.conditions
                if c.name == "b-review-comment"][0]

    @pytest.mark.parametrize("name", APPROVALS)
    def test_the_posted_approvals_satisfy_the_gate(self, monkeypatch, name):
        # Verbatim bodies. A cleaned-up fixture hid this defect: PR #53's
        # APPROVE quotes the requirement, PRs #44/#26 round 2 cite the
        # "Round-1 blocking" label of the round they close, and each read
        # negative under a whole-body match (qa-judge B1).
        case = VERDICT_FIXTURES[name]
        head = cited_head(case)
        cond = self._b_condition(monkeypatch, [
            {"user": {"login": "janne022"}, "body": case["body"]}],
            head=head)
        assert cond.met is True, cond.evidence
        assert "janne022" in cond.evidence and head[:12] in cond.evidence

    @pytest.mark.parametrize("name", REJECTIONS)
    def test_the_posted_rejections_do_not(self, monkeypatch, name):
        case = VERDICT_FIXTURES[name]
        head = cited_head(case)
        cond = self._b_condition(monkeypatch, [
            {"user": {"login": "janne022"}, "body": case["body"]}],
            head=head)
        assert cond.met is False
        assert "REQUEST CHANGES" in cond.evidence
        assert head[:12] in cond.evidence

    def test_request_changes_verdict_does_not_satisfy_the_gate(self, monkeypatch):
        cond = self._b_condition(monkeypatch, [
            {"user": {"login": "janne022"},
             "body": f"## QA review — REQUEST CHANGES (1 blocking, 5 advisory)\n"
                     f"head {HEAD}"},
        ])
        assert cond.met is False
        assert "blocking" in cond.evidence.lower()
        assert HEAD[:12] in cond.evidence

    def test_blocking_findings_alone_are_enough_to_block(self, monkeypatch):
        # No `REQUEST CHANGES` wording; the blocking finding count is the sign.
        cond = self._b_condition(monkeypatch, [
            {"user": {"login": "qa-judge"},
             "body": f"2 blocking, 3 advisory on head {HEAD}"},
        ])
        assert cond.met is False
        assert "blocking" in cond.evidence.lower()

    def test_unsigned_investigating_comment_does_not_open_review_gate(self, monkeypatch):
        cond = self._b_condition(monkeypatch, [{
            "user": {"login": "qa-judge"},
            "body": f"## QA review\nInvestigating {HEAD}",
        }])
        assert cond.met is False

    def test_approve_verdict_still_satisfies_and_names_reviewer(self, monkeypatch):
        cond = self._b_condition(monkeypatch, [
            {"user": {"login": "janne022"},
             "body": f"## QA review\nreviewer: qa-judge\n"
                     f"**Verdict: APPROVE — 0 blocking, 1 advisory.**\nhead {HEAD}"},
        ])
        assert cond.met is True
        assert "janne022" in cond.evidence and HEAD[:12] in cond.evidence

    def test_negative_wins_over_positive_on_the_same_head(self, monkeypatch):
        # Ordering must not decide: negative first or last, it blocks.
        for rows in (
            [{"user": {"login": "qa-judge"},
              "body": f"REQUEST CHANGES\nhead {HEAD}"},
             {"user": {"login": "planner"}, "body": f"APPROVE\nhead {HEAD}"}],
            [{"user": {"login": "planner"}, "body": f"APPROVE\nhead {HEAD}"},
             {"user": {"login": "qa-judge"},
              "body": f"REQUEST CHANGES\nhead {HEAD}"}],
        ):
            cond = self._b_condition(monkeypatch, rows)
            assert cond.met is False, cond.evidence

    def test_negative_verdict_on_another_head_does_not_block(self, monkeypatch):
        # Only a verdict about THIS head blocks; a stale negative is stale.
        cond = self._b_condition(monkeypatch, [
            {"user": {"login": "qa-judge"},
             "body": f"## QA review — REQUEST CHANGES\nhead {OTHER}"},
            {"user": {"login": "planner"}, "body": f"APPROVE\nhead {HEAD}"},
        ])
        assert cond.met is True, cond.evidence

    def test_unmarked_author_comment_is_still_excluded(self, monkeypatch):
        # PR #53 must not regress: a plain author comment citing the head is
        # not a review, sign or no sign.
        cond = self._b_condition(monkeypatch, [
            {"user": {"login": "janne022"}, "body": f"reviewed SHA {HEAD}"},
        ])
        assert cond.met is False
        assert "author" in cond.evidence

    def test_markerless_round_negative_is_not_hidden_by_a_marked_approve(
        self, monkeypatch
    ):
        # t_7fb1dd55: the fail-open mirror. A `## QA round 2 re-review —
        # REQUEST CHANGES` naming the head matched no marker, so the author
        # filter dropped it BEFORE any SHA was collected — while the marked
        # APPROVE naming the same head was admitted. The gate read met:true
        # and the blocking verdict was invisible. Both rows are the author's;
        # the negative wins whatever heading it wears.
        cond = self._b_condition(monkeypatch, [
            {"user": {"login": "janne022"},
             "body": f"## QA review — PR #41, head {HEAD}\n\n"
                     f"**Verdict: APPROVE — 0 blocking.**"},
            {"user": {"login": "janne022"},
             "body": f"## QA round 2 re-review — REQUEST CHANGES\nhead {HEAD}"},
        ])
        assert cond.met is False, cond.evidence
        assert "REQUEST CHANGES" in cond.evidence
        assert HEAD[:12] in cond.evidence


class TestApprovalEvidenceNamesTheVerdict:
    """The met:true evidence must name the verdict word that opened the gate.

    Card t_4c58d303: the live read on PR #41 is `met:true`, but the evidence
    said `review comment by janne022 (Hermes verdict), janne022 (Hermes
    verdict) names head 6fa61d666420` — a reader cannot tell that the round-2
    APPROVE is what cleared it, next to the round-1 follow-up that only
    replied to the findings. These rows are PR #41's real ones: two verbatim
    from the corpus, the round-1 follow-up reproduced from its posted body
    (it cites both heads, so it is not a corpus fixture).
    """

    def _b(self, monkeypatch, rows, head):
        _seams(monkeypatch, review=rows, head=head)
        verdict = decide(REPO, 41, sleep=lambda s: None)
        return [c for c in verdict.conditions
                if c.name == "b-review-comment"][0]

    def _rows(self):
        old = cited_head(VERDICT_FIXTURES["changes_pr41"])
        new = cited_head(VERDICT_FIXTURES["approve_pr41_r2"])
        assert old != new
        return old, new, [
            {"user": {"login": "janne022"},
             "body": VERDICT_FIXTURES["changes_pr41"]["body"]},
            {"user": {"login": "janne022"}, "body": (
                f"## QA round 1 follow-up — fixed at `{new}`\n\n"
                f"Reviewed head was `{old}`; this commit extends it.")},
            {"user": {"login": "janne022"},
             "body": VERDICT_FIXTURES["approve_pr41_r2"]["body"]},
        ]

    def test_evidence_names_the_approve_and_the_head(self, monkeypatch):
        old, new, rows = self._rows()
        cond = self._b(monkeypatch, rows, new)
        assert cond.met is True, cond.evidence
        assert new[:12] in cond.evidence
        assert "APPROVE" in cond.evidence
        # The older blocking row cites the pre-fix head only. The widened
        # marker admits it, and it must not be reported as approving THIS head.
        assert old[:12] not in cond.evidence

    def test_the_blocking_row_still_wins_when_it_names_the_head(self, monkeypatch):
        # Widening the marker must not let the old REQUEST CHANGES row open the
        # gate: aimed at the head it cites, it is still a blocking verdict.
        old, _new, rows = self._rows()
        cond = self._b(monkeypatch, rows, old)
        assert cond.met is False
        assert "REQUEST CHANGES" in cond.evidence


class TestShortShaCitationRule:
    """The gate reads the SHA a reviewer actually writes (t_23fd4143).

    Every agent and human writes the conventional short SHA. Measured on the
    live repo: PR #49's APPROVE cites `Head 7348959acd` and PR #51's verdict
    cites `661cb37a88`; both read as "no review comment naming head" because
    the extractor demanded 40 characters.
    """

    def _b(self, verdict):
        return [c for c in verdict.conditions
                if c.name == "b-review-comment"][0]

    def test_twelve_char_citation_is_not_exact_head_evidence(self, monkeypatch):
        _seams(monkeypatch, review=[
            {"user": {"login": "qa-judge"},
             "body": f"APPROVE, 0 blocking; head {HEAD[:12]}"}])
        assert self._b(decide(REPO, 49, sleep=lambda s: None)).met is False

    def test_seven_char_citation_is_not_exact_head_evidence(self, monkeypatch):
        _seams(monkeypatch, review=[
            {"user": {"login": "qa-judge"},
             "body": f"APPROVE, 0 blocking; reviewed {HEAD[:7]}"}])
        assert self._b(decide(REPO, 49, sleep=lambda s: None)).met is False

    def test_full_sha_citation_is_met(self, monkeypatch):
        _seams(monkeypatch, review=[
            {"user": {"login": "qa-judge"},
             "body": f"APPROVE, 0 blocking; reviewed {HEAD}"}])
        assert self._b(decide(REPO, 53, sleep=lambda s: None)).met is True

    def test_wrong_short_sha_is_stale_not_met(self, monkeypatch):
        # A citation of another commit is a stale review, not an approval —
        # and the evidence names the commit it actually cites.
        _seams(monkeypatch, review=[
            {"user": {"login": "qa-judge"}, "body": f"reviewed {OTHER[:12]}"}])
        cond = self._b(decide(REPO, 49, sleep=lambda s: None))
        assert cond.met is False
        assert "stale" in cond.evidence.lower()
        assert OTHER[:12] in cond.evidence

    def test_a_six_char_prefix_does_not_name_the_head(self, monkeypatch):
        # Below git's minimum abbreviation the token is prose, not a citation.
        _seams(monkeypatch, review=[
            {"user": {"login": "qa-judge"}, "body": f"reviewed {HEAD[:6]}"}])
        cond = self._b(decide(REPO, 49, sleep=lambda s: None))
        assert cond.met is False


class TestBlindCredentialRule:
    """A blind credential is blocked, never mergeable."""

    def test_unreadable_head_flips_to_blocked(self, monkeypatch):
        _seams(monkeypatch, raise_head=PullNumberError(
            f"gh pr view 16 --repo {REPO}: HTTP 404"))
        verdict = decide(REPO, 16, sleep=lambda s: None)
        assert verdict.decision == BLOCKED
        assert verdict.unmet()[0].blocked is True

    def test_missing_repo_path_is_blocked(self, monkeypatch):
        _seams(monkeypatch, body="")
        verdict = decide(REPO, 16, repo_path=None, sleep=lambda s: None)
        assert verdict.decision == BLOCKED
        d = [c for c in verdict.unmet() if c.name == "d-ladder"][0]
        assert d.blocked is True

    def test_ladder_failure_is_not_mergeable(self, monkeypatch):
        _seams(monkeypatch, ladder=StubLadder(1, [
            ("unit", "FAIL: GATE:g0:tests:1: placeholder-marker-string")]),
            repo_slug=REPO, fetch=lambda p, repo, number: HEAD)
        verdict = decide(REPO, 16, repo_path=Path("."), sleep=lambda s: None)
        assert verdict.decision == NOT_YET
        d = [c for c in verdict.unmet() if c.name == "d-ladder"][0]
        assert d.met is False and "FAIL" in d.evidence


class TestLiveEvidenceRule:
    """The verdict is computed from evidence read at RUN TIME."""

    def test_changing_head_changes_the_verdict(self, monkeypatch):
        # The same stubs aimed at two heads: the verdict must follow the
        # head it was given, not a cached or card-supplied one.
        for head in (HEAD, OTHER):
            _seams(monkeypatch, head=head, review=[
                {"user": {"login": "qa-judge"},
                 "body": f"APPROVE, 0 blocking; reviewed {HEAD}"}])
            verdict = decide(REPO, 16, sleep=lambda s: None)
            assert verdict.head_sha == head
            b = [c for c in verdict.conditions
                 if c.name == "b-review-comment"][0]
            if head == HEAD:
                assert b.met is True
            else:
                assert b.met is False and "stale" in b.evidence.lower()

    def test_two_reads_same_stubs_deterministic_not_cached(self, monkeypatch):
        _seams(monkeypatch, review=[])
        first = decide(REPO, 16, sleep=lambda s: None)
        second = decide(REPO, 16, sleep=lambda s: None)
        assert first.decision == second.decision
        assert first is not second


def test_pr_files_duplicate_path_refuses_untrustworthy_listing(monkeypatch):
    result = type("Result", (), {"returncode": 0, "stdout": json.dumps([
        [{"filename": "a.py", "status": "modified"}],
        [{"filename": "a.py", "status": "modified"}],
    ])})()
    monkeypatch.setattr(mergedecide.subprocess, "run", lambda *a, **kw: result)
    monkeypatch.setattr(gh_run, "run", lambda *a, **kw: result)
    assert mergedecide._pr_changed_paths("o/r", 4) is None


class TestMergeableRule:
    def test_unknown_mergeable_is_not_met_not_blocked(self, monkeypatch):
        # `mergeable: UNKNOWN` encodes as null in gh --json. Polled, never
        # resolved -> a named not-yet, not a silent pass.
        def boom(argv):
            raise SourceError(
                "blocked: mergeable never resolved for PR #16; "
                "last states seen: ['null', 'null']")
        make_script(monkeypatch, {
            "headRefOid": lambda a: _view({"headRefOid": HEAD}),
            "head_sha=": lambda a: _view({"workflow_runs": [
                {"name": "ci", "run_number": 3, "id": 700}]}),
            "/jobs": lambda a: _view({"jobs": GOOD_JOB}),
            "/comments": lambda a: _view([]),
            "author": lambda a: _view({"author": {"login": "janne022"}}),
            "mergeable": boom,
            '--json body': lambda a: _view({"body": GOOD_BODY}),
        })
        stub_ladder_exit(monkeypatch, 0, [])
        verdict = decide(REPO, 16, sleep=lambda s: None)
        assert verdict.decision == BLOCKED
        cond = [c for c in verdict.unmet() if c.name == "c-mergeable"][0]
        assert cond.blocked is True


class TestPrBodyRule:
    def test_missing_requirements_heading_names_it(self, monkeypatch):
        _seams(monkeypatch, body="## Gate evidence only", review=[])
        verdict = decide(REPO, 24, sleep=lambda s: None)
        cond = [c for c in verdict.conditions if c.name == "e-pr-body"][0]
        assert cond.met is False
        assert "Requirements" in cond.evidence

    def test_ladder_records_its_calls(self, monkeypatch):
        stub = StubLadder(0, [("unit", "PASS")])
        _seams(monkeypatch, ladder=stub, review=[
            {"user": {"login": "qa-judge"}, "body": f"reviewed {HEAD}"}],
            repo_slug=REPO, fetch=lambda p, repo, number: HEAD)
        decide(REPO, 16, repo_path=Path("."), sleep=lambda s: None)
        assert len(stub.calls) == 1


@pytest.mark.parametrize("mark,met", [(" ", False), ("x", True)])
def test_an_open_acceptance_item_is_not_a_merge(monkeypatch, mark, met):
    _seams(monkeypatch, body=f"## Requirements\n- r\n\n## Acceptance\n- [{mark}] the run is green\n",
           review=[{"user": {"login": "qa-judge"}, "body": f"APPROVE, 0 blocking; reviewed {HEAD}"}],
           repo_slug=REPO, fetch=lambda p, repo, number: HEAD)
    verdict = mergedecide.decide(REPO, 16, repo_path=Path("."), sleep=lambda _: None)
    cond = next(c for c in verdict.conditions if c.name == "e-pr-body")
    assert cond.met is met and not cond.blocked
    assert verdict.mergeable is met
    assert ("the run is green (line 5)" in cond.evidence) is not met
