"""merge_exec: the D-M3 executor (t_690fe63b) — refuse, recheck, assert."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from merge_evidence_fixtures import api_payload

from agentic_pipeline import gh_run, mergedecide
from agentic_pipeline.mergedecide import merge_exec

REPO = "janne022/agentic-pipeline"  # g0:allow:secrets t_690fe63b
HEAD = "5ea89e3" + "0" * 33
NEW = "a" * 40


class _Res:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _view(payload):
    return _Res(stdout=json.dumps(api_payload(payload)))


def make_script(monkeypatch, mapping):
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


class _Clock:
    def __init__(self):
        self.pauses = []

    def __call__(self, s):
        self.pauses.append(s)


GOOD_JOB = [{"name": "unit", "status": "completed", "conclusion": "success"}]
GOOD_BODY = "## Requirements\nx\n\n## Acceptance\ny"
REVIEW = [{"user": {"login": "qa-judge"}, "body": f"APPROVE, 0 blocking; reviewed {HEAD}"}]


def _mergeable_script(monkeypatch, *, head=HEAD, merge_calls=None,
                      mergeable=None, run_merge=None, review=REVIEW,
                      changed_paths=None):
    """The full mergeable evidence set, plus the requested merge calls.

    The file listing and the contents read are part of the mergeable set:
    without them the executor cannot assert the landing, and a merge whose
    landing is unasserted must not report ok.
    """
    state = {"mtime": 0}
    paths = changed_paths if changed_paths is not None else [
        "src/agentic_pipeline/mergedecide.py"]

    def merge_commit(argv):
        state["mtime"] += 1
        if state["mtime"] >= 2:
            return _view({"state": "MERGED", "mergedAt": "2026-09-26T12:00:00Z",
                          "mergeCommit": {"oid": NEW}})
        return _view({"state": "OPEN", "mergedAt": None, "mergeCommit": None})

    mapping = {
        "baseRefName": lambda a: _view({"baseRefName": "main"}),
        "headRefOid": lambda a: _view({"headRefOid": head}),
        "head_sha=": lambda a: _view({"workflow_runs": [
            {"name": "ci", "run_number": 3, "id": 700}]}),
        "/jobs": lambda a: _view({"jobs": GOOD_JOB}),
        "/comments": lambda a: _view(review),
        "author": lambda a: _view({"author": {"login": "janne022"}}),
        "mergeable": lambda a: _view({
            "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}),
        "--json body": lambda a: _view({"body": GOOD_BODY}),
        "mergeCommit": merge_commit,
        "/files": lambda a: _Res(stdout=json.dumps(
            [[{"filename": p, "status": "modified"} for p in paths]])),
        f"repos/{REPO}/pulls/": lambda a: _view({"changed_files": len(paths)}),
        "/contents/": lambda a: _view({"type": "file"}),
        # The exact-head CI read also covers commit statuses and check runs;
        # a correctly configured repo has none failing at the head.
        "/statuses?": lambda a: _view([]),
        "/check-runs?": lambda a: _Res(stdout=json.dumps(
            [{"total_count": 0, "check_runs": []}])),
    }
    if mergeable is not None:
        mapping["mergeable"] = mergeable
    if run_merge is not None:
        mapping["pr merge"] = run_merge
    make_script(monkeypatch, mapping)
    monkeypatch.setattr(mergedecide.mergeprovenance, "trusted_review",
                        lambda repo, number, sha, comment: True)
    monkeypatch.setattr(mergedecide.mergeauth, "required_checks_for_branch",
                        lambda repo, base: ["unit"])
    monkeypatch.setattr(mergedecide.mergeauth, "commit_statuses_for_sha",
                        lambda repo, sha: [])
    return state


def _stub_dm5(monkeypatch):
    """The D-M5 conflict assertion is stubbed here; its own tests are in
    tests/test_mergerule.py, where the refusal is the subject."""
    monkeypatch.setattr(mergedecide, "check_conflicts",
                        lambda *a, **kw: {"ok": True, "merge_tree": HEAD})


def _stub_ladder(monkeypatch):
    """The ladder seam plus the repo-slug read `_check_ladder` performs."""
    monkeypatch.setattr(mergedecide, "_run_ladder_in_worktree",
                        lambda p, f, b: (0, [("unit", "PASS")]))
    monkeypatch.setattr(mergedecide, "_PULL_FETCH_HEAD",
                        lambda p, repo, number: HEAD)
    monkeypatch.setattr(mergedecide, "_OVERRIDE_REPO", REPO)


def test_deleted_files_are_excluded_from_content_readback(monkeypatch):
    calls = []
    monkeypatch.setattr(subprocess, "run", lambda argv, **kw: (
        calls.append(argv) or _Res(stdout=json.dumps([[
            {"filename": "src/gone.py", "status": "removed"},
            {"filename": "src/kept.py", "status": "modified"},
        ]] if "/files" in argv[2] else {"changed_files": 2}))))
    monkeypatch.setattr(gh_run, "run", lambda argv, **kw: (
        calls.append(argv) or _Res(stdout=json.dumps([[
            {"filename": "src/gone.py", "status": "removed"},
            {"filename": "src/kept.py", "status": "modified"},
        ]] if "/files" in argv[2] else {"changed_files": 2}))))
    assert mergedecide._pr_changed_paths(REPO, 3) == ["src/kept.py"]


class TestRefuse:
    def test_not_yet_refuses_without_merge_command(self, monkeypatch):
        seen = []

        def run_merge(argv, **kw):
            seen.append(list(argv))
            return _Res(returncode=0)
        _mergeable_script(monkeypatch, run_merge=run_merge, review=[])
        monkeypatch.setattr(mergedecide, "_PULL_FETCH_HEAD",
                            lambda p, repo, number: HEAD)
        monkeypatch.setattr(mergedecide, "_OVERRIDE_REPO", REPO)
        # A missing review comment means not-yet, no matter what else is green.
        outcome = merge_exec(REPO, 16, repo_path=Path("."),
                             sleep=lambda s: None)
        assert outcome["ok"] is False
        assert outcome["refused"] == "not yet"
        assert not seen  # gh pr merge was never attempted


class TestRecheck:
    def test_verdict_recomputed_before_action(self, monkeypatch):
        # The first decide says mergeable, the recheck says not-yet: no merge.
        seen = []

        def run_merge(argv, **kw):
            seen.append(list(argv))
            return _Res(returncode=0)
        flips = {"n": 0}

        def mergeable_flag(argv):
            flips["n"] += 1
            if flips["n"] < 2:
                return _view({"mergeable": "MERGEABLE",
                              "mergeStateStatus": "CLEAN"})
            return _view({"mergeable": None})

        _mergeable_script(monkeypatch, mergeable=mergeable_flag,
                          run_merge=run_merge)
        monkeypatch.setattr(mergedecide, "_run_ladder_in_worktree",
                            lambda p, f, b: (0, [("unit", "PASS")]))
        monkeypatch.setattr(mergedecide, "_PULL_FETCH_HEAD",
                            lambda p, repo, number: HEAD)
        monkeypatch.setattr(mergedecide, "_OVERRIDE_REPO", REPO)
        outcome = merge_exec(REPO, 16, repo_path=Path("."),
                             confirm=True, sleep=lambda s: None)
        assert outcome["ok"] is False
        assert "re-check" in outcome.get("refused", "")
        assert not seen


class TestExecute:
    def test_mergeable_and_confirm_executes_rebase(self, monkeypatch):
        seen = []
        _mergeable_script(monkeypatch, run_merge=lambda a, **kw: (
            seen.append(list(a)), _Res(returncode=0, stdout="Merged"))[1])
        # stub the ladder seam
        monkeypatch.setattr(mergedecide, "_run_ladder_in_worktree",
                            lambda p, f, b: (0, [("unit", "PASS")]))
        # stub the pull-plumbing fetch (not used; head path)
        monkeypatch.setattr(mergedecide, "_PULL_FETCH_HEAD",
                            lambda p, repo, number: HEAD)
        monkeypatch.setattr(mergedecide, "_OVERRIDE_REPO", REPO)
        # D-M5's real worktree merge is covered in tests/test_mergerule.py.
        _stub_dm5(monkeypatch)
        outcome = merge_exec(REPO, 16, repo_path=Path("."),
                             confirm=True, sleep=lambda s: None)
        assert outcome.get("ok") is True, outcome
        assert outcome["pr_state"] == "MERGED"
        assert outcome["land_sha"] == NEW
        assert outcome["changed_paths_checked"] == 1
        assert seen and "rebase" in " ".join(seen[0])
        assert "--match-head-commit" in seen[0]
        assert HEAD in seen[0]

    def test_expected_head_sha_pins_the_reviewed_head(self, monkeypatch):
        seen = []
        _mergeable_script(monkeypatch, run_merge=lambda a, **kw: (
            seen.append(list(a)), _Res(returncode=0, stdout="Merged"))[1])
        monkeypatch.setattr(mergedecide, "_run_ladder_in_worktree",
                            lambda p, f, b: (0, [("unit", "PASS")]))
        monkeypatch.setattr(mergedecide, "_PULL_FETCH_HEAD",
                            lambda p, repo, number: HEAD)
        monkeypatch.setattr(mergedecide, "_OVERRIDE_REPO", REPO)
        _stub_dm5(monkeypatch)
        outcome = merge_exec(REPO, 16, repo_path=Path("."), confirm=True,
                             expected_head_sha=NEW, sleep=lambda s: None)
        assert outcome.get("ok") is False
        assert outcome["head_moved"] is True
        assert not seen, "a PR head other than the pinned one must never be merged"

    def test_server_refuses_race_after_preflight_with_verified_head(self, monkeypatch):
        seen = []
        def endpoint(argv):
            seen.append(argv)
            expected = argv[argv.index("--match-head-commit") + 1]
            assert expected == HEAD
            # The branch advanced after the final preflight read.
            assert expected != NEW
            return _Res(returncode=1, stderr="head commit does not match")
        _mergeable_script(monkeypatch, run_merge=endpoint)
        _stub_ladder(monkeypatch)
        _stub_dm5(monkeypatch)
        outcome = merge_exec(REPO, 16, repo_path=Path("."), confirm=True, sleep=lambda _: None)
        assert seen and not outcome["ok"]
        assert "does not match" in outcome["refused"]

    def test_base_change_after_conflict_assertion_refuses_before_mutation(self, monkeypatch):
        seen = []
        _mergeable_script(monkeypatch, run_merge=lambda argv: seen.append(argv) or _Res())
        _stub_ladder(monkeypatch)
        def conflict(*args, **kwargs):
            monkeypatch.setattr(mergedecide.mergeauth, "pr_base_branch", lambda *a: "release/2")
            return {"ok": True}
        monkeypatch.setattr(mergedecide, "check_conflicts", conflict)
        outcome = merge_exec(REPO, 16, repo_path=Path("."), confirm=True, sleep=lambda _: None)
        assert not outcome["ok"] and not seen
        assert "base" in outcome["refused"]

    def test_unreadable_file_list_refuses_before_merging(self, monkeypatch):
        # The changed-file list is read twice: once by D-M2 (before acting)
        # and once for the landing assertion (after). If it cannot be read
        # at all, D-M2 refuses first — approval for an enforcement-layer
        # change cannot be established on an unestablished fact.
        seen = []
        _mergeable_script(monkeypatch, run_merge=lambda a, **kw: (
            seen.append(list(a)), _Res(returncode=0))[1])
        inner = subprocess.run  # the seam _mergeable_script installed

        def run(argv, **kw):
            if "/files" in " ".join(str(a) for a in argv):
                return _Res(returncode=1, stderr="HTTP 404")
            return inner(argv, **kw)
        monkeypatch.setattr(subprocess, "run", run)
        monkeypatch.setattr(gh_run, "run", run)
        _stub_ladder(monkeypatch)
        _stub_dm5(monkeypatch)
        outcome = merge_exec(REPO, 16, repo_path=Path("."),
                             confirm=True, sleep=lambda s: None)
        assert outcome.get("ok") is False, outcome
        assert "D-M2" in outcome.get("refused", "")
        assert not seen, "a merge ran on an unestablished approval state"

    def test_landing_unasserted_when_the_second_read_fails(self, monkeypatch):
        # The listing reads fine for D-M2, then the API fails before the
        # post-merge assertion. The merge already happened, so the landed
        # SHA is reported — but the landing is unproven, so it does not
        # report ok with nothing checked.
        _mergeable_script(monkeypatch, run_merge=lambda a, **kw: _Res(0))
        inner = subprocess.run  # the seam _mergeable_script installed
        calls = {"files": 0}

        def run(argv, **kw):
            if "/files" in " ".join(str(a) for a in argv):
                calls["files"] += 1
                if calls["files"] > 1:
                    return _Res(returncode=1, stderr="HTTP 502")
            return inner(argv, **kw)
        monkeypatch.setattr(subprocess, "run", run)
        monkeypatch.setattr(gh_run, "run", run)
        _stub_ladder(monkeypatch)
        _stub_dm5(monkeypatch)
        outcome = merge_exec(REPO, 16, repo_path=Path("."),
                             confirm=True, sleep=lambda s: None)
        assert calls["files"] == 7, "one pre-merge read plus six failed post-merge retries"
        assert outcome.get("ok") is False, outcome
        assert "unasserted" in outcome.get("refused", "")
        assert outcome["land_sha"] == NEW, "the landed sha is still reported"
