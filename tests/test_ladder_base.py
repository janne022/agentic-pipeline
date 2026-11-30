"""The ladder must judge the diff a reviewer would judge (t_690fe63b D-M1d).

Red-step test. `_run_ladder_in_worktree` sets `APIPE_BASE` in the ladder's
environment, but nothing in the CLI reads that variable: the ladder resolves
its own base and the caller's `base` is silently discarded. The effect is that
D-M1(d) is decided against whatever base the machine guessed, not the one the
caller named — which is the "green ladder against a guessed base is not
evidence for this PR" failure the card names.

The fix is to pass the base as the argument the CLI actually reads.
"""

from __future__ import annotations

from pathlib import Path

from agentic_pipeline import mergerepo

BASE = "origin/main"


def _capture(monkeypatch, tmp_path):
    """Run the real function, capture the apipe argv it would use.

    Two distinct seams, one per call site, or the capture records the
    wrong call: `subprocess.run` is where the ladder runs (that is the
    argv under test), `_run`/`_git` are the worktree plumbing.
    """
    seen = {}

    def fake_apipe(argv, **kw):
        seen["argv"] = list(argv)
        seen["env"] = kw.get("env") or {}
        return type(
            "P", (), {"returncode": 0, "stdout": "", "stderr": ""}
        )()

    def fake_git(repo, *args, **kw):
        return type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    def fake_run(argv, *a, **kw):
        # `worktree add` is `_run(argv)`, not `_git(repo, *args)`. argv is
        # [git, -C, repo, worktree, add, --detach, <path>, <sha>], so the
        # path is argv[-2]. The ladder uses the path it requested, so
        # nothing has to be echoed back here — and whatever used to be
        # echoed was parsed from the wrong stream into `Path(".")`, which
        # the `finally` then rmtree'd.
        if "worktree" in argv and "add" in argv:
            Path(argv[-2]).mkdir(parents=True, exist_ok=True)
        return type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(mergerepo.subprocess, "run", fake_apipe)
    monkeypatch.setattr(mergerepo, "_git", fake_git)
    monkeypatch.setattr(mergerepo, "_run", fake_run)
    return seen


def test_base_reaches_the_ladder_as_the_flag_it_reads(monkeypatch, tmp_path):
    seen = _capture(monkeypatch, tmp_path)
    mergerepo._run_ladder_in_worktree(tmp_path, "a" * 40, BASE)
    argv = seen.get("argv", [])
    assert "--base" in argv, (
        f"the ladder argv {argv} carries no --base, so the caller's base is "
        f"dropped and apipe check resolves its own"
    )
    assert argv[argv.index("--base") + 1] == BASE


def test_base_env_var_is_not_the_only_channel(monkeypatch, tmp_path):
    # Whatever the env var does, the named base must be an explicit argument:
    # an env var nothing reads is a comment, not a control.
    seen = _capture(monkeypatch, tmp_path)
    mergerepo._run_ladder_in_worktree(tmp_path, "a" * 40, BASE)
    assert seen.get("argv"), "no apipe invocation was captured"
