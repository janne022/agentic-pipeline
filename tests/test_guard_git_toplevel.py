"""git_toplevel must skip an invalid ``.git`` the way git itself does (#395)."""

from __future__ import annotations

import subprocess
from pathlib import Path

from agentic_pipeline.guard_adapter import git_toplevel


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    )
    return result.stdout.strip()


def _init(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q")
    return path.resolve()


def _rev_parse(start: Path) -> Path:
    return Path(_git(start, "rev-parse", "--show-toplevel")).resolve()


def test_invalid_nested_git_dir_walks_up(tmp_path: Path) -> None:
    outer = _init(tmp_path / "outer")
    sub = outer / "sub"
    (sub / ".git").mkdir(parents=True)
    assert git_toplevel(sub) == outer


def test_git_file_with_missing_gitdir_walks_up(tmp_path: Path) -> None:
    outer = _init(tmp_path / "outer")
    sub = outer / "sub"
    sub.mkdir()
    (sub / ".git").write_text("gitdir: ../nowhere/missing\n", encoding="utf-8")
    assert git_toplevel(sub) == outer


def test_git_file_without_gitdir_prefix_walks_up(tmp_path: Path) -> None:
    outer = _init(tmp_path / "outer")
    sub = outer / "sub"
    sub.mkdir()
    (sub / ".git").write_text("garbage\n", encoding="utf-8")
    assert git_toplevel(sub) == outer


def test_git_file_with_relative_valid_gitdir(tmp_path: Path) -> None:
    real = tmp_path / "store"
    real.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    (work / ".git").write_bytes(b"gitdir: ../store\r\n")
    assert git_toplevel(work) == work.resolve()


def test_real_worktree_is_its_own_root(tmp_path: Path) -> None:
    main = _init(tmp_path / "main")
    _git(main, "-c", "user.name=t", "-c", "user.email=t@example.com",
         "commit", "-q", "--allow-empty", "-m", "init")
    wt = tmp_path / "wt"
    _git(main, "worktree", "add", "-q", str(wt), "-b", "other")
    assert (wt / ".git").is_file()
    assert git_toplevel(wt) == wt.resolve()


def test_parity_with_git_rev_parse(tmp_path: Path) -> None:
    outer = _init(tmp_path / "outer")
    nested = outer / "a" / "b"
    nested.mkdir(parents=True)
    _git(outer, "-c", "user.name=t", "-c", "user.email=t@example.com",
         "commit", "-q", "--allow-empty", "-m", "init")
    wt = tmp_path / "wt"
    _git(outer, "worktree", "add", "-q", str(wt), "-b", "other")
    bad = outer / "bad"
    (bad / ".git").mkdir(parents=True)
    for start in (outer, nested, wt, bad):
        assert git_toplevel(start) == _rev_parse(start)


def test_no_git_returns_none(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    # Parents of tmp_path are assumed not to be inside a git work tree.
    if subprocess.run(
        ["git", "rev-parse", "--show-toplevel"], cwd=plain, capture_output=True
    ).returncode == 0:
        return
    assert git_toplevel(plain) is None
