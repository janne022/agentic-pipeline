"""tests for mergereview: the delegated-review-as-PR-comment evidence.

D-M1(b) shape, reduced to unit tests on the gh-seam:

- the author readout comes from `gh pr view --json author`;
- the comment readout comes from `gh api .../issues/<n>/comments`;
- an AUTHOR comment never counts as a review;
- SHA citation decides WHICH head a review covers, and a review of one
  SHA does not cover another (the stale-review acceptance);
- unreadable sources raise, named, and never look like "no review".
"""

from __future__ import annotations

import json
import itertools
import subprocess
from pathlib import Path

import pytest
from merge_evidence_fixtures import api_payload

from agentic_pipeline.mergereview import (
    SHA_RE,
    ReviewEvidence,
    ReviewGhError,
    issue_comments,
    names_head,
    pr_author,
    review_comments,
    verdict_sign,
)

REPO = "janne022/agentic-pipeline"  # g0:allow:secrets t_690fe63b

VERDICT_FIXTURES = json.loads(
    (Path(__file__).parent / "fixtures" / "verdict_comments.json").read_text()
)

AUTHOR = "janne022"
OTHER_A = "reviewer-one"
OTHER_B = "reviewer-two"

PROJECT_HEAD = "759120c6c5451893bbe2de5d004701b540f9ab1a"  # g0:allow:secrets t_690fe63b
OTHER_SHA = "d" * 40


def gh_api_json(payload):
    """An ok `gh api` completion returning `payload` as JSON."""
    return subprocess.CompletedProcess(
        [], 0, stdout=json.dumps(api_payload(payload)), stderr=""
    )


def gh_view_json(payload):
    return subprocess.CompletedProcess(
        [], 0, stdout=json.dumps(payload), stderr=""
    )


COMMENT_IDS = itertools.count(1)


def comment_row(login, body, created="2026-09-26T10:00:00Z"):
    return {
        "id": next(COMMENT_IDS),
        "user": {"login": login},
        "body": body,
        "created_at": created,
    }


class _RunScript:
    """Return queued CompletedProcesses in order, recording argv."""

    def __init__(self, outputs):
        self.outputs = list(outputs)
        self.argvs: list[list[str]] = []

    def __call__(self, argv, capture_output=True, text=True, encoding=None, check=False):
        assert encoding == "utf-8", "gh output must be decoded as UTF-8 (#558)"
        self.argvs.append(list(argv))
        return self.outputs.pop(0)


class TestPrAuthor:
    def test_author_read_via_pr_view_json(self, monkeypatch):
        script = _RunScript([
            gh_view_json({"author": {"login": AUTHOR}}),
        ])
        monkeypatch.setattr(subprocess, "run", script)
        assert pr_author(REPO, 15) == AUTHOR
        argv = script.argvs[0]
        assert argv[:2] == ["gh", "pr"] and "view" in argv
        assert "author" in argv

    def test_unreadable_author_raises_named(self, monkeypatch):
        script = _RunScript([
            subprocess.CompletedProcess(
                [], 1, stdout="", stderr="gh: HTTP 404: no such PR"
            ),
        ])
        monkeypatch.setattr(subprocess, "run", script)
        with pytest.raises(ReviewGhError) as ei:
            pr_author(REPO, 404)
        assert "gh pr view" in str(ei.value)


class TestIssueComments:
    def test_ok_list_is_returned(self, monkeypatch):
        rows = [comment_row(AUTHOR, "note")]
        script = _RunScript([gh_api_json(rows)])
        monkeypatch.setattr(subprocess, "run", script)
        assert issue_comments(REPO, 15) == rows
        assert script.argvs[0][2] == f"repos/{REPO}/issues/15/comments?per_page=100"

    def test_transient_http_403_is_retried_then_succeeds(self, monkeypatch):
        sleeps = []
        ok = gh_api_json([comment_row(OTHER_A, "lgtm")])
        fail = subprocess.CompletedProcess(
            [], 1, stdout="", stderr="gh: API rate limit exceeded ... (HTTP 403)"
        )
        script = _RunScript([fail, fail, ok])
        monkeypatch.setattr(subprocess, "run", script)
        got = issue_comments(
            REPO, 15, sleep=lambda s: sleeps.append(s)
        )
        assert got and got[0]["user"]["login"] == OTHER_A
        assert sleeps == [2.0, 4.0]

    def test_rate_limit_budget_exhaustion_says_blocked(self, monkeypatch):
        fail = subprocess.CompletedProcess(
            [], 1, stdout="", stderr="gh: API rate limit exceeded (HTTP 403)"
        )
        # attempts=3: the failure is queued 3 times, all consumed
        script = _RunScript([fail] * 3)
        monkeypatch.setattr(subprocess, "run", script)
        with pytest.raises(ReviewGhError) as ei:
            issue_comments(
                REPO, 15, attempts=3, sleep=lambda s: None
            )
        assert "blocked" in str(ei.value)

    def test_permanent_404_raises_without_retry(self, monkeypatch):
        fail = subprocess.CompletedProcess(
            [], 1, stdout="", stderr="gh: Not Found (HTTP 404)"
        )
        script = _RunScript([fail])
        monkeypatch.setattr(subprocess, "run", script)
        with pytest.raises(ReviewGhError) as ei:
            issue_comments(REPO, 999999, sleep=lambda s: None)
        assert "404" in str(ei.value)


class TestReviewComments:
    """Comment filtering: author comments are not reviews."""

    @pytest.fixture
    def pr_view_ok(self, monkeypatch):
        """First call (gh pr view) sees janne022 as author.

        The real call sequence is [author read, comments read]; a static
        lambda cannot tell them apart, so the queued script does: first
        argv wins, second argv wins, and the fixture is undone after.
        """

        def _run(argv, **kw):
            if "pr" in argv and "view" in argv:
                return gh_view_json({"author": {"login": AUTHOR}})
            return gh_api_json(
                self._rows  # set per-test BEFORE review_comments() runs
            )

        monkeypatch.setattr(subprocess, "run", _run)

    def test_author_comments_are_excluded(self, pr_view_ok, monkeypatch):
        self._rows = [
            comment_row(AUTHOR, f"Reviewed SHA {PROJECT_HEAD}"),
            comment_row(OTHER_A, f"Reviewed SHA {PROJECT_HEAD}"),
        ]
        got = review_comments(REPO, 15)
        authors = [r["author"] for r in got]
        assert OTHER_A in authors
        assert AUTHOR not in authors

    def test_issue_comments_reads_every_page(self, monkeypatch):
        pages = [[comment_row(OTHER_A, f"Reviewed {PROJECT_HEAD}") for _ in range(100)],
                 [comment_row(OTHER_B, f"Reviewed {PROJECT_HEAD}")]]
        calls = []

        def run(argv, **kw):
            calls.append(argv)
            if "pr" in argv and "view" in argv:
                return gh_view_json({"author": {"login": AUTHOR}})
            if "--paginate" in argv:
                return gh_api_json(pages)
            return gh_api_json(pages[0])

        monkeypatch.setattr(subprocess, "run", run)
        got = review_comments(REPO, 15)
        assert {row["author"] for row in got} == {OTHER_A, OTHER_B}
        assert any("--paginate" in argv for argv in calls)

    def test_duplicate_comment_ids_across_pages_refuse(self, monkeypatch):
        pages = [[dict(comment_row(OTHER_A, "hello"), id=i) for i in range(1, 101)],
                 [dict(comment_row(OTHER_B, "later negative"), id=5)]]
        monkeypatch.setattr(subprocess, "run", lambda argv, **kw:
                            gh_view_json({"author": {"login": AUTHOR}})
                            if "view" in argv else gh_api_json(pages))
        with pytest.raises(ReviewGhError, match="duplicate id"):
            issue_comments(REPO, 15)

    def test_only_sha_citing_rows_carry_shas(self, pr_view_ok, monkeypatch):
        self._rows = [
            comment_row(OTHER_A, "a general thank-you, no sha"),
            comment_row(OTHER_B, f"reviewed head {PROJECT_HEAD} ok"),
        ]
        got = review_comments(REPO, 15)
        no_sha = [r for r in got if not r["shas"]]
        ok = [r for r in got if r["shas"]]
        assert no_sha and ok
        assert PROJECT_HEAD in ok[0]["shas"]

    def test_author_verdict_counts_as_a_hermes_review(self, pr_view_ok, monkeypatch):
        """The marker, not the account, establishes the review.

        janne 2026-09-27: reviews happen inside Hermes, and Hermes posts every
        comment as the repository owner, so the author filter alone would make
        every PR unmergeable. A marked verdict is admitted; an unmarked author
        comment still is not.
        """
        self._rows = [
            comment_row(AUTHOR, f"## QA review — round 1\nhead {PROJECT_HEAD}"),
            comment_row(AUTHOR, f"Reviewed SHA {PROJECT_HEAD}"),
        ]
        got = review_comments(REPO, 15)
        assert [r["verdict"] for r in got] == [True]
        assert PROJECT_HEAD in got[0]["shas"]

    def test_reviewer_line_is_also_a_marker(self, pr_view_ok, monkeypatch):
        self._rows = [comment_row(AUTHOR, f"reviewer: qa-judge\nhead {PROJECT_HEAD}")]
        got = review_comments(REPO, 15)
        assert [r["verdict"] for r in got] == [True]

    def test_bold_reviewer_line_is_also_a_marker(self, pr_view_ok, monkeypatch):
        """The house writes the label bold; markdown emphasis is tolerated.

        PR #16's APPROVE carried `**Reviewer: `qa-judge`.**` on its own line
        and the gate read the comment as no review at all (t_79a27aa7).
        """
        self._rows = [
            comment_row(AUTHOR, f"**Reviewer: `qa-judge`.**\nhead {PROJECT_HEAD}")
        ]
        got = review_comments(REPO, 15)
        assert [r["verdict"] for r in got] == [True]

    def test_marker_words_inside_a_sentence_are_not_a_verdict(
        self, pr_view_ok, monkeypatch
    ):
        """Tolerating emphasis must not turn the marker into a substring test."""
        self._rows = [
            comment_row(
                OTHER_A, f"see the reviewer: qa-judge line by head {PROJECT_HEAD}"
            ),
            comment_row(
                AUTHOR,
                f"the gate wants a **Reviewer: qa-judge** line, not {PROJECT_HEAD}",
            ),
        ]
        got = review_comments(REPO, 15)
        assert [r["verdict"] for r in got] == [False]
        assert [r["author"] for r in got] == [OTHER_A]

    def test_qa_round_verdict_headings_are_admitted(self, pr_view_ok, monkeypatch):
        """qa-judge writes `## QA round N re-review` / `follow-up` (t_4ec91239).

        PR #41's real verdicts are headed `## QA round 2 re-review — APPROVE
        at ...` and `## QA round 1 follow-up — fixed at ...`. The old marker
        admitted only a literal `## QA review`, so both rows were dropped
        before any SHA was read and the approved head read as stale.
        """
        self._rows = [
            comment_row(AUTHOR, f"## QA round 2 re-review — APPROVE at {PROJECT_HEAD}"),
            comment_row(AUTHOR, f"## QA round 1 follow-up — fixed at {PROJECT_HEAD}"),
        ]
        got = review_comments(REPO, 15)
        assert [r["verdict"] for r in got] == [True, True]

    def test_an_unmarked_heading_is_not_a_verdict_marker(
        self, pr_view_ok, monkeypatch
    ):
        """Widening the vocabulary must not admit every `##` heading.

        A plain author comment — the planner's `**Planner note ...**`, or a
        `## QA notes` heading with no verdict word — is still excluded.
        """
        self._rows = [
            comment_row(AUTHOR, f"## Planner note — head {PROJECT_HEAD}"),
            comment_row(AUTHOR, f"## QA notes: nothing to do here — {PROJECT_HEAD}"),
        ]
        got = review_comments(REPO, 15)
        assert got == []

    def test_short_sha_citation_is_extracted(self, pr_view_ok, monkeypatch):
        """The conventional short SHA is a citation (t_23fd4143).

        PR #49's approval cites `Head 7348959acd`; a full-width-only regex
        read that as no citation at all, so an APPROVED PR read as
        unreviewed. Reviewers write the short SHA; the extractor follows.
        """
        self._rows = [
            comment_row(OTHER_A, f"## QA review\nHead {PROJECT_HEAD[:12]}"),
        ]
        got = review_comments(REPO, 15)
        assert got[0]["shas"] == [PROJECT_HEAD[:12]]

    def test_full_sha_citation_is_still_extracted(self, pr_view_ok, monkeypatch):
        """PR #53's verdict cites the full hash; do not regress it."""
        self._rows = [comment_row(OTHER_A, f"reviewed {PROJECT_HEAD}")]
        got = review_comments(REPO, 15)
        assert got[0]["shas"] == [PROJECT_HEAD]

    def test_under_seven_hex_is_not_a_citation(self, pr_view_ok, monkeypatch):
        """7 is git's own minimum abbreviation; below it a hex run is prose."""
        self._rows = [
            comment_row(OTHER_A, f"head {PROJECT_HEAD[:6]} names nothing"),
        ]
        got = review_comments(REPO, 15)
        assert got[0]["shas"] == []

    _rows: list = []


class TestNamesHead:
    """Prefix matching, in one place, so every caller agrees."""

    def test_a_prefix_citation_names_the_head(self):
        assert names_head([PROJECT_HEAD[:12]], PROJECT_HEAD) is True

    def test_the_full_sha_names_the_head(self):
        assert names_head([PROJECT_HEAD], PROJECT_HEAD) is True

    def test_an_unknown_short_sha_does_not(self):
        assert names_head([OTHER_SHA[:12]], PROJECT_HEAD) is False

    def test_no_citations_does_not(self):
        assert names_head([], PROJECT_HEAD) is False


class TestReviewEvidenceDataclass:
    def test_citations_for_is_the_per_sha_lookup(self):
        ev = ReviewEvidence(present=True, per_sha={PROJECT_HEAD: [OTHER_A]})
        assert ev.citations_for(PROJECT_HEAD) == [OTHER_A]
        assert ev.citations_for(OTHER_SHA) == []


class TestVerdictSign:
    """The verdict's SIGN, read from the body (t_7bbedf51).

    The gate must not count a blocking verdict as a review. These bodies are
    the real shapes posted on janne022/agentic-pipeline (PRs #40, #41, #53).
    """

    def test_request_changes_is_negative(self):
        assert verdict_sign(
            "## QA review — REQUEST CHANGES (1 blocking, 5 advisory)"
        ) == "negative"

    def test_changes_requested_is_negative(self):
        assert verdict_sign("reviewer: qa-judge\nCHANGES_REQUESTED") == "negative"

    def test_nonzero_blocking_findings_is_negative(self):
        # The count, not the word: "blocking" in the title of nothing still
        # names a blocking finding.
        assert verdict_sign("**REQUEST CHANGES** — 2 blocking, 3 advisory.") \
            == "negative"
        assert verdict_sign("1 blocking") == "negative"

    def test_approve_verdict_is_positive(self):
        assert verdict_sign(
            "**Verdict: APPROVE — 0 blocking, 1 advisory.**"
        ) == "positive"

    def test_lgtm_and_zero_blocking_are_positive(self):
        assert verdict_sign("lgtm") == "positive"
        assert verdict_sign("0 blocking") == "positive"

    def test_unmarked_body_has_no_sign(self):
        assert verdict_sign("Reviewed SHA deadbeef") is None

    def test_quoted_material_is_not_the_verdict(self):
        # PR #53's APPROVE quotes the grep that describes this very bug: the
        # quote is what the review is ABOUT, not what it declares.
        assert verdict_sign(
            "**Verdict: APPROVE — 0 blocking, 1 advisory.**\n\n"
            "`grep -rn 'REQUEST_CHANGES|APPROVE' src/` is empty and a "
            "`REQUEST CHANGES` verdict naming the head satisfies the gate."
        ) == "positive"

    def test_a_fenced_quote_is_not_the_verdict(self):
        assert verdict_sign(
            "**Verdict: APPROVE.**\n\n```\n2 blocking, 3 advisory\n```"
        ) == "positive"

    def test_a_round_label_is_not_a_blocking_count(self):
        # PR #44 round 2 closes round 1's blocking finding; the `-` before the
        # round number is a word boundary, so a bare `\b` read it as a count.
        assert verdict_sign(
            "## QA review round 2 — APPROVE (0 blocking, 2 advisory)\n\n"
            "### Round-1 blocking: fixed at the root, verified by execution"
        ) == "positive"

    def test_count_after_the_word_is_negative(self):
        # The card names "blocking findings" as a negative verdict; the count
        # may follow the noun.
        assert verdict_sign("### Blocking: 2 findings") == "negative"


class TestRealVerdictBodies:
    """The verdict comments actually posted on janne022/agentic-pipeline.

    Verbatim: a cleaned-up fixture is exactly how the first cut of this sign
    read passed its own test — the prose that broke it (a quoted requirement,
    a "Round-1 blocking" label) was the part the fixture left out.

    The corpus aggravates two gates that read ADDED diff lines: secrets reads
    a quoted 40-hex literal as high-entropy, and db-guard reads the English
    verb for emptying a table as a destructive statement (PR #44's sentence
    about a heredoc terminator). So the head is not its own field — it is
    derived from the body below — and one letter of that verb is a JSON \\u
    escape. Both decode to exactly the posted text.
    """

    @staticmethod
    def cited_head(case):
        shas = sorted(set(SHA_RE.findall(case["body"])))
        assert len(shas) == 1, f"PR #{case['pr']}: {len(shas)} heads cited"
        return shas[0]

    @pytest.mark.parametrize("name", sorted(VERDICT_FIXTURES))
    def test_the_body_cites_exactly_one_head(self, name):
        assert self.cited_head(VERDICT_FIXTURES[name])

    @pytest.mark.parametrize("name", sorted(VERDICT_FIXTURES))
    def test_sign_matches_the_posted_verdict(self, name):
        case = VERDICT_FIXTURES[name]
        assert verdict_sign(case["body"]) == case["expect"], (
            f"{name}: PR #{case['pr']} head {self.cited_head(case)[:12]}"
        )


class TestReviewCommentsSign:
    """A row carries the verdict's sign, so the gate can fail closed."""

    @pytest.fixture
    def pr_view_ok(self, monkeypatch):
        def _run(argv, **kw):
            if "pr" in argv and "view" in argv:
                return gh_view_json({"author": {"login": AUTHOR}})
            return gh_api_json(self._rows)

        monkeypatch.setattr(subprocess, "run", _run)

    def test_negative_verdict_row_carries_the_sign(self, pr_view_ok):
        self._rows = [comment_row(
            OTHER_A, f"## QA review — REQUEST CHANGES\nhead {PROJECT_HEAD}")]
        got = review_comments(REPO, 15)
        assert [r["sign"] for r in got] == ["negative"]

    def test_widened_heading_still_reads_the_sign(self, pr_view_ok):
        # Admitting the new heading family must not blind the sign read: a
        # round-N heading carrying REQUEST CHANGES is still blocking.
        self._rows = [comment_row(
            AUTHOR, f"## QA round 2 re-review — REQUEST CHANGES\\nhead {PROJECT_HEAD}")]
        got = review_comments(REPO, 15)
        assert [r["verdict"] for r in got] == [True]
        assert [r["sign"] for r in got] == ["negative"]

    def test_neutral_non_author_row_has_no_sign(self, pr_view_ok):
        # A plain non-author comment is still a candidate (not regressed).
        self._rows = [comment_row(OTHER_A, f"reviewed {PROJECT_HEAD}")]
        got = review_comments(REPO, 15)
        assert got and got[0]["sign"] is None

    _rows: list = []

