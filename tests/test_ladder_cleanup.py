"""The ladder must use the worktree path it made, not one parsed from git
output (t_690fe63b).

Root cause of the red CI on 150d515. `_run_ladder_in_worktree` used to read
the created worktree path back out of `git worktree add`'s STDOUT:

    wt_path = Path(_path_from_quotes(proc.stdout))

`worktree added at '<path>'` goes to STDERR, not stdout (measured: stdout
carries only `HEAD is now at <sha>`), so the regex always found nothing,
`Path("")` is `Path(".")` — the process CWD — and the `finally` ran
`shutil.rmtree(Path("."), ignore_errors=True)`. Under pytest the CWD is the
repo root, so the checkout was deleted: 18 failed / 23 errors in CI on
files the tree does contain, .pytest_cache the only survivor.

The fix is not a better parse. The function mkdtemp's the path and hands
it to git two lines earlier; that path IS the worktree. These tests pin
that the path cleaned up is the one that was requested, whatever git
prints — and that the cleanup only ever sees an absolute real directory.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from agentic_pipeline import mergerepo

_HEAD = "a" * 40

# What git really prints. The path line is on STDERR; stdout has no path.
_REAL_STDOUT = "HEAD is now at 17fc8f4\n"
_REAL_STDERR = "Preparing worktree (detached HEAD 17fc8f4)\n"


def _Res(rc=0, stdout="", stderr=""):
    return type("R", (), {"returncode": rc, "stdout": stdout, "stderr": stderr})()


def _ladder_seams(monkeypatch, add_stdout=_REAL_STDOUT, add_stderr=_REAL_STDERR,
                  add_rc=0):
    """Stub every git/subprocess seam the ladder runs on.

    Two signatures, because there are two call sites: `_git(repo, *args)`
    takes the repo first, `_run(argv, *args)` takes the whole argv. One
    stub for both records the wrong call — the mistake that hid the
    empty-stdout path in the first place.
    """
    def fake_git(repo, *args, **kw):
        return _Res(0)

    def fake_run(argv, *a, **kw):
        if "worktree" in argv and "add" in argv:
            if add_rc:
                return _Res(add_rc, add_stdout, add_stderr)
            # argv is [git, -C, repo, worktree, add, --detach, <path>, <sha>]
            Path(argv[-2]).mkdir(parents=True, exist_ok=True)
            return _Res(0, _REAL_STDOUT, _REAL_STDERR)
        return _Res(0)

    monkeypatch.setattr(mergerepo, "_git", fake_git)
    monkeypatch.setattr(mergerepo, "_run", fake_run)
    monkeypatch.setattr(mergerepo.subprocess, "run", lambda *a, **kw: _Res(0))


def test_cwd_survives_the_ladder_run(monkeypatch, tmp_path):
    """The regression itself. Nothing outside our own worktree may vanish."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    canary = repo / "src" / "keep.py"
    canary.write_text("alive")
    _ladder_seams(monkeypatch)

    cwd = os.getcwd()
    os.chdir(repo)
    try:
        mergerepo._run_ladder_in_worktree(repo, _HEAD, "origin/main")
    finally:
        os.chdir(cwd)

    assert canary.exists(), (
        "the ladder cleanup deleted the CWD: the worktree path was parsed "
        f"out of git's stdout, which never carries it, so Path('') is '.' "
        f"and the finally rmtree'd it "
        f"({sorted(p.name for p in repo.iterdir())})"
    )


def test_the_cleanup_uses_the_path_git_was_asked_to_create(monkeypatch,
                                                           tmp_path):
    """The path is the one we made — not whatever git echoed, or did not."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _ladder_seams(monkeypatch)

    requested: list[str] = []
    removed: list[str] = []

    def fake_run(argv, *a, **kw):
        if "worktree" in argv and "add" in argv:
            # argv is [git, -C, repo, worktree, add, --detach, <path>, <sha>]
            Path(argv[-2]).mkdir(parents=True, exist_ok=True)
            requested.append(str(argv[-2]))
            return _Res(0, _REAL_STDOUT, _REAL_STDERR)
        if "worktree" in argv and "remove" in argv:
            removed.append(str(argv[-1]))
        return _Res(0)

    monkeypatch.setattr(mergerepo, "_run", fake_run)
    mergerepo._run_ladder_in_worktree(repo, _HEAD, "origin/main")

    assert requested, "no worktree add was issued"
    assert removed == requested, (
        f"cleanup removed {removed}, but the worktree created was "
        f"{requested} — the two must be the same path, or the removal is "
        "guessing at a directory"
    )


def test_a_failed_worktree_add_is_not_exit_zero(monkeypatch, tmp_path):
    """A ladder that never ran is not a green D-M1(d)."""
    _ladder_seams(monkeypatch, add_rc=128, add_stderr="fatal: bad revision\n")
    rc, checks = mergerepo._run_ladder_in_worktree(
        tmp_path, _HEAD, "origin/main"
    )
    rows = " ".join(f"{n} {s}" for n, s in checks)
    assert rc != 0, f"a ladder that never ran reported exit 0: {checks}"
    assert "worktree" in rows.lower(), (
        f"the missing worktree is not named: {checks}"
    )


def test_cleanup_refuses_a_relative_path(monkeypatch, tmp_path):
    """Defence in depth: rmtree never gets a relative path.

    The one irreversible call in this module is never handed `.`, an empty
    path, or anything it did not create.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _ladder_seams(monkeypatch)

    touched: list[str] = []
    real_rmtree = shutil.rmtree

    def spy(path, *a, **kw):
        touched.append(str(path))
        return real_rmtree(path, *a, **kw)

    monkeypatch.setattr(mergerepo.shutil, "rmtree", spy)
    mergerepo._run_ladder_in_worktree(repo, _HEAD, "origin/main")
    bad = [p for p in touched if not os.path.isabs(p)]
    assert not bad, f"rmtree was handed a relative path: {bad}"


def test_a_real_worktree_is_created_and_removed(monkeypatch, tmp_path):
    """The happy path: the worktree exists while the ladder runs, and is
    gone after. merge_exec decides twice per merge and the backlog card
    drains 9 PRs through it, so a leak here is not cheap."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _ladder_seams(monkeypatch)

    live: list[str] = []

    def fake_apipe(argv, **kw):
        # the ladder runs with cwd = the worktree, so the worktree is
        # observable from inside the subprocess call
        live.append(str(kw.get("cwd") or os.getcwd()))
        return _Res(0)

    monkeypatch.setattr(mergerepo.subprocess, "run", fake_apipe)
    mergerepo._run_ladder_in_worktree(repo, _HEAD, "origin/main")
    assert live, "the ladder subprocess was never invoked"
    assert os.path.isabs(live[0]), f"ladder ran in a relative dir: {live[0]}"
    assert not os.path.isdir(live[0]), (
        f"the ladder worktree leaked: {live[0]} — merge_exec decides twice "
        "per merge and the backlog card drains 9 PRs through it"
    )
