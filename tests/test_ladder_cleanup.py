"""The ladder's worktree cleanup must never reach the CWD (t_690fe63b).

Root cause of the red CI on 150d515. `_run_ladder_in_worktree` reads the
worktree path out of `git worktree add`'s STDOUT. When stdout carries no
quoted path, `_path_from_quotes` returns "" and `Path("")` is `Path(".")` —
the process CWD, which under pytest is the repo root. The `finally` then ran

    shutil.rmtree(Path("."), ignore_errors=True)

and deleted the checkout. Measured: the repo root empty except
.pytest_cache, 18 failed / 23 errors in CI on files that exist in the tree,
and the ladder still reported exit 0.

Two rules, one per defect:

1. An unparseable path is a FAIL row, never a directory to delete. The
   cleanup runs on a path this function created, and that path must be an
   absolute existing directory.
2. A ladder that never ran is not exit 0 — "no worktree" must not read as
   a green D-M1(d).
"""

from __future__ import annotations

import os
import shutil

from hermes_pipeline import mergerepo

_HEAD = "a" * 40


def _Res(rc=0, stdout="", stderr=""):
    return type("R", (), {"returncode": rc, "stdout": stdout, "stderr": stderr})()


def _ladder_seams(monkeypatch, add_stdout, add_rc=0):
    """Stub every git/subprocess seam the ladder runs on.

    Two signatures, because there are two call sites: `_git(repo, *args)`
    takes the repo first, `_run(argv, *args)` takes the whole argv. One
    stub for both records the wrong call — the defect that let the empty
    stdout (and the CWD rmtree) through in the first place.
    """
    def fake_git(repo, *args, **kw):
        return _Res(0)

    def fake_run(argv, *a, **kw):
        if "worktree" in argv and "add" in argv:
            return _Res(add_rc, add_stdout)
        return _Res(0)

    monkeypatch.setattr(mergerepo, "_git", fake_git)
    monkeypatch.setattr(mergerepo, "_run", fake_run)
    monkeypatch.setattr(mergerepo.subprocess, "run", lambda *a, **kw: _Res(0))


def test_cwd_survives_a_worktree_add_that_prints_no_path(monkeypatch, tmp_path):
    """The regression itself. Nothing outside our own worktree may vanish."""
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    canary = repo / "src" / "keep.py"
    canary.write_text("alive")
    _ladder_seams(monkeypatch, "Preparing worktree\n")

    cwd = os.getcwd()
    os.chdir(repo)
    try:
        mergerepo._run_ladder_in_worktree(repo, _HEAD, "origin/main")
    finally:
        os.chdir(cwd)

    assert canary.exists(), (
        "the ladder cleanup deleted the CWD: git's stdout carried no "
        f"quoted path, Path('') is '.', and the finally rmtree'd it "
        f"({sorted(p.name for p in repo.iterdir())})"
    )


def test_unparseable_worktree_path_is_a_named_failure_row(monkeypatch,
                                                           tmp_path):
    """Not exit 0 either: no worktree means the diff was never judged."""
    _ladder_seams(monkeypatch, "Preparing worktree\n")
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

    Even if a future edit reintroduces a bad parse, the one irreversible
    call in this module is never handed `.` or an empty path.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    _ladder_seams(monkeypatch, "worktree added at 'relative/path'\n")

    touched: list[str] = []
    real_rmtree = shutil.rmtree

    def spy(path, *a, **kw):
        touched.append(str(path))
        return real_rmtree(path, *a, **kw)

    monkeypatch.setattr(mergerepo.shutil, "rmtree", spy)
    mergerepo._run_ladder_in_worktree(repo, _HEAD, "origin/main")
    bad = [p for p in touched if not os.path.isabs(p)]
    assert not bad, f"rmtree was handed a relative path: {bad}"


def test_a_real_absolute_worktree_is_still_removed(monkeypatch, tmp_path):
    """The leak fix must survive the guard: the happy path still cleans up."""
    repo = tmp_path / "repo"
    repo.mkdir()
    wt = tmp_path / "wt-ladder"
    wt.mkdir()
    _ladder_seams(monkeypatch, f"worktree added at '{wt}'")
    mergerepo._run_ladder_in_worktree(repo, _HEAD, "origin/main")
    assert not wt.exists(), (
        f"the ladder worktree leaked at {wt} — merge_exec decides twice "
        "per merge and the backlog card drains 9 PRs through it"
    )
