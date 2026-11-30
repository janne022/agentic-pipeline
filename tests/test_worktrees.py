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
    monkeypatch.setattr(wt, "_gh_pr_state", lambda branch, cwd: None)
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
    monkeypatch.setattr(wt, "_gh_pr_state", lambda b, c: "MERGED")
    assert status_of(wt.collect(repo, "main", fetch=False))["squashed"] == "merged"
    monkeypatch.setattr(wt, "_gh_pr_state", lambda b, c: None)
    assert status_of(wt.collect(repo, "main", fetch=False))["squashed"] == "active"


def test_fresh_branch_at_base_tip_is_active_and_kept(repo):
    # #326 / #323: a new, clean branch created at the origin/main tip has no
    # work yet, but its head is trivially an ancestor of origin/main. With no
    # MERGED PR it is active, and --prune must keep the worktree and branch.
    fresh = repo.parent / "wts" / "fresh-one"
    git(repo, "worktree", "add", str(fresh), "-b", "fresh-one", "origin/main")
    report = wt.collect(repo, "main", fetch=False)
    assert status_of(report)["fresh-one"] == "active"
    wt.prune(report)
    assert fresh.exists()
    assert "fresh-one" in git(repo, "branch", "--list").split()


def test_branch_at_base_tip_with_merged_pr_is_merged(repo, monkeypatch):
    fresh = repo.parent / "wts" / "ff-one"
    git(repo, "worktree", "add", str(fresh), "-b", "ff-one", "origin/main")
    monkeypatch.setattr(wt, "_gh_pr_state", lambda b, c: "MERGED")
    assert status_of(wt.collect(repo, "main", fetch=False))["ff-one"] == "merged"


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
