"""merge_exec: the D-M3 executor (t_690fe63b) — refuse, recheck, assert."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from hermes_pipeline import mergedecide
from hermes_pipeline.mergedecide import merge_exec

REPO = "janne022/hermes-pipeline"  # g0:allow:secrets t_690fe63b
HEAD = "5ea89e3" + "0" * 33
NEW = "a" * 40


class _Res:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


def _view(payload):
    return _Res(stdout=json.dumps(payload))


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
    return run


class _Clock:
    def __init__(self):
        self.pauses = []

    def __call__(self, s):
        self.pauses.append(s)


GOOD_JOB = [{"name": "unit", "status": "completed", "conclusion": "success"}]
GOOD_BODY = "## Requirements\nx\n\n## Acceptance\ny"
REVIEW = [{"user": {"login": "qa-judge"}, "body": f"reviewed {HEAD}"}]


def _mergeable_script(monkeypatch, *, head=HEAD, merge_calls=None,
                      mergeable=None, run_merge=None, review=REVIEW):
    """The full mergeable evidence set, plus the requested merge calls."""
    state = {"mtime": 0}

    def merge_commit(argv):
        state["mtime"] += 1
        if state["mtime"] >= 2:
            return _view({"state": "MERGED", "mergedAt": "2026-09-26T12:00:00Z",
                          "mergeCommit": {"oid": NEW}})
        return _view({"state": "OPEN", "mergedAt": None, "mergeCommit": None})

    mapping = {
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
    }
    if mergeable is not None:
        mapping["mergeable"] = mergeable
    if run_merge is not None:
        mapping["pr merge"] = run_merge
    make_script(monkeypatch, mapping)
    return state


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
        outcome = merge_exec(REPO, 16, repo_path=Path("."),
                             confirm=True, sleep=lambda s: None)
        assert outcome.get("ok") is True, outcome
        assert outcome["pr_state"] == "MERGED"
        assert outcome["land_sha"] == NEW
        assert seen and "rebase" in " ".join(seen[0])
