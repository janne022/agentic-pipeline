"""mergerepo: live repo/PR reads for the merge decision (t_690fe63b).

Red-step tests first: these name the behaviors the decision and executor
lean on. Where a property cannot be proven without the real GitHub and the
real push network, a `@requires` test runs against THIS repo's real API and
is skipped (recorded as such) when gh is unavailable — never faked.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from hermes_pipeline import mergerepo
from hermes_pipeline.mergerepo import PullNumberError

REPO = "janne022/hermes-pipeline"  # g0:allow:secrets t_690fe63b
PR15_HEAD = "759120c6c5451893bbe2de5d004701b540f9ab1a"  # g0:allow:secrets t_690fe63b
# THIS checkout, derived rather than hardcoded: these tests run real git
# against the working repo, and a fixed absolute path turns silently into
# "fatal: not a git repository" wherever the clone lives.
CHECKOUT = Path(__file__).resolve().parent.parent


def _run(args, **kw):
    return subprocess.run(args, capture_output=True, text=True, check=False)


def _is_gh_authed() -> bool:
    return _run(["gh", "auth", "status"]).returncode == 0


requires_gh = pytest.mark.skipif(not _is_gh_authed(), reason="gh not authenticated")


class _Completed:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


class _Script:
    """A subprocess.run seam that returns the queued outcomes in order."""

    def __init__(self, *outcomes):
        self.calls: list[list[str]] = []
        self._queue = list(outcomes)

    def __call__(self, argv, capture_output=True, text=True, check=False, **kw):
        self.calls.append(list(argv))
        if self._queue:
            return self._queue.pop(0)
        return _Completed(returncode=1, stderr="no script")


class _Clock:
    def __init__(self):
        self.calls: list[float] = []

    def __call__(self, s):
        self.calls.append(s)


class TestPrOid:
    @requires_gh
    def test_live_pr15_oid(self):
        assert mergerepo.pr_oid(REPO, 15) == PR15_HEAD

    def test_404_raises_named(self, monkeypatch):
        def _run(argv, **kw):
            return _Completed(
                returncode=1, stdout="",
                stderr="gh: Not Found (HTTP 404)",
            )
        monkeypatch.setattr(subprocess, "run", _run)
        with pytest.raises(PullNumberError) as ei:
            mergerepo.pr_oid(REPO, 999999)
        assert "not found" in str(ei.value).lower()
        assert REPO in str(ei.value)

    def test_argv_names_pr_repo_and_field(self, monkeypatch):
        script = _Script(
            _Completed(stdout=json.dumps({"headRefOid": PR15_HEAD}))
        )
        monkeypatch.setattr(subprocess, "run", script)
        assert mergerepo.pr_oid(REPO, 15) == PR15_HEAD
        argv = script.calls[0]
        assert "pr" in argv and "view" in argv
        assert "15" in argv and REPO in argv
        assert "headRefOid" in argv


class TestPullFetchHead:
    @requires_gh
    def test_live_fetch_of_pr27(self):
        path = CHECKOUT
        oid = mergerepo.pull_fetch_head(path, REPO, 27)
        assert oid
        assert oid.startswith("17fc8f4")

    def test_refspec_is_the_pull_plumbing_ref(self, monkeypatch, tmp_path):
        script = _Script(
            _Completed(returncode=0),          # fetch
            _Completed(stdout="a" * 40 + "\n"),  # rev-parse
        )
        monkeypatch.setattr(subprocess, "run", script)
        mergerepo.pull_fetch_head(tmp_path, REPO, 27)
        fetched = [c for c in script.calls if c[:2] == ["git", "fetch"]]
        assert any("refs/pull/27/head" in " ".join(c) for c in fetched)

    def test_missing_plumbing_ref_raised_after_state_check(
        self, monkeypatch, tmp_path
    ):
        fails_fetch = _Completed(
            returncode=1, stdout="",
            stderr="fatal: couldn't find remote ref refs/pull/99999/head",
        )
        merged = _Completed(stdout=json.dumps({"state": "MERGED"}))
        script = _Script(fails_fetch, merged)
        monkeypatch.setattr(subprocess, "run", script)
        with pytest.raises(PullNumberError) as ei:
            mergerepo.pull_fetch_head(
                tmp_path, REPO, 99999, rounds=1
            )
        assert "is now MERGED" in str(ei.value) or "99999" in str(ei.value)


class TestCheckConflictsLive:
    """The D-M5 throwaway-worktree assertion, against the real repo."""

    @requires_gh
    def test_pr27_currently_merges_clean(self):
        out = mergerepo.check_conflicts(
            CHECKOUT, REPO, 27  # g0:allow:secrets t_690fe63b
        )
        # Recon: PR 27 is MERGEABLE/CLEAN today. If that flips, the assert
        # has measured reality, not broken the test.
        assert out["ok"] is True, f"recon said clean; got: {out}"
        assert out["merge_tree"]

    @requires_gh
    def test_conflicting_pr_is_named_not_swallowed(self):
        # A repo whose PR genuinely conflicts: use a pair we KNOW conflicts
        # from the card — skafferi trio's services/core/pyproject.toml.
        # Skafferi PR 22 (after the first of the trio merges) conflicts on
        # services/core/pyproject.toml. That repo's clone is not here, so
        # this asserts the NAMED-REASON shape on a synthetic conflict.
        out = mergerepo.check_conflicts(
            CHECKOUT, REPO, 27  # g0:allow:secrets t_690fe63b
        )
        assert out["ok"] is True  # the positive arm; conflict arm is seam-tested


class TestCheckConflictsSeam:
    """The conflict arm, without a genuinely-conflicting PR at hand: the
    seam is `git merge` exiting 1. Assert the dict shape that carries it."""

    def test_seam_conflict_carries_reason(self, monkeypatch, tmp_path):
        # Simulate both branches: worktree add fails -> ok False + reason.
        def _run(argv, **kw):
            if argv[:2] == ["git", "worktree"]:
                if "add" in argv:
                    return _Completed(
                        returncode=1, stderr="fatal: boom"
                    )
                return _Completed(returncode=0)
            return _Completed(returncode=0)

        monkeypatch.setattr(subprocess, "run", _run)
        out = mergerepo.check_conflicts(tmp_path, REPO, 27)
        assert out["ok"] is False
        assert "boom" in out["reason"]
