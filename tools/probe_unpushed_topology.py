"""Measure the unpushed-commits topology, with and without the call-site exclude.

The topology the 24 generated cases cannot express: the branch's own
remote-tracking ref is at distance > 0, because a developer has local commits
that were never pushed. `origin/feature` then sits at the last PUSHED commit
and is a genuine ancestor that the step's own distance-0 guard never touches.

Run with the tree's own interpreter, from the repository root:

    .venv/bin/python tools/probe_unpushed_topology.py
"""

import subprocess
import sys
import tempfile
from pathlib import Path

from agentic_pipeline import diffsource


def git(repo: Path, *args: str) -> subprocess.CompletedProcess:
    """No `check=True`: half of these probes ask git a question whose answer is
    "that ref does not exist", and a probe that cannot return absence is not a
    probe."""
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=False
    )


def build(tmp: Path) -> Path:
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
    # PUSHED commit: carries the g0 empty-body violation.
    (src / "handler.py").write_text("def handler():\n    pass\n")
    (repo / "pushed.txt").write_text("committed and pushed\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "pushed: violation")

    # The self-ref records the last PUSHED state...
    git(repo, "update-ref", "refs/remotes/origin/feature", "HEAD")
    # ...and this commit is never pushed, which is what creates the gap.
    (src / "local_only.py").write_text("VALUE = 1\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "local, not pushed")
    return repo


def main() -> int:
    print("imported module:", Path(diffsource.__file__).resolve())
    with tempfile.TemporaryDirectory() as raw:
        repo = build(Path(raw))
        print("\nrefs under refs/remotes:", git(
            repo, "for-each-ref", "--format=%(refname:short)", "refs/remotes"
        ).stdout.split())
        for ref in ("origin/feature", "origin/main"):
            count = git(repo, "rev-list", "--count", f"{ref}...HEAD").stdout.strip()
            anc = git(repo, "merge-base", "--is-ancestor", ref, "HEAD").returncode
            print(f"  {ref:<16} distance {count}  is-ancestor rc={anc}")
        print("  origin/HEAD symref present:",
              git(repo, "symbolic-ref", "refs/remotes/origin/HEAD").returncode == 0)
        print("  self_refs():", sorted(diffsource._self_refs(repo)))

        print("\nWITH    exclude ->",
              diffsource._nearest_ancestor(repo, exclude=diffsource._self_refs(repo)))
        print("WITHOUT exclude ->", diffsource._nearest_ancestor(repo))
    return 0


if __name__ == "__main__":
    sys.exit(main())
