"""The drift gate must not be able to certify a tree that is not the one we ship from.

`sync-skills.sh --check` compares every installed copy against the repository
WORKING TREE. That is the right default when you are about to install from this
tree -- but it is also how a stale tree manufactures a green run: check out
`main` one merge behind `origin/main`, and the gate compares the install against
commit A, reports `ok`, and exits 0 while the ref the whole pipeline ships from
holds commit B. A skill can then differ from `origin/main` on every destination
and the repo's own drift gate is still green.

Observed, not hypothesised (kanban t_bfaf4605): local `main` at `b2b2766` while
`origin/main` was `34497e0` (PR #34, which rewrote `skills/gatekeeper/` steps
9-10). `sync-skills.sh --check` exited 0 and printed `ok` for all 19
destinations, against a live install whose three `gatekeeper` copies were
byte-identical to the OLDER commit -- 3 real DRIFT lines against the ref that
matters, reported as a pass.

These tests pin the fix: `--check` resolves a ref, prints it, and refuses rather
than passing when the working tree is not that ref. Nothing here needs a profile
root, so it runs in the CI shape as well as on the host.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "sync-skills.sh"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None, reason="bash is not available on this machine"
)

# The fixture repo holds one skill at one declared destination, so a failure
# names the behaviour under test rather than 19 lines of unrelated output.
SKILL_BODY = "---\nname: pipeline-worker\n---\nbase\n"
OTHER_BODY = "---\nname: pipeline-worker\n---\nother\n"
MANIFEST = "# fixture\npipeline-worker\t.\tbackend-worker\n"


def git_env(home: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "HOME": str(home),
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@example.invalid",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@example.invalid",
    }


def git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args], cwd=repo, env=git_env(repo.parent), check=True, capture_output=True
    )


def make_repo(tmp_path: Path) -> Path:
    """A minimal repo: one skill, one declared destination, one commit on main."""
    repo = tmp_path / "repo"
    (repo / "skills" / "pipeline-worker").mkdir(parents=True)
    (repo / "skills" / "pipeline-worker" / "SKILL.md").write_text(SKILL_BODY, encoding="utf-8")
    (repo / ".hermes").mkdir()
    (repo / ".hermes" / "skills-to-profiles.tsv").write_text(MANIFEST, encoding="utf-8")
    (repo / "scripts").mkdir()
    (repo / "scripts" / "sync-skills.sh").write_text(
        SCRIPT.read_text(encoding="utf-8"), encoding="utf-8"
    )
    (tmp_path / "profiles" / "backend-worker" / "skills").mkdir(parents=True)
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "base")
    return repo


def run_check(repo: Path, root: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", str(repo / "scripts" / "sync-skills.sh"), "--check", *args],
        capture_output=True,
        text=True,
        cwd=repo,
        env={
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "HOME": str(repo.parent),
            "HERMES_PROFILE_ROOT": str(root),
        },
        check=False,
    )


def install(repo: Path, root: Path) -> None:
    subprocess.run(
        ["bash", str(repo / "scripts" / "sync-skills.sh")],
        capture_output=True,
        text=True,
        cwd=repo,
        env={
            "PATH": "/usr/bin:/bin:/usr/local/bin",
            "HOME": str(repo.parent),
            "HERMES_PROFILE_ROOT": str(root),
        },
        check=True,
    )


def commit_other(repo: Path) -> None:
    """Commit a different SKILL.md, so HEAD moves and the working tree follows."""
    (repo / "skills" / "pipeline-worker" / "SKILL.md").write_text(
        OTHER_BODY, encoding="utf-8"
    )
    git(repo, "add", "-A")
    git(repo, "commit", "-qm", "other")


def test_check_passes_when_the_install_matches_the_working_tree(tmp_path: Path) -> None:
    """The precondition every other test here stands on: a real green is exit 0."""
    repo = make_repo(tmp_path)
    root = tmp_path / "profiles"
    install(repo, root)
    result = run_check(repo, root)
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"


def test_check_fails_on_an_uncommitted_change_to_a_declared_skill(
    tmp_path: Path,
) -> None:
    """Editing a skill and checking without installing must still report drift.

    --check now compares the install against the ref's TREE, so an uncommitted
    edit is invisible to it by construction. That is the intended trade (the
    ref is the thing the install must trace to) but it must not become a silent
    hole: an uncommitted change under `skills/` makes the check exit 2 and say
    so, rather than reporting a pass that certifies a tree nobody committed.
    """
    repo = make_repo(tmp_path)
    root = tmp_path / "profiles"
    install(repo, root)
    (repo / "skills" / "pipeline-worker" / "SKILL.md").write_text(
        OTHER_BODY, encoding="utf-8"
    )
    result = run_check(repo, root)
    assert result.returncode == 2, (
        "an uncommitted change under skills/ must be refused with a reason, not "
        f"certified as a pass:\n{result.stdout}\n{result.stderr}"
    )
    assert "uncommitted" in (result.stdout + result.stderr).lower(), (
        f"the refusal must name the cause:\n{result.stdout}\n{result.stderr}"
    )


def test_check_fails_when_the_named_ref_is_not_the_working_tree(tmp_path: Path) -> None:
    """The false green itself: the install matches the tree, the ref disagrees.

    The working tree is a NEW commit and the install matches it, so a
    working-tree comparison reports `ok` and exits 0. The ref the gate is asked
    to certify is still the older commit. A gate that only compares the tree
    passes here; the ref check must catch it.
    """
    repo = make_repo(tmp_path)
    root = tmp_path / "profiles"
    install(repo, root)
    base = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo,
        env=git_env(repo.parent),
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    commit_other(repo)
    install(repo, root)  # install now matches the NEW commit

    result = run_check(repo, root, "--ref", base)
    # Assert the SPECIFIC verdict, not merely a non-zero exit: a script that
    # rejects `--ref` as an unknown argument also exits non-zero, and that would
    # be a refusal for the wrong reason passing as this behaviour.
    assert result.returncode == 1, (
        "--check must not certify a working tree that is not the ref it names; "
        f"the install matches the tree, so only the ref check can catch this. "
        f"Expected exit 1 (drift at the named ref), got {result.returncode}:\n"
        f"{result.stdout}\n{result.stderr}"
    )
    assert "DRIFT" in result.stdout, (
        f"the refusal must report DRIFT, not a bare non-zero exit:\n{result.stdout}"
    )


def test_check_names_the_ref_it_resolved(tmp_path: Path) -> None:
    """A green run must say which ref it certified, so a stale green is readable.

    A claim nothing holds is the defect class this repo keeps finding; the fix
    is to bind the verdict to the ref it was measured at and print that ref.
    """
    repo = make_repo(tmp_path)
    root = tmp_path / "profiles"
    install(repo, root)
    result = run_check(repo, root)
    assert result.returncode == 0, f"{result.stdout}\n{result.stderr}"
    out = result.stdout
    assert "ref" in out.lower(), f"the check must name the ref it resolved:\n{out}"
    assert "HEAD" in out, f"the check must print the resolved ref:\n{out}"


def test_check_refuses_when_the_ref_cannot_be_resolved(tmp_path: Path) -> None:
    """An unresolvable ref is exit 2 (config), never a pass by absence."""
    repo = make_repo(tmp_path)
    root = tmp_path / "profiles"
    install(repo, root)
    result = run_check(repo, root, "--ref", "no-such-ref-at-all")
    assert result.returncode == 2, (
        "an unresolvable ref is a configuration error, not a silent pass:\n"
        f"{result.stdout}\n{result.stderr}"
    )


def test_check_refuses_when_the_repo_is_not_a_git_checkout(tmp_path: Path) -> None:
    """No git, no ref, no verdict: exit 2. Silently comparing a bare directory
    is exactly how a check reports a pass it cannot substantiate."""
    repo = make_repo(tmp_path)
    root = tmp_path / "profiles"
    install(repo, root)
    (repo / ".git").rename(repo / "git-removed")
    result = run_check(repo, root)
    assert result.returncode == 2, (
        f"expected exit 2 outside a git checkout:\n{result.stdout}\n{result.stderr}"
    )
