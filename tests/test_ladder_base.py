"""The ladder must judge the diff a reviewer would judge (t_690fe63b D-M1d).

Red-step test. `_run_ladder_in_worktree` sets `HPIPE_BASE` in the ladder's
environment, but nothing in the CLI reads that variable: the ladder resolves
its own base and the caller's `base` is silently discarded. The effect is that
D-M1(d) is decided against whatever base the machine guessed, not the one the
caller named — which is the "green ladder against a guessed base is not
evidence for this PR" failure the card names.

The fix is to pass the base as the argument the CLI actually reads.
"""

from __future__ import annotations

from hermes_pipeline import mergerepo

BASE = "origin/main"


def _capture(monkeypatch, tmp_path):
    """Run the real function, capture the hpipe argv it would use.

    Two distinct seams, one per call site, or the capture records the
    wrong call: `subprocess.run` is where the ladder runs (that is the
    argv under test), `_run`/`_git` are the worktree plumbing.
    """
    seen = {}
    wt = tmp_path / "wt-ladder"
    wt.mkdir()

    def fake_hpipe(argv, **kw):
        seen["argv"] = list(argv)
        seen["env"] = kw.get("env") or {}
        return type(
            "P", (), {"returncode": 0, "stdout": "", "stderr": ""}
        )()

    def fake_git(repo, *args, **kw):
        return type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    def fake_run(argv, *a, **kw):
        # `worktree add` is `_run(argv)`, not `_git(repo, *args)`, and the
        # ladder reads the created path out of its stdout. A seam on the
        # wrong one returns empty stdout, and an unparsed path is `Path(".")`
        # — the CWD, which the `finally` then rmtree's.
        if "worktree" in argv and "add" in argv:
            return type(
                "P", (), {
                    "returncode": 0,
                    "stdout": f"worktree added at '{wt}'",
                    "stderr": "",
                }
            )()
        return type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(mergerepo.subprocess, "run", fake_hpipe)
    monkeypatch.setattr(mergerepo, "_git", fake_git)
    monkeypatch.setattr(mergerepo, "_run", fake_run)
    return seen


def test_base_reaches_the_ladder_as_the_flag_it_reads(monkeypatch, tmp_path):
    seen = _capture(monkeypatch, tmp_path)
    mergerepo._run_ladder_in_worktree(tmp_path, "a" * 40, BASE)
    argv = seen.get("argv", [])
    assert "--base" in argv, (
        f"the ladder argv {argv} carries no --base, so the caller's base is "
        f"dropped and hpipe check resolves its own"
    )
    assert argv[argv.index("--base") + 1] == BASE


def test_base_env_var_is_not_the_only_channel(monkeypatch, tmp_path):
    # Whatever the env var does, the named base must be an explicit argument:
    # an env var nothing reads is a comment, not a control.
    seen = _capture(monkeypatch, tmp_path)
    mergerepo._run_ladder_in_worktree(tmp_path, "a" * 40, BASE)
    assert seen.get("argv"), "no hpipe invocation was captured"
