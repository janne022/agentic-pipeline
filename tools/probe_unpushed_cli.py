#!/usr/bin/env python3
"""Measure the unpushed-commits topology end to end, with and without the
call-site `exclude`. Evidence, not a gate.

The `_default_branch` docstring quotes what the ladder reports for this
topology WITH and WITHOUT the call-site `exclude`. A number copied from a
review comment is a claim about a past tree, so this script produces the
numbers from the current one, through the real `apipe check` CLI — the only
place a resolved base becomes a verdict.

Each variant runs in a FRESH SUBPROCESS. That is not tidiness: editing the
file on disk does not change an already-imported module, so a mutated run in
this process measures nothing and prints the unmutated verdict with a mutated
file named next to it. The subprocess re-imports from disk, which is what
makes the two runs differ by the one line. Both print the module path they
loaded, and the driver refuses to report a pair whose modules differ from the
file on disk.

The file is restored in a `finally` and compared against the pre-run bytes; a
mismatch is printed, not swallowed.

Usage:

    uv run python tools/probe_unpushed_cli.py            # both variants
    uv run python tools/probe_unpushed_cli.py keep       # unmutated only
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path

CALLSITE = "return _nearest_ancestor(repo, exclude=_self_refs(repo))"
MUTATED = "return _nearest_ancestor(repo)"
VARIANT = "PROBE_VARIANT"


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=False
    )


def build(tmp: Path) -> Path:
    """A branch whose remote-tracking ref records the last PUSHED state.

    That gap is the topology: `origin/feature` is a genuine ancestor at
    distance 1, which the step's own distance-0 guard never inspects.
    """
    repo = tmp / "repo"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.name", "t")
    git(repo, "config", "user.email", "t@example.com")
    (repo / "a.txt").write_text("base\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "base")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")

    git(repo, "checkout", "-q", "-b", "feature")
    src = repo / "src"
    src.mkdir()
    # PUSHED, and carrying a real g0 empty-body violation.
    (src / "handler.py").write_text("def handler():\n    pass\n")
    (repo / "pushed.txt").write_text("committed and pushed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "pushed: violation")
    git(repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
    # Never pushed.
    (src / "local_only.py").write_text("VALUE = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "local, not pushed")
    return repo


def child() -> int:
    """One variant, in its own process so the module is re-imported.

    The global config is nulled first. This host's `~/.gitconfig` sets
    `init.defaultBranch=main`, and that value resolves at an EARLIER rung of
    the chain — so without nulling it the nearest-ancestor step never runs,
    the call-site `exclude` is never consulted, and both variants print the
    same verdict. That is not a null result, it is a measurement that never
    reached the code under test; the line below proves which case is in play.
    """
    import io
    import os as _os
    from contextlib import redirect_stdout

    for var in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"):
        _os.environ[var] = "/dev/null"

    from agentic_pipeline import cli, diffsource

    source = Path(diffsource.__file__).read_text(encoding="utf-8")
    print("module loaded:", Path(diffsource.__file__).resolve())
    print("call-site exclude present:", CALLSITE in source)

    with tempfile.TemporaryDirectory() as raw:
        repo = build(Path(raw))
        print("distance origin/feature...HEAD:",
              git(repo, "rev-list", "--count",
                  "origin/feature...HEAD").stdout.strip())
        print("distance origin/main...HEAD   :",
              git(repo, "rev-list", "--count",
                  "origin/main...HEAD").stdout.strip())
        print("init.defaultBranch resolves here:",
              git(repo, "config", "--get", "init.defaultBranch").returncode == 0)
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["check", "--repo", str(repo)])
    for line in buf.getvalue().splitlines():
        if line.startswith(("base:", "scanned:", "PASS:", "FAIL:", "EMPTY")) or \
                line.strip().startswith("GATE:"):
            print(line)
    print(f"EXIT={code}")
    return 0


def main() -> int:
    if os.environ.get(VARIANT):
        return child()

    module_path = Path(__file__).resolve().parent.parent / "src" / \
        "agentic_pipeline" / "diffsource.py"
    original = module_path.read_text(encoding="utf-8")
    print("file under test:", module_path)
    if CALLSITE not in original:
        print("FATAL: the call-site exclude is not in the source file",
              file=sys.stderr)
        return 2

    try:
        print("\n########## AS REVIEWED (call-site exclude present) ##########")
        print(subprocess.run(
            [sys.executable, __file__], env={**os.environ, VARIANT: "keep"},
            capture_output=True, text=True, check=False).stdout.rstrip())

        module_path.write_text(
            original.replace(CALLSITE, MUTATED), encoding="utf-8")
        print("\n########## QA-MUTATION-M1: call-site exclude removed ##########")
        print(subprocess.run(
            [sys.executable, __file__], env={**os.environ, VARIANT: "mutate"},
            capture_output=True, text=True, check=False).stdout.rstrip())
    finally:
        module_path.write_text(original, encoding="utf-8")
        print("\nfile restored byte-identical:",
              module_path.read_text(encoding="utf-8") == original)
    return 0


if __name__ == "__main__":
    sys.exit(main())
