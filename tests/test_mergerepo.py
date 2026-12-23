"""mergerepo: live repo/PR reads for the merge decision (t_690fe63b).

Red-step tests first: these name the behaviors the decision and executor
lean on. Where a property cannot be proven without the real GitHub and the
real push network, a `@requires` test runs against THIS repo's real API and
is skipped (recorded as such) when gh is unavailable — never faked.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import gh_run, mergerepo
from agentic_pipeline.mergerepo import PullNumberError

REPO = "janne022/agentic-pipeline"  # g0:allow:secrets t_690fe63b
# A full 40-hex commit, used as the sample answer the mocked seam test below
# hands to `pr_oid`. It is PR 15's head as MEASURED on 2026-09-30 (759120c6…;
# PR 27's was 17fc8f46…) — recorded, never asserted: a PR's headRefOid moves on
# every push, so a pin goes red on the next rebase or force-push, and the two
# `@requires_gh` tests below skip wherever `gh auth status` is non-zero (CI),
# so the flip is invisible to the gate and only breaks whoever holds gh auth.
# They assert the SHAPE a real read must return instead; re-measure the
# recorded values with
# `gh pr view <n> --repo janne022/agentic-pipeline --json headRefOid`.
SAMPLE_SHA = "759120c6c5451893bbe2de5d004701b540f9ab1a"  # g0:allow:secrets t_690fe63b
FULL_SHA = re.compile(r"[0-9a-f]{40}")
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
        # Real `gh pr view 15 --json headRefOid`. The shape, not a pin: a
        # force-push of PR 15's branch moves its head to another 40-hex commit.
        oid = mergerepo.pr_oid(REPO, 15)
        assert FULL_SHA.fullmatch(oid), oid

    def test_404_raises_named(self, monkeypatch):
        def _run(argv, **kw):
            return _Completed(
                returncode=1, stdout="",
                stderr="gh: Not Found (HTTP 404)",
            )
        monkeypatch.setattr(subprocess, "run", _run)
        monkeypatch.setattr(gh_run, "run", _run)
        with pytest.raises(PullNumberError) as ei:
            mergerepo.pr_oid(REPO, 999999)
        assert "not found" in str(ei.value).lower()
        assert REPO in str(ei.value)

    def test_argv_names_pr_repo_and_field(self, monkeypatch):
        script = _Script(
            _Completed(stdout=json.dumps({"headRefOid": SAMPLE_SHA}))
        )
        monkeypatch.setattr(subprocess, "run", script)
        monkeypatch.setattr(gh_run, "run", script)
        assert mergerepo.pr_oid(REPO, 15) == SAMPLE_SHA
        argv = script.calls[0]
        assert "pr" in argv and "view" in argv
        assert "15" in argv and REPO in argv
        assert "headRefOid" in argv


class TestPullFetchHead:
    @requires_gh
    def test_live_fetch_of_pr27(self):
        # Real `git fetch origin refs/pull/27/head` in THIS checkout. The
        # shape, not a pin: PR 27's head moves the day it is rebased — the
        # same pin t_d1faabfe had to drop from the conflicts test.
        oid = mergerepo.pull_fetch_head(CHECKOUT, REPO, 27)
        assert FULL_SHA.fullmatch(oid), oid

    def test_refspec_is_the_pull_plumbing_ref(self, monkeypatch, tmp_path):
        script = _Script(
            _Completed(returncode=0),          # fetch
            _Completed(stdout="a" * 40 + "\n"),  # rev-parse
        )
        monkeypatch.setattr(subprocess, "run", script)
        monkeypatch.setattr(gh_run, "run", script)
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
        monkeypatch.setattr(gh_run, "run", script)
        with pytest.raises(PullNumberError) as ei:
            mergerepo.pull_fetch_head(
                tmp_path, REPO, 99999, rounds=1
            )
        assert "is now MERGED" in str(ei.value) or "99999" in str(ei.value)


# --- PR 27's conflicts recon, RECORDED (card t_d1faabfe) ---------------------
#
# `TestCheckConflictsLive` used to assert PR 27 was MERGEABLE/CLEAN *today*:
# it shelled out to `gh` and hard-coded today's answer. A PR's mergeable state
# is mutable — a rebase or a merge moves it — so the suite went red for every
# developer the moment it moved (measured: PR 27 now conflicts on
# plugins/pipeline-guard/) while CI stayed green (`@requires_gh` skips without
# gh auth). The live read is gone; the measurement it made is recorded here.
# Re-recording after a flip is a data edit, not a code change: call
# `mergerepo.check_conflicts(<this checkout>, REPO, 27)` and paste the returned
# dict under "observed". The conflict arm itself is asserted deterministically
# on the seam below, never against live GitHub.
RECON = json.loads(
    (Path(__file__).parent / "fixtures" / "pr27_conflicts_recon.json")
    .read_text(encoding="utf-8")
)


class TestCheckConflictsRecordedRecon:
    """The PR-27 measurement, recorded — never asserted against live GitHub."""

    def test_records_a_shape_check_conflicts_can_produce(self):
        assert RECON["pr"] == 27
        observed = RECON["observed"]
        assert isinstance(observed["ok"], bool)
        if observed["ok"]:
            # A clean recon carries the merge tree it measured.
            assert observed["merge_tree"]
        else:
            # A conflicted recon carries the named reason the seam below
            # asserts `check_conflicts` emits.
            assert observed["reason"].startswith("test merge conflicts:")


class TestCheckConflictsSeam:
    """Both arms, without the network: `check_conflicts`'s seam is the
    worktree plumbing and `git merge`'s exit code. Assert the dict shape each
    arm carries, so the coverage does not hinge on some PR's state today."""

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
        monkeypatch.setattr(gh_run, "run", _run)
        out = mergerepo.check_conflicts(tmp_path, REPO, 27)
        assert out["ok"] is False
        assert "boom" in out["reason"]

    def test_seam_clean_merge_records_the_tree(self, monkeypatch, tmp_path):
        # `git merge` exits 0 -> ok True with the merged HEAD as the tree.
        def _run(argv, **kw):
            if argv[:2] == ["git", "rev-parse"]:
                return _Completed(stdout="c" * 40 + "\n")
            return _Completed(returncode=0)

        monkeypatch.setattr(subprocess, "run", _run)
        monkeypatch.setattr(gh_run, "run", _run)
        out = mergerepo.check_conflicts(tmp_path, REPO, 27, workdir_root=tmp_path)
        assert out["ok"] is True
        assert out["merge_tree"] == "c" * 40

    def test_seam_merge_conflict_names_the_conflict(self, monkeypatch, tmp_path):
        # `git merge` exits 1 with a real conflict marker -> ok False and the
        # reason names it; never a silent ok.
        def _run(argv, **kw):
            if argv[:2] == ["git", "merge"] and "--abort" not in argv:
                return _Completed(
                    returncode=1,
                    stdout="Auto-merging README.md\n",
                    stderr="CONFLICT (content): Merge conflict in a.py\n",
                )
            if argv[:2] == ["git", "rev-parse"]:
                return _Completed(stdout="d" * 40 + "\n")
            return _Completed(returncode=0)

        monkeypatch.setattr(subprocess, "run", _run)
        monkeypatch.setattr(gh_run, "run", _run)
        out = mergerepo.check_conflicts(tmp_path, REPO, 27, workdir_root=tmp_path)
        assert out["ok"] is False
        assert out["reason"].startswith("test merge conflicts:")
        assert "CONFLICT (content)" in out["reason"]
