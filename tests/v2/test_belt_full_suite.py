"""#829: with ``release.full_suite`` ``apipe run`` merges only after that workflow passed on the approved head.

As in ``test_belt_auto_merge``, GitHub is a fake behind ``gh_run.run``: no workflow is dispatched and
nothing is merged anywhere.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import belt_claude, ci_verdict, cievidence, mergeauth, mergedecide
from agentic_pipeline.controller import ControllerError
from agentic_pipeline.manifest import ManifestError, load_validate
from test_belt_auto_merge import (  # noqa: F401  (fixtures)
    LANDED, ON, OTHER, Remote, _merged, _root, _says_nothing_was_merged, approved_run, station,
)
from test_belt_real_e2e import FID
from test_controller import TEST_REPO
from test_controller_merge_receipt import PR

pytestmark = pytest.mark.real_spec_verification

SUITE = ON + "  full_suite: full-suite.yml\n"
SUITE_PATH = ".github/workflows/full-suite.yml"
PIPELINE_PATH = ".github/workflows/pipeline.yml"
BRANCH = "claude/feature"
DISPATCH = f"repos/{TEST_REPO}/actions/workflows/full-suite.yml/dispatches"


def _url(ident: int) -> str:
    return f"https://github.com/{TEST_REPO}/actions/runs/{ident}"


def _done(payload=None, code: int = 0, stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], code, "" if payload is None else json.dumps(payload), stderr)


class SuiteRemote(Remote):
    """The pull request's GitHub with the runs of the full-suite workflow."""

    def __init__(self, monkeypatch, head: str) -> None:
        super().__init__(monkeypatch, head)
        self.suite: list[dict] = []
        self.dispatches: list[list[str]] = []
        self.dispatch_answer = None  # None: GitHub accepts; else what the dispatch returns or raises
        self.lists_dispatched = True  # whether an accepted dispatch shows up in the run list
        self.runs_answer = None  # replaces the whole answer of the run list
        self.pull_head = {"sha": head, "ref": BRANCH, "repo": {"full_name": TEST_REPO}}

    def add(self, status="completed", conclusion="success", *, ident=900, number=1, head=None, path=SUITE_PATH,
            event="workflow_dispatch") -> dict:
        row = {"id": ident, "run_number": number, "run_attempt": 1, "name": "full-suite", "path": path,
               "event": event, "head_sha": head or self.head, "head_branch": BRANCH, "status": status,
               "conclusion": conclusion, "html_url": _url(ident), "created_at": "2027-01-01T00:00:00Z",
               "repository": {"full_name": TEST_REPO}, "head_repository": {"full_name": TEST_REPO}}
        self.suite.append(row)
        return row

    def answer(self, argv):
        text = " ".join(argv)
        if DISPATCH in text:
            self.dispatches.append(argv)
            if isinstance(self.dispatch_answer, BaseException):
                raise self.dispatch_answer
            if self.dispatch_answer is not None:
                return self.dispatch_answer
            if self.lists_dispatched:
                self.add("queued", None)
            return _done()
        if "/actions/runs?head_sha=" in text:
            if self.runs_answer is not None:
                if isinstance(self.runs_answer, BaseException):
                    raise self.runs_answer
                return self.runs_answer
            asked = text.split("head_sha=")[1].split("&")[0]
            pipeline = {"id": 700, "run_number": 1, "run_attempt": 1, "name": "pipeline", "path": PIPELINE_PATH,
                        "event": "pull_request", "head_sha": self.head, "status": "completed",
                        "conclusion": "success", "html_url": _url(700)}
            rows = [row for row in [pipeline, *self.suite] if row["head_sha"] == asked]
            return _done([{"total_count": len(rows), "workflow_runs": rows}])
        for row in self.suite:
            if f"/actions/runs/{row['id']}/jobs" in text:
                jobs = [{"id": row["id"] * 10 + n, "run_id": row["id"], "head_sha": row["head_sha"], "name": name,
                         "status": row["status"], "conclusion": row["conclusion"]}
                        for n, name in enumerate(("full-suite", "full-suite-graph"))]
                return _done([{"total_count": len(jobs), "jobs": jobs}])
        if argv[1] == "api" and argv[2].endswith(f"/pulls/{PR}"):
            found = json.loads(super().answer(argv).stdout)
            found["head"] = self.pull_head
            return _done(found)
        return super().answer(argv)


@pytest.fixture
def suite(request, monkeypatch):
    station_of = request.getfixturevalue("station")

    def build(release: str = SUITE):
        s = station_of(release)
        s.github = SuiteRemote(monkeypatch, s.head)
        return s
    return build


def _no_merge(s, code: int, out: dict, *needles: str) -> str:
    assert code == 0 and out["outcome"] == "merge_decision", out
    assert s.github.merges == [] and s.state == "QA_APPROVED" and "RELEASE_MERGE_REQUESTED" not in s.events()
    _says_nothing_was_merged(out, "")
    note = out["notes"][-1]
    assert all(needle in note for needle in needles), note
    return note


def _after_decision(monkeypatch, change) -> None:
    """``change`` happens after the belt's decision and before it reads the suite."""
    real = belt_claude.ClaudeMerge.decide

    def decide(self, *a, **k):
        verdict = real(self, *a, **k)
        change()
        return verdict

    monkeypatch.setattr(belt_claude.ClaudeMerge, "decide", decide)


def _before_merge_exec(s, monkeypatch, change) -> None:
    """``change`` happens after the belt read the suite and before the merge path reads it again."""
    real = s.ctrl.submit_release

    def submit(*a, **k):
        change()
        return real(*a, **k)

    monkeypatch.setattr(s.ctrl, "submit_release", submit)


# -- the setting -----------------------------------------------------------------

def test_full_suite_is_absent_by_default_and_takes_a_workflow_file_name(tmp_path):
    p = tmp_path / "pipeline.yaml"
    for text in ("version: 1\n", ON):
        p.write_text(text, encoding="utf-8")
        assert load_validate(p).release_full_suite == "", text
    for name in ("full-suite.yml", "suite_2.yaml"):
        p.write_text(ON + f"  full_suite: {name}\n", encoding="utf-8")
        assert load_validate(p).release_full_suite == name


@pytest.mark.parametrize("value", [
    "true", "1", "", "[full-suite.yml]", "''", ".github/workflows/full-suite.yml", "'..\\full-suite.yml'",
    "full-suite.txt", "full-suite", "'full suite.yml'", ".yml", "'full-suite.yml '", '"full-suite.yml\\n"',
    "'a?b.yml'",
])
def test_a_full_suite_that_is_not_a_plain_workflow_name_is_a_config_error(tmp_path, value):
    p = tmp_path / "pipeline.yaml"
    p.write_text(ON + f"  full_suite: {value}\n", encoding="utf-8")
    with pytest.raises(ManifestError, match="release.full_suite"):
        load_validate(p)


@pytest.mark.parametrize("release", [
    "release:\n  full_suite: full-suite.yml\n",
    "release:\n  enabled: true\n  full_suite: full-suite.yml\n",
    "release:\n  enabled: true\n  auto_merge: false\n  full_suite: full-suite.yml\n",
])
def test_full_suite_needs_auto_merge(tmp_path, release):
    p = tmp_path / "pipeline.yaml"
    p.write_text(release, encoding="utf-8")
    with pytest.raises(ManifestError, match="release.full_suite: needs release.auto_merge: true"):
        load_validate(p)


def test_this_repository_waits_on_its_full_suite():
    root = Path(__file__).resolve().parents[2]
    assert load_validate(root / ".apipe" / "pipeline.yaml").release_full_suite == "full-suite.yml"
    assert (root / SUITE_PATH).is_file()


# -- the run of the belt ---------------------------------------------------------

def test_a_successful_suite_on_the_head_merges(suite):
    s = suite()
    s.github.add()
    code, out, _ = s.run()
    _merged(s, code, out)
    assert len(s.github.merges) == 1 and s.github.dispatches == []


def test_no_run_dispatches_once_and_a_later_run_merges(suite):
    s = suite()
    code, out, _ = s.run()
    _no_merge(s, code, out, "full-suite.yml", "started", BRANCH)
    assert s.github.dispatches == [["gh", "api", "--method", "POST", DISPATCH, "-f", f"ref={BRANCH}",
                                    "-f", f"inputs[head_sha]={s.head}"]]
    code, out, _ = s.run()  # the run is queued now
    _no_merge(s, code, out, _url(900), "queued")
    s.github.suite[0].update(status="completed", conclusion="success")
    code, out, _ = s.run()
    _merged(s, code, out)
    assert len(s.github.dispatches) == 1 and len(s.github.merges) == 1


def test_a_dispatched_run_that_is_not_listed_yet_is_not_started_again(suite):
    s = suite()
    s.github.lists_dispatched = False
    s.run()
    code, out, _ = s.run()
    _no_merge(s, code, out, "gh workflow run full-suite.yml", f"head_sha={s.head}")
    assert len(s.github.dispatches) == 1


@pytest.mark.parametrize("status", ["queued", "in_progress", "waiting", "pending", "requested"])
def test_an_unfinished_suite_merges_nothing(suite, status):
    s = suite()
    s.github.add(status, None)
    code, out, _ = s.run()
    _no_merge(s, code, out, _url(900), status)
    assert s.github.dispatches == []


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out", "skipped", "neutral",
                                        "startup_failure", "stale", "action_required"])
def test_a_suite_that_did_not_succeed_is_named_and_never_started_again(suite, conclusion):
    s = suite()
    s.github.add(conclusion=conclusion)
    for _ in range(2):
        code, out, _ = s.run()
        _no_merge(s, code, out, _url(900), conclusion, f"gh run rerun 900 --repo {TEST_REPO}")
    assert s.github.dispatches == []


def test_the_newest_run_counts(suite):
    s = suite()
    s.github.add(ident=900, number=1)
    s.github.add(conclusion="failure", ident=901, number=2)
    code, out, _ = s.run()
    _no_merge(s, code, out, _url(901), "failure")
    s.github.add(ident=902, number=3)
    code, out, _ = s.run()
    _merged(s, code, out)


@pytest.mark.parametrize("other", [
    {"path": ".github/workflows/other.yml"}, {"path": PIPELINE_PATH}, {"event": "pull_request"},
    {"event": "push"}, {"head": OTHER},
], ids=["other-workflow", "pipeline-workflow", "pull-request-event", "push-event", "other-head"])
def test_a_success_that_is_not_the_suite_on_this_head_does_not_count(suite, other):
    s = suite()
    s.github.add(**other)
    code, out, _ = s.run()
    _no_merge(s, code, out, "started")
    assert len(s.github.dispatches) == 1


def _broken(**changes):
    def change(github: SuiteRemote) -> None:
        row = github.add()
        for key, value in changes.items():
            if value is ...:
                del row[key]
            else:
                row[key] = value
    return change


def _listing(answer):
    def change(github: SuiteRemote) -> None:
        github.runs_answer = answer
    return change


def _two_that_disagree(github: SuiteRemote) -> None:
    github.add(ident=901, number=1)
    github.add(ident=900, number=2)


UNREADABLE = {
    "http-500": _listing(_done(code=1, stderr="HTTP 500")),
    "not-json": _listing(subprocess.CompletedProcess([], 0, "<html>", "")),
    "not-pages": _listing(_done({"workflow_runs": []})),
    "no-total": _listing(_done([{"workflow_runs": []}])),
    "cut-list": _listing(_done([{"total_count": 2, "workflow_runs": []}])),
    "gh-cannot-start": _listing(OSError("no gh")),
    "gh-hangs": _listing(subprocess.TimeoutExpired("gh", 60)),
    "undecodable": _listing(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")),
    "no-path": _broken(path=...),
    "no-event": _broken(event=None),
    "another-head-in-the-answer": _listing(_done([{"total_count": 1, "workflow_runs": [
        {"id": 900, "run_number": 1, "path": SUITE_PATH, "event": "workflow_dispatch", "head_sha": OTHER,
         "status": "completed", "conclusion": "success", "html_url": _url(900)}]}])),
    "no-status": _broken(status=...),
    "unknown-status": _broken(status="finished"),
    "status-not-text": _broken(status=["completed"]),
    "completed-without-a-conclusion": _broken(conclusion=None),
    "conclusion-not-text": _broken(conclusion=True),
    "no-run-number": _broken(run_number=...),
    "no-url": _broken(html_url=None),
    "newest-is-unclear": _two_that_disagree,
}


@pytest.mark.parametrize("case", UNREADABLE)
def test_unreadable_evidence_merges_and_dispatches_nothing(suite, monkeypatch, case):
    s = suite()
    _after_decision(monkeypatch, lambda: UNREADABLE[case](s.github))
    code, out, _ = s.run()
    _no_merge(s, code, out, "full suite", "unreadable")
    assert s.github.dispatches == []


def test_a_rejected_dispatch_says_why_and_a_later_run_tries_again(suite):
    s = suite()
    s.github.dispatch_answer = _done(code=1, stderr="HTTP 422: no workflow_dispatch trigger")
    code, out, _ = s.run()
    _no_merge(s, code, out, "could not be started", "HTTP 422", "default branch")
    s.github.dispatch_answer = None
    code, out, _ = s.run()
    _no_merge(s, code, out, "started the full suite")
    assert len(s.github.dispatches) == 2


@pytest.mark.parametrize("answer", [
    subprocess.TimeoutExpired("gh", 60), OSError("boom"), _done(code=-9),
], ids=["timeout", "oserror", "signal"])
def test_a_dispatch_without_a_known_outcome_is_not_repeated(suite, answer):
    s = suite()
    s.github.dispatch_answer = answer
    code, out, _ = s.run()
    _no_merge(s, code, out, "not known")
    s.github.dispatch_answer = None
    code, out, _ = s.run()
    _no_merge(s, code, out, "gh workflow run full-suite.yml")
    assert len(s.github.dispatches) == 1


HERE = {"full_name": TEST_REPO}


@pytest.mark.parametrize("changes", [
    {"sha": OTHER}, {"sha": None}, {"repo": {"full_name": "someone/fork"}}, {"repo": None}, {"ref": ""},
    {"ref": None},
], ids=["moved", "no-sha", "fork", "no-repo", "empty-ref", "no-ref"])
def test_nothing_is_dispatched_unless_the_branch_reads_as_the_approved_head(suite, monkeypatch, changes):
    s = suite()
    head = {"sha": s.head, "ref": BRANCH, "repo": HERE, **changes}
    _after_decision(monkeypatch, lambda: setattr(s.github, "pull_head", head))
    code, out, _ = s.run()
    _no_merge(s, code, out, "not started")
    assert s.github.dispatches == []


@pytest.mark.parametrize("start, later", [
    (SUITE, ON), (SUITE, ON + "  full_suite: other.yml\n"), (ON, SUITE),
    (SUITE, "release:\n  enabled: true\n"),
], ids=["removed", "changed", "added", "auto-merge-off"])
def test_a_full_suite_setting_that_changes_during_the_run_merges_nothing(suite, monkeypatch, start, later):
    s = suite(start)
    s.github.add()
    _after_decision(monkeypatch, lambda: _root(s.tmp, later))
    code, out, _ = s.run()
    _no_merge(s, code, out, "changed during the run")
    assert s.github.dispatches == []


# -- the check inside the merge path ---------------------------------------------

def _newer(**kwargs):
    return lambda github: github.add(ident=901, number=2, **kwargs)


CHANGED = {
    "newer-failure": _newer(conclusion="failure"),
    "newer-running": _newer(status="queued", conclusion=None),
    "rerun-running": lambda github: github.suite[0].update(status="in_progress", conclusion=None, run_attempt=2),
    "gone": lambda github: github.suite.clear(),
    "unreadable": _listing(_done(code=1, stderr="HTTP 500")),
    "malformed": lambda github: github.suite[0].pop("status"),
}


@pytest.mark.parametrize("case", CHANGED)
def test_a_result_that_changes_before_the_merge_refuses_it(suite, monkeypatch, case):
    s = suite()
    s.github.add()
    real = mergedecide.decide

    def decide(*a, **k):
        verdict = real(*a, **k)
        if s.state == "MERGING":  # inside merge-exec, after its reads of the other evidence
            monkeypatch.setattr(mergedecide, "decide", lambda *_a, **_k: verdict)
            CHANGED[case](s.github)
        return verdict

    monkeypatch.setattr(mergedecide, "decide", decide)
    code, out, _ = s.run()
    assert code == 1 and out["outcome"] == "decision", out
    assert "release.full_suite" in out["decision"]["evidence"]["summary"], out["decision"]
    assert s.github.merges == [] and s.github.dispatches == [] and s.state == "QA_APPROVED"
    assert s.events()[-2:] == ["RELEASE_MERGE_REQUESTED", "RELEASE_MERGE_REFUSED"]


def test_a_head_that_moves_before_the_merge_is_refused(suite, monkeypatch):
    s = suite()
    s.github.add()
    _before_merge_exec(s, monkeypatch, lambda: setattr(s.github, "head", OTHER))
    code, out, _ = s.run()
    assert code == 1 and out["outcome"] == "decision", out
    assert s.github.merges == [] and s.state == "QA_APPROVED"


def test_the_merge_path_gets_the_workflow_and_records_it(suite):
    s = suite()
    s.github.add()
    s.run()
    requested = next(e for e in s.ctrl.list_events(FID) if e["event_type"] == "RELEASE_MERGE_REQUESTED")
    assert requested["details"]["full_suite"] == "full-suite.yml"


def _decided_mergeable(s, monkeypatch):
    """The decision of a merge-exec run by hand, so that only what follows it is under test."""
    verdict = mergedecide.Verdict(pr=PR, repo=TEST_REPO, head_sha=s.head, decision=mergedecide.MERGEABLE)
    monkeypatch.setattr(mergedecide, "decide", lambda *a, **k: verdict)
    return s


def test_merge_exec_and_submit_release_by_hand_read_no_suite(suite, monkeypatch):
    s = _decided_mergeable(suite(), monkeypatch)
    out = mergedecide.merge_exec(TEST_REPO, PR, confirm=True, expected_head_sha=s.head, sleep=lambda _: None)
    assert out["ok"] is True, out
    assert len(s.github.merges) == 1 and s.github.dispatches == []


def test_a_merge_path_given_a_workflow_refuses_without_its_success(suite, monkeypatch):
    s = suite()
    with monkeypatch.context() as patched:
        _decided_mergeable(s, patched)
        out = mergedecide.merge_exec(TEST_REPO, PR, confirm=True, expected_head_sha=s.head, sleep=lambda _: None,
                                     full_suite="full-suite.yml")
    assert out["ok"] is False and "release.full_suite" in out["refused"], out
    assert s.github.merges == [] and s.github.dispatches == []
    f = s.ctrl.get_feature(FID)
    with pytest.raises(ControllerError) as exc:
        s.ctrl.submit_release(FID, expected_head_sha=s.head, expected_revision=f["revision"],
                              idempotency_key="by-belt", full_suite="full-suite.yml")
    assert exc.value.code == "release_merge_refused" and s.github.merges == []


# -- the suite's run is not the pipeline's run -----------------------------------

@pytest.mark.parametrize("status, conclusion", [("completed", "success"), ("completed", "failure")])
def test_the_suite_run_is_not_taken_for_the_pipeline_run(suite, status, conclusion):
    s = suite()
    without = mergedecide._check_contexts(TEST_REPO, s.head, base="main", sleep=lambda _: None)
    s.github.add(status, conclusion, ident=900, number=50)
    with_suite = mergedecide._check_contexts(TEST_REPO, s.head, base="main", sleep=lambda _: None)
    assert (with_suite.met, with_suite.blocked, with_suite.evidence) == (without.met, without.blocked,
                                                                        without.evidence)
    assert cievidence._newest_run(TEST_REPO, s.head, BRANCH) is None
    assert ci_verdict.verdict(TEST_REPO, PR)["state"] == "passed"


def test_the_suite_read_ignores_the_pipeline_run(suite):
    s = suite()
    assert mergeauth.full_suite_evidence(TEST_REPO, "full-suite.yml", s.head).state == "none"


def test_no_merge_and_no_dispatch_with_no_merge_flag(suite):
    s = suite()
    code, out, _ = s.run("--no-merge")
    assert code == 0 and out["outcome"] == "merge_decision"
    assert s.github.dispatches == [] and s.github.merges == []
    assert LANDED not in json.dumps(out)
