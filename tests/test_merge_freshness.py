"""Round-2 defects the reviewer reproduced on PR #34 (t_690fe63b).

Three root causes, each with a test that is red against the reviewed head
and green after the fix:

1. **D-M5 asserted against a STALE base.** `check_conflicts()` built its
   worktree at `origin/<base>` out of the LOCAL repo and never fetched, so
   after a previous merge landed it reported `ok: True` for a merge that
   actually conflicts — exactly the case D-M5 exists for. The same
   stale-ref root cause sat in `_run_ladder_in_worktree`, which runs the
   ladder against `origin/<base>`: the base is the whole point of D-M1(d),
   and it was a remembered base rather than a read one. Both fetch the base
   first, and a base that cannot be fetched is a named refusal, never an
   optimistic default.

2. **The ladder verdict trusted the exit code and ignored the gate rows it
   read.** `_check_ladder` returned `met=True` for "exit 0 + a FAIL row"
   and for "exit 0 + artifact missing" — the reachable arm. Both invert
   the rule this PR already applies to `enforcement_diff_paths` and
   `_pr_changed_paths`: an unreadable source is not green.

3. **`_run_ladder_in_worktree` leaked a registered worktree per call** —
   `worktree = None` was never reassigned, so the `finally` cleanup was
   dead code. This is the hot path: `merge_exec` calls `decide()` twice
   per merge and the follow-up card drains 9 PRs through it.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from merge_evidence_fixtures import api_payload

from agentic_pipeline import gh_run, mergerepo, mergedecide

REPO = "janne022/agentic-pipeline"  # g0:allow:secrets t_690fe63b


class _Res:
    def __init__(self, returncode=0, stdout="", stderr=""):
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr


# --------------------------------------------------------------------------
# 1. the base is read, not remembered
# --------------------------------------------------------------------------

def _git_seam(*, fetch_rc=0, add_rc=0, add_stdout="", merge_rc=0):
    """A `_git(repo_path, *args)` seam recording every subcommand it sees."""
    seen: list[list[str]] = []

    def _git(repo, *args):
        seen.append(list(args))
        if "worktree" in args and "add" in args:
            return _Res(add_rc, add_stdout)
        if args and args[0] == "fetch":
            return _Res(fetch_rc)
        if args and args[0] == "merge":
            return _Res(merge_rc, "", "" if merge_rc == 0 else "CONFLICT")
        return _Res(0, "a" * 40 + "\n")
    return seen, _git


def test_check_conflicts_fetches_the_base_before_asserting(monkeypatch,
                                                            tmp_path):
    """The D-M5 assertion must merge onto the CURRENT base. Only a fetch
    can make that true: the previous merge moves the base, and a worktree
    built at the local `origin/main` asserts against a stale ref."""
    seen, git = _git_seam()
    monkeypatch.setattr(mergerepo, "_git", git)
    monkeypatch.setattr(mergerepo.shutil, "rmtree", lambda *a, **kw: None)
    mergerepo.check_conflicts(tmp_path, REPO, 27)
    fetches = [c for c in seen if c and c[0] == "fetch"]
    assert fetches, (
        f"no fetch in the D-M5 assertion: {seen} — a worktree built at "
        f"origin/main from local refs is the stale-base defect (reported "
        f"ok:True for a merge that in fact conflicts)"
    )
    assert any("main" in " ".join(c) for c in fetches), \
        f"the base branch is never fetched: {fetches}"


def test_check_conflicts_reports_a_failed_base_fetch_as_not_ok(monkeypatch,
                                                               tmp_path):
    """A base that cannot be fetched is a broken assertion, not a clean one."""
    seen, git = _git_seam(fetch_rc=1)
    monkeypatch.setattr(mergerepo, "_git", git)
    monkeypatch.setattr(mergerepo.shutil, "rmtree", lambda *a, **kw: None)
    out = mergerepo.check_conflicts(tmp_path, REPO, 27)
    assert out["ok"] is False
    assert "fetch" in out["reason"].lower()
    assert not [c for c in seen if "worktree" in c and "add" in c], \
        "a worktree was built on a base that was never read"


def test_ladder_worktree_fetches_the_base_it_is_asked_to_judge(monkeypatch,
                                                                tmp_path):
    """D-M1(d) is decided against `base...head`. `--base origin/main`
    resolves a LOCAL ref, so the ladder judged the diff against whatever
    `origin/main` this clone last happened to have."""
    wt = tmp_path / "wt-ladder"
    wt.mkdir()
    seen, git = _git_seam(add_stdout=f"worktree added at '{wt}'")
    monkeypatch.setattr(mergerepo, "_git", git)
    monkeypatch.setattr(mergerepo, "_run", git)
    monkeypatch.setattr(mergerepo.subprocess, "run", lambda *a, **kw: _Res(0))
    mergerepo._run_ladder_in_worktree(tmp_path, "a" * 40, "origin/main")
    fetches = [c for c in seen if c and c[0] == "fetch"]
    assert fetches, (
        f"the ladder ran without fetching the base it was told to judge: {seen}"
    )


def test_ladder_refuses_on_an_unreadable_base(monkeypatch, tmp_path):
    """A base that cannot be read is a refusal naming the fetch — the
    ladder must not fall back to a base this machine remembers."""
    seen, git = _git_seam(fetch_rc=1)
    monkeypatch.setattr(mergerepo, "_git", git)
    monkeypatch.setattr(mergerepo, "_run", git)
    monkeypatch.setattr(mergerepo.subprocess, "run", lambda *a, **kw: _Res(0))
    exit_code, checks = mergerepo._run_ladder_in_worktree(
        tmp_path, "a" * 40, "origin/main")
    assert exit_code != 0
    assert any("base" in c for _, c in checks), checks


# --------------------------------------------------------------------------
# 2. the ladder verdict reads the rows, not just the exit code
# --------------------------------------------------------------------------

class _StubLadder:
    def __init__(self, exit_code, checks):
        self.exit_code = exit_code
        self.checks = checks

    def __call__(self, repo_path, fetched, base):
        return self.exit_code, self.checks


HEAD = "5ea89e3" + "0" * 33
GOOD_BODY = "## Requirements\nx\n\n## Acceptance\ny"


def _seams(monkeypatch, ladder, review, body, repo_slug):
    """Every evidence seam green except the one under test.

    A local copy of test_mergedecide's seam builder: importing it from
    there made this file's result depend on whether that file was
    collected in the same session.
    """
    import json

    class _Res:
        def __init__(self, returncode=0, stdout="", stderr=""):
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def _view(payload):
        return _Res(stdout=json.dumps(api_payload(payload)))

    def run(argv, **kw):
        text = " ".join(str(a) for a in argv)
        for key, responder in {
            "baseRefName": lambda a: _view({"baseRefName": "main"}),
            "headRefOid": lambda a: _view({"headRefOid": HEAD}),
            "head_sha=": lambda a: _view({"workflow_runs": [
                {"name": "ci", "run_number": 3, "id": 700}]}),
            "/jobs": lambda a: _view({"jobs": [
                {"name": "unit", "status": "completed",
                 "conclusion": "success"}]}),
            "/comments": lambda a: _view(review),
            "author": lambda a: _view({"author": {"login": "janne022"}}),
            "mergeable": lambda a: _view({
                "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}),
            "--json body": lambda a: _view({"body": body}),
            # Exact-head commit statuses and check runs: none failing.
            "/statuses?": lambda a: _view([]),
            "/check-runs?": lambda a: _Res(stdout=json.dumps(
                [{"total_count": 0, "check_runs": []}])),
        }.items():
            if key in text:
                out = responder(argv)
                if isinstance(out, Exception):
                    raise out
                return out
        return _Res(returncode=1, stderr=f"unmatched: {text}")

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(gh_run, "run", run)
    monkeypatch.setattr(mergedecide.mergeauth, "required_checks_for_branch",
                        lambda repo, base: ["unit"])
    monkeypatch.setattr(mergedecide.mergeauth, "commit_statuses_for_sha",
                        lambda repo, sha: [])
    monkeypatch.setattr(mergedecide, "_run_ladder_in_worktree", ladder)
    monkeypatch.setattr(mergedecide, "_PULL_FETCH_HEAD",
                        lambda p, repo, number: HEAD)
    monkeypatch.setattr(mergedecide, "_OVERRIDE_REPO", repo_slug)
    monkeypatch.setattr(mergedecide.mergeprovenance, "trusted_review",
                        lambda repo, number, sha, comment: True)


def _decide_with_ladder(monkeypatch, exit_code, checks):
    """decide() with every condition green except the ladder, so the ladder
    is the only thing that can move the verdict."""
    _seams(
        monkeypatch,
        _StubLadder(exit_code, checks),
        [{"user": {"login": "qa-judge"},
          "body": f"APPROVE, 0 blocking; reviewed {HEAD}"}],
        GOOD_BODY,
        REPO,
    )
    return mergedecide.decide(REPO, 16, repo_path=Path("."),
                              sleep=lambda s: None)


def _ladder_condition(verdict):
    return [c for c in verdict.conditions if c.name == "d-ladder"][0]


def test_ladder_exit_zero_with_a_fail_row_is_not_met(monkeypatch):
    """`runner.py` keeps exit 0 and FAIL rows mutually exclusive today, so
    this arm is latent — but the decision reads a gate artifact it did not
    produce, and an artifact that says FAIL must never read as green."""
    verdict = _decide_with_ladder(monkeypatch, 0, [
        ("g0-laziness", "FAIL: GATE:g0:tests:1: unfinished-work-marker"),
        ("unit", "PASS"),
    ])
    cond = _ladder_condition(verdict)
    assert cond.met is False, (
        f"exit 0 overrode a FAIL row in the ladder's own record: {cond.evidence}"
    )
    assert verdict.decision != mergedecide.MERGEABLE


def test_ladder_missing_artifact_is_not_met(monkeypatch):
    """`exit 0 + artifact missing` is REACHABLE. An unreadable source is not
    a satisfied one — the rule `enforcement_diff_paths` already follows."""
    verdict = _decide_with_ladder(monkeypatch, 0, [
        ("artifact", "missing after exit 0"),
    ])
    cond = _ladder_condition(verdict)
    assert cond.met is False, (
        f"a missing ladder artifact read as green: {cond.evidence}"
    )
    assert verdict.decision != mergedecide.MERGEABLE


def test_ladder_unreadable_artifact_is_not_met(monkeypatch):
    verdict = _decide_with_ladder(monkeypatch, 0, [("artifact", "unreadable")])
    assert _ladder_condition(verdict).met is False


def test_ladder_green_is_still_met(monkeypatch):
    """The fix must not flip the honest green: exit 0 over real PASS rows."""
    verdict = _decide_with_ladder(monkeypatch, 0, [
        ("g0-laziness", "PASS"), ("unit", "PASS"),
    ])
    cond = _ladder_condition(verdict)
    assert cond.met is True, cond.evidence
    assert verdict.decision == mergedecide.MERGEABLE


# --------------------------------------------------------------------------
# 3. the worktree is removed, not leaked
# --------------------------------------------------------------------------

def test_ladder_worktree_is_removed_after_every_call(monkeypatch, tmp_path):
    """`worktree = None` was never reassigned, so the `finally` cleanup was
    dead code and every merge-decision leaked a registered worktree."""
    removes: list[list[str]] = []

    # `worktree add` is `_run(argv)`, not `_git(repo, *args)`. The ladder
    # uses the path it requested, so the seam creates it there.
    def fake_git(repo, *args, **kw):
        return _Res(0)

    def fake_run(argv, *a, **kw):
        # argv is [git, -C, repo, worktree, add, --detach, <path>, <sha>]
        if "worktree" in argv and "add" in argv:
            Path(argv[-2]).mkdir(parents=True, exist_ok=True)
        if "worktree" in argv and "remove" in argv:
            removes.append(list(argv))
        return _Res(0)

    monkeypatch.setattr(mergerepo, "_run", fake_run)
    monkeypatch.setattr(mergerepo, "_git", fake_git)
    monkeypatch.setattr(mergerepo.subprocess, "run", lambda *a, **kw: _Res(0))
    mergerepo._run_ladder_in_worktree(tmp_path, "a" * 40, "origin/main")
    assert [c for c in removes if "remove" in c], (
        f"the ladder worktree was never removed: {removes} — every "
        f"merge-decision leaks a registered worktree (measured 15 -> 17)"
    )
    removed = [str(c[-1]) for c in removes if "remove" in c]
    assert removed and not Path(removed[0]).exists(), (
        f"the ladder worktree leaked at {removed[0]}"
    )


def test_ladder_worktree_is_removed_when_gate_launch_fails(monkeypatch, tmp_path):
    removes: list[list[str]] = []

    def fake_git(repo, *args, **kw):
        return _Res(0)

    def fake_run(argv, *a, **kw):
        if "worktree" in argv and "add" in argv:
            Path(argv[-2]).mkdir(parents=True, exist_ok=True)
        if "worktree" in argv and "remove" in argv:
            removes.append(list(argv))
        return _Res(0)

    def fail_gate(*args, **kwargs):
        raise OSError("test gate could not start")

    monkeypatch.setattr(mergerepo, "_run", fake_run)
    monkeypatch.setattr(mergerepo, "_git", fake_git)
    monkeypatch.setattr(mergerepo.subprocess, "run", fail_gate)
    code, checks = mergerepo._run_ladder_in_worktree(tmp_path, "a" * 40)
    assert code != 0
    assert any("worktree" in call and "remove" in call for call in removes)
    removed = next(str(call[-1]) for call in removes if "remove" in call)
    assert not Path(removed).exists()
