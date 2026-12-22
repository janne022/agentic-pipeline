"""D-M2 and D-M5: the two pinned decisions the executor must enforce.

Red-step tests. D-M2: a diff touching `.github/workflows/**` or the
manifest `gates:` block needs @user's out-of-band approval, recorded as
`workflows_change_approved: true` — without it the verdict is not-mergeable,
never mergeable. D-M5: the conflict assertion runs from a throwaway
worktree before the merge, and a conflict refuses.

These are separate from test_mergedecide/test_mergeexec: those cover the
five D-M1 conditions and the recheck, these cover the two executor-side
decisions that the card pins by name.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from merge_evidence_fixtures import api_payload

from agentic_pipeline import gh_run
from agentic_pipeline import mergerepo, mergedecide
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


GOOD_JOB = [{"name": "unit", "status": "completed", "conclusion": "success"}]
UNIT_APP = 15368  # GitHub Actions app id bound to the required `unit` check
GOOD_BODY = "## Requirements\nx\n\n## Acceptance\ny"
REVIEW = [{"user": {"login": "qa-judge"}, "body": f"reviewed {HEAD}"}]


def _mergeable_script(monkeypatch, *, head=HEAD, review=REVIEW,
                      merge_calls=None, changed_paths=None):
    """The full D-M1-green evidence set, plus what the executor reads."""
    state = {"mtime": 0}

    def merge_commit(argv):
        state["mtime"] += 1
        if state["mtime"] >= 2:
            return _view({"state": "MERGED", "mergedAt": "2026-09-26T12:00:00Z",
                          "mergeCommit": {"oid": NEW}})
        return _view({"state": "OPEN", "mergedAt": None, "mergeCommit": None})

    paths = changed_paths if changed_paths is not None else [
        "src/agentic_pipeline/mergedecide.py"]

    def files(argv):
        return _Res(stdout=json.dumps(
            [[{"filename": p, "status": "modified"} for p in paths]]))

    def contents(argv):
        # Every path resolves unless the caller names it in the argv.
        return _view({"type": "file"})

    mapping = {
        "headRefOid": lambda a: _view({"headRefOid": head}),
        "baseRefName": lambda a: _view({"baseRefName": "main"}),
        # A correctly configured repo: one active ruleset requires `unit`
        # from the Actions app, and classic branch protection is absent
        # (404, protection disabled, and an admin-visible empty rule list).
        "rules/branches": lambda a: _view([{
            "ruleset_id": 23960963, "type": "required_status_checks",
            "parameters": {"required_status_checks": [
                {"context": "unit", "integration_id": UNIT_APP}]}}]),
        "required_status_checks": lambda a: _Res(returncode=1, stderr="HTTP 404"),
        f"repos/{REPO}/branches/main": lambda a: _Res(stdout=json.dumps({
            "name": "main", "protected": True, "protection": {"enabled": False}})),
        "branchProtectionRules": lambda a: _Res(stdout=json.dumps({"data": {"repository": {  # g0:allow:secrets #132 public GraphQL fields
            "viewerPermission": "ADMIN", "branchProtectionRules": {  # g0:allow:secrets #132 public GraphQL fields
                "totalCount": 0, "nodes": [], "pageInfo": {"hasNextPage": False}}}}})),
        "/statuses?": lambda a: _view([]),
        "/check-runs?": lambda a: _Res(stdout=json.dumps([{"total_count": 1, "check_runs": [{
            "id": 900, "name": "unit", "head_sha": head, "status": "completed",
            "conclusion": "success", "app": {"id": UNIT_APP}}]}])),
        "head_sha=": lambda a: _view({"workflow_runs": [
            {"name": "ci", "run_number": 3, "id": 700,
             "status": "completed", "conclusion": "success"}]}),
        "/jobs": lambda a: _view({"jobs": GOOD_JOB}),
        "/comments": lambda a: _view(review),
        "author": lambda a: _view({"author": {"login": "janne022"}}),
        "mergeable": lambda a: _view({
            "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}),
        "--json body": lambda a: _view({"body": GOOD_BODY}),
        "mergeCommit": merge_commit,
        "/files": files,
        f"repos/{REPO}/pulls/": lambda a: _view({"changed_files": len(paths)}),
        "/contents/": contents,
    }
    if merge_calls is not None:
        mapping["pr merge"] = merge_calls
    make_script(monkeypatch, mapping)
    monkeypatch.setattr(mergedecide.mergeauth, "required_checks_for_branch",
                        lambda repo, base: ["unit"])
    monkeypatch.setattr(mergedecide.mergeauth, "commit_statuses_for_sha",
                        lambda repo, sha: [])
    monkeypatch.setattr(mergedecide, "_check_review",
                        lambda *a, **kw: mergedecide.Condition(
                            "b-review-comment", True, "approved review fixture"))
    return state


def _stub_ladder(monkeypatch, checks=(("unit", "PASS"),), exit_code=0):
    monkeypatch.setattr(mergedecide, "_run_ladder_in_worktree",
                        lambda p, f, b: (exit_code, list(checks)))
    monkeypatch.setattr(mergedecide, "_PULL_FETCH_HEAD",
                        lambda p, repo, number: HEAD)
    monkeypatch.setattr(mergedecide, "_OVERRIDE_REPO", REPO)


class TestD_M2WorkflowsApproval:
    """D-M2: workflows/ or the manifest gates block needs @user's approval."""

    def test_workflow_diff_without_approval_is_not_mergeable(self, monkeypatch):
        # The rule reads the PR's changed FILES, not a card-supplied claim.
        out = mergedecide.enforcement_diff_paths(
            REPO, 16, [".github/workflows/ci.yml"])
        assert out["workflow_or_gates"] is True
        assert ".github/workflows/ci.yml" in out["paths"]

    def test_plain_source_diff_needs_no_approval(self, monkeypatch):
        out = mergedecide.enforcement_diff_paths(
            REPO, 16, ["src/agentic_pipeline/mergedecide.py"])
        assert out["workflow_or_gates"] is False

    def test_unreadable_file_list_is_blocked_not_clean(self, monkeypatch):
        make_script(monkeypatch, {})
        out = mergedecide.enforcement_diff_paths(REPO, 16, None)
        assert out["readable"] is False

    def test_exec_refuses_an_unapproved_workflow_merge(self, monkeypatch):
        seen = []
        _mergeable_script(monkeypatch, merge_calls=lambda a, **kw: (
            seen.append(list(a)), _Res(returncode=0))[1],
            changed_paths=[".github/workflows/pipeline.yml"])
        _stub_ladder(monkeypatch)
        outcome = merge_exec(REPO, 16, repo_path=Path("."),
                             confirm=True, sleep=lambda s: None)
        assert outcome.get("ok") is False
        assert "D-M2" in outcome.get("refused", "")
        assert "workflows_change_approved" in outcome.get("refused", "")  # g0:allow:secrets t_690fe63b
        assert not seen, "an unapproved workflows merge was attempted"

    def test_exec_proceeds_when_approved(self, monkeypatch):
        seen = []
        _mergeable_script(monkeypatch, merge_calls=lambda a, **kw: (
            seen.append(list(a)), _Res(returncode=0))[1],
            changed_paths=[".github/workflows/pipeline.yml"])
        _stub_ladder(monkeypatch)
        # D-M5's real worktree merge is exercised in TestD_M5; here the
        # only question is whether approval lets the merge proceed.
        monkeypatch.setattr(mergedecide, "check_conflicts",
                            lambda *a, **kw: {"ok": True, "merge_tree": HEAD})
        outcome = merge_exec(REPO, 16, repo_path=Path("."),
                             confirm=True, workflows_change_approved=True,
                             sleep=lambda s: None)
        assert outcome.get("ok") is True, outcome
        assert seen


class TestD_M5ConflictAssertion:
    """D-M5: assert the merge from a throwaway worktree, do not assume."""

    def test_exec_refuses_when_the_worktree_merge_conflicts(
            self, monkeypatch):
        seen = []
        _mergeable_script(monkeypatch, merge_calls=lambda a, **kw: (
            seen.append(list(a)), _Res(returncode=0))[1])
        _stub_ladder(monkeypatch)
        monkeypatch.setattr(mergedecide, "check_conflicts",
                            lambda *a, **kw: {
                                "ok": False,
                                "reason": "test merge conflicts: services/core/pyproject.toml"})
        outcome = merge_exec(REPO, 16, repo_path=Path("."),
                             confirm=True, sleep=lambda s: None)
        assert outcome.get("ok") is False
        assert "conflict" in outcome.get("refused", "").lower()
        assert not seen, "a conflicting merge was attempted"

    def test_exec_runs_the_assertion_before_merging(self, monkeypatch):
        order = []
        _mergeable_script(monkeypatch, merge_calls=lambda a, **kw: (
            order.append("merge"), _Res(returncode=0))[1])
        _stub_ladder(monkeypatch)

        def conflicts(*a, **kw):
            order.append("conflicts")
            return {"ok": True, "merge_tree": HEAD}
        monkeypatch.setattr(mergedecide, "check_conflicts", conflicts)
        outcome = merge_exec(REPO, 16, repo_path=Path("."),
                             confirm=True, sleep=lambda s: None)
        assert outcome.get("ok") is True, outcome
        assert order == ["conflicts", "merge"], order
