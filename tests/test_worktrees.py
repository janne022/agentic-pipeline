"""Tests for `apipe worktrees` against real temporary git repositories."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import worktrees as wt
from agentic_pipeline.cli import main as apipe_main


def git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
        cwd=str(cwd), capture_output=True, text=True, check=True,
    ).stdout.strip()


def commit(cwd, name):
    (Path(cwd) / name).write_text(name, encoding="utf-8")
    git(cwd, "add", name)
    git(cwd, "commit", "-m", name)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.setattr(wt, "_gh_pr", lambda branch, cwd: None)
    origin = tmp_path / "origin.git"
    subprocess.run(["git", "init", "--bare", "-b", "main", str(origin)], check=True, capture_output=True)
    main = tmp_path / "main"
    subprocess.run(["git", "clone", str(origin), str(main)], check=True, capture_output=True)
    git(main, "checkout", "-B", "main")
    commit(main, "base.txt")
    git(main, "push", "origin", "main")
    monkeypatch.chdir(tmp_path)
    return main


def add_wt(main, name, *, merged=False):
    path = main.parent / "wts" / name
    git(main, "worktree", "add", str(path), "-b", name, "origin/main")
    commit(path, f"{name}.txt")
    if merged:
        # A merge commit, as GitHub PR merges make: the branch head is then an
        # ancestor of origin/main but not its tip (#323).
        git(main, "merge", "--no-ff", "-m", f"merge {name}", name)
        git(main, "push", "origin", "main")
    return path


def status_of(report):
    return {Path(i["path"]).name: i["status"] for i in report["worktrees"]}


def test_classification(repo):
    add_wt(repo, "merged-one", merged=True)
    add_wt(repo, "active-one")
    dirty = add_wt(repo, "dirty-merged", merged=True)
    (dirty / "scratch.txt").write_text("x", encoding="utf-8")
    gone = add_wt(repo, "gone-one")
    import shutil
    shutil.rmtree(gone)
    report = wt.collect(repo, "main")
    assert status_of(report) == {
        "merged-one": "merged", "active-one": "active",
        "dirty-merged": "dirty", "gone-one": "prunable",
    }
    assert "removed 0" in wt.summary_line(report)


def test_gh_merged_and_failure_is_unknown(repo, monkeypatch):
    add_wt(repo, "squashed")
    # A squash merge: the PR head is not an ancestor of the base, only gh knows.
    monkeypatch.setattr(wt, "_gh_pr", lambda b, c: ("MERGED", "0" * 40))
    assert status_of(wt.collect(repo, "main", fetch=False))["squashed"] == "merged"
    monkeypatch.setattr(wt, "_gh_pr", lambda b, c: None)
    assert status_of(wt.collect(repo, "main", fetch=False))["squashed"] == "active"


def test_fresh_branch_at_base_tip_is_kept(repo):
    # #326 / #323: a new, clean branch created at the origin/main tip has no
    # work yet, but its head is trivially an ancestor of origin/main. With no
    # MERGED PR it has no commits yet, and --prune must keep it and its branch.
    fresh = repo.parent / "wts" / "fresh-one"
    git(repo, "worktree", "add", str(fresh), "-b", "fresh-one", "origin/main")
    report = wt.collect(repo, "main", fetch=False)
    assert status_of(report)["fresh-one"] == "no commits yet"
    wt.prune(report)
    assert fresh.exists()
    assert "fresh-one" in git(repo, "branch", "--list").split()


def test_branch_at_base_tip_with_merged_pr_is_merged(repo, monkeypatch):
    fresh = repo.parent / "wts" / "ff-one"
    git(repo, "worktree", "add", str(fresh), "-b", "ff-one", "origin/main")
    head = git(fresh, "rev-parse", "HEAD")
    monkeypatch.setattr(wt, "_gh_pr", lambda b, c: ("MERGED", head))
    assert status_of(wt.collect(repo, "main", fetch=False))["ff-one"] == "merged"


def fresh_wt(main, name, start="origin/main"):
    path = main.parent / "wts" / name
    git(main, "worktree", "add", str(path), "-b", name, start)
    return path


def advance_base(main, name="later"):
    commit(main, f"{name}.txt")
    git(main, "push", "origin", "main")


def assert_kept_without_commits(main, path):
    report = wt.collect(main, "main")
    assert status_of(report)[path.name] == "no commits yet"
    wt.prune(report)
    assert path.exists()
    assert path.name in git(main, "branch", "--list").split()
    note = next(i["note"] for i in report["worktrees"] if Path(i["path"]).name == path.name)
    assert "no commit made on this branch" in note


def assert_removed(main, path):
    report = wt.collect(main, "main")
    assert status_of(report)[path.name] == "merged"
    wt.prune(report)
    assert not path.exists()


def test_fresh_branch_is_kept_after_the_base_moved_on(repo):
    path = fresh_wt(repo, "fresh")
    advance_base(repo)
    assert_kept_without_commits(repo, path)


def test_cli_listing_names_no_commits_yet(repo, capsys):
    fresh_wt(repo, "fresh")
    advance_base(repo)
    assert apipe_main(["worktrees", "--repo", str(repo), "--prune"]) == 0
    out = capsys.readouterr().out
    line = next(x for x in out.splitlines() if x.startswith("no commits yet "))
    assert "fresh" in line and "no commit made on this branch" in line
    assert "1 no commits yet; removed 0" in out


@pytest.mark.parametrize("update", [
    ("merge", "--ff-only", "origin/main"),
    ("rebase", "origin/main"),
    ("reset", "--hard", "origin/main"),
])
def test_fresh_branch_that_only_caught_up_is_kept(repo, update):
    path = fresh_wt(repo, "caught-up")
    advance_base(repo)
    git(path, *update)
    advance_base(repo, "even-later")
    assert_kept_without_commits(repo, path)


def test_branch_started_at_a_merged_side_commit_is_kept(repo):
    add_wt(repo, "done", merged=True)
    path = fresh_wt(repo, "follow-up", "done")
    advance_base(repo)
    report = wt.collect(repo, "main")
    assert status_of(report)["follow-up"] == "no commits yet"


def test_restarted_branch_name_forgets_its_old_commits(repo):
    old = add_wt(repo, "reused", merged=True)
    git(repo, "worktree", "remove", str(old))
    path = repo.parent / "wts" / "reused"
    git(repo, "worktree", "add", str(path), "-B", "reused", "origin/main")
    advance_base(repo)
    assert_kept_without_commits(repo, path)


@pytest.mark.parametrize("base_moves_on", [False, True])
def test_fast_forward_merged_branch_is_removed(repo, base_moves_on):
    path = add_wt(repo, "ff-merged")
    git(repo, "merge", "--ff-only", "ff-merged")
    git(repo, "push", "origin", "main")
    if base_moves_on:
        advance_base(repo)
    assert_removed(repo, path)


def test_rebased_then_fast_forward_merged_branch_is_removed(repo):
    path = add_wt(repo, "rebased")
    advance_base(repo)
    git(path, "rebase", "origin/main")
    git(repo, "merge", "--ff-only", "rebased")
    git(repo, "push", "origin", "main")
    assert_removed(repo, path)


def merged_without_local_commits(repo, name):
    """A branch whose commits were made elsewhere, then merged into the base."""
    git(repo, "checkout", "-b", "elsewhere")
    commit(repo, f"{name}.txt")
    git(repo, "checkout", "main")
    git(repo, "merge", "--no-ff", "-m", "merge elsewhere", "elsewhere")
    git(repo, "push", "origin", "main")
    return fresh_wt(repo, name, "elsewhere")


def test_merged_branch_without_local_commits_needs_the_pr_head(repo, monkeypatch):
    path = merged_without_local_commits(repo, "checked-out")
    head = git(path, "rev-parse", "HEAD")
    assert status_of(wt.collect(repo, "main"))["checked-out"] == "no commits yet"
    # A MERGED PR of the same branch name with another head proves nothing.
    monkeypatch.setattr(wt, "_gh_pr", lambda b, c: ("MERGED", "0" * 40))
    assert_kept_without_commits(repo, path)
    monkeypatch.setattr(wt, "_gh_pr", lambda b, c: ("OPEN", head))
    assert_kept_without_commits(repo, path)
    monkeypatch.setattr(wt, "_gh_pr", lambda b, c: ("MERGED", head))
    assert_removed(repo, path)


def test_without_a_reflog_a_fast_forward_is_kept(repo):
    git(repo, "config", "core.logAllRefUpdates", "false")
    path = add_wt(repo, "unlogged")
    git(repo, "merge", "--ff-only", "unlogged")
    git(repo, "push", "origin", "main")
    assert_kept_without_commits(repo, path)


@pytest.mark.parametrize("dirty", [False, True])
def test_fresh_locked_or_dirty_worktree_is_kept(repo, dirty):
    path = fresh_wt(repo, "guarded")
    if dirty:
        (path / "x.txt").write_text("x", encoding="utf-8")
    git(repo, "worktree", "lock", str(path))
    advance_base(repo)
    report = wt.collect(repo, "main")
    assert status_of(report)["guarded"] == ("dirty" if dirty else "no commits yet")
    wt.prune(report)
    assert path.exists()


@pytest.mark.parametrize("base_moves_on", [False, True])
def test_detached_worktree_classification_is_unchanged(repo, base_moves_on):
    path = repo.parent / "wts" / "detached"
    git(repo, "worktree", "add", "--detach", str(path), "origin/main")
    if base_moves_on:
        advance_base(repo)
    expected = "merged" if base_moves_on else "active"
    assert status_of(wt.collect(repo, "main"))["detached"] == expected


def test_cli_parser_capabilities_line_is_unchanged():
    # #326 / #323: the worktrees PR left a stray whitespace change on this line.
    src = (Path(__file__).resolve().parents[1] / "src" / "agentic_pipeline" / "cli.py").read_text(
        encoding="utf-8")
    assert 'sub.add_parser("capabilities", help=' in src


def test_prune_removes_only_merged_and_prunable(repo):
    m = add_wt(repo, "merged-one", merged=True)
    a = add_wt(repo, "active-one")
    d = add_wt(repo, "dirty-one", merged=True)
    (d / "x.txt").write_text("x", encoding="utf-8")
    p = add_wt(repo, "gone-one")
    import shutil
    shutil.rmtree(p)
    report = wt.collect(repo, "main")
    wt.prune(report)
    assert not m.exists() and a.exists() and d.exists()
    assert "removed 2" in wt.summary_line(report)
    branches = git(repo, "branch", "--list").split()
    assert "merged-one" not in branches and "active-one" in branches and "dirty-one" in branches
    assert repo.exists()


def test_cwd_worktree_is_kept(repo, monkeypatch):
    m = add_wt(repo, "merged-one", merged=True)
    monkeypatch.chdir(m)
    report = wt.collect(Path("."), "main")
    assert wt.resolve_main(Path(".")) == repo.resolve() or wt.resolve_main(Path(".")) == repo
    wt.prune(report)
    assert m.exists()
    assert report["worktrees"][0]["removed"] is False
    assert "current working directory" in report["worktrees"][0]["note"]


def test_branch_delete_refusal_is_reported(repo, monkeypatch):
    add_wt(repo, "merged-one", merged=True)
    report = wt.collect(repo, "main")
    real = wt._git

    def fake(args, cwd):
        if args[:2] == ["branch", "-d"]:
            return subprocess.CompletedProcess(args, 1, "", "not fully merged")
        return real(args, cwd)

    monkeypatch.setattr(wt, "_git", fake)
    wt.prune(report)
    item = report["worktrees"][0]
    assert item["removed"] is True
    assert "branch kept" in item["note"]


def test_nested_worktree_warning(repo):
    outer = add_wt(repo, "outer")
    inner = outer / "inner"
    git(repo, "worktree", "add", str(inner), "-b", "inner", "origin/main")
    report = wt.collect(repo, "main")
    assert any("inner" in w and "outer" in w for w in report["warnings"])


def test_cli_json_shape(repo, capsys):
    add_wt(repo, "active-one")
    rc = apipe_main(["worktrees", "--repo", str(repo), "--json"])
    assert rc == 0
    data = json.loads(capsys.readouterr().out)
    assert set(data) >= {"main", "base", "worktrees", "warnings", "summary"}
    assert set(data["worktrees"][0]) == {"path", "branch", "head", "status", "removed", "note"}
    assert data["summary"].startswith("1 worktrees: 1 active")


def test_not_a_repo_is_config_error(tmp_path, capsys):
    assert apipe_main(["worktrees", "--repo", str(tmp_path), "--no-fetch"]) == 2


@pytest.mark.parametrize("make", [
    ("cherry-pick", "picked"),
    ("merge", "--no-ff", "-m", "merge on branch", "picked"),
])
def test_cherry_pick_or_merge_commit_counts_as_own_work(repo, make):
    git(repo, "checkout", "-b", "picked")
    commit(repo, "picked.txt")
    git(repo, "checkout", "main")
    path = fresh_wt(repo, "own-work")
    advance_base(repo)
    git(path, "reset", "--hard", "origin/main")
    git(path, *make)
    git(repo, "merge", "--ff-only", "own-work")
    git(repo, "push", "origin", "main")
    assert_removed(repo, path)


@pytest.mark.parametrize("returncode,stdout,expected", [
    (0, '{"state": "MERGED", "headRefOid": "abc"}', ("MERGED", "abc")),
    (1, "", None),
    (0, "not json", None),
    (0, "[]", None),
])
def test_gh_pr_reads_state_and_head_or_nothing(tmp_path, monkeypatch, returncode, stdout, expected):
    monkeypatch.setattr(wt.shutil, "which", lambda name: name)
    monkeypatch.setattr(wt.subprocess, "run",
                        lambda args, **kw: subprocess.CompletedProcess(args, returncode, stdout, ""))
    assert wt._gh_pr("some-branch", tmp_path) == expected
