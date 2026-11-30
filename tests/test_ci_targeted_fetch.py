"""Exercise the emitted diff step against disposable, shallow Git checkouts."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess

import pytest

from agentic_pipeline.citemplate import _diff_source_step


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repositories(tmp_path: Path):
    remote, source, checkout = tmp_path / "remote.git", tmp_path / "source", tmp_path / "checkout"
    source.mkdir()
    checkout.mkdir()
    git(tmp_path, "init", "--bare", "-q", str(remote))
    git(source, "init", "-q", "-b", "main")
    git(source, "config", "user.name", "Test")
    git(source, "config", "user.email", "test@example.invalid")
    git(source, "remote", "add", "origin", remote.as_uri())
    (source / "base.txt").write_text("base\n")
    git(source, "add", ".")
    git(source, "commit", "-qm", "base")
    git(source, "push", "-q", "origin", "main")
    git(checkout, "init", "-q")
    git(checkout, "remote", "add", "origin", remote.as_uri())
    return source, checkout


def run_step(cwd: Path, *, event: str, base: str = "", before: str = ""):
    output = cwd / "github-output"
    env = os.environ | {"APIPE_EVENT_NAME": event, "APIPE_BASE_REF": base,
                        "APIPE_BEFORE": before, "GITHUB_OUTPUT": output.as_posix()}
    bash = "bash"
    if os.name == "nt":
        bash = str(Path(shutil.which("git")).parent.parent / "bin" / "bash.exe")
    proc = subprocess.run([bash, "-e", "-c", _diff_source_step()[0]["run"]],
                          cwd=cwd, env=env, capture_output=True, text=True)
    values = dict(line.split("=", 1) for line in output.read_text().splitlines()) if output.exists() else {}
    return proc, values


def test_pr_merge_checkout_fetches_only_named_base_with_complete_history(repositories):
    source, checkout = repositories
    git(source, "checkout", "-qb", "feature")
    (source / "feature.txt").write_text("feature\n")
    git(source, "add", ".")
    git(source, "commit", "-qm", "feature")
    (source / "feature.txt").write_text("feature\nsecond commit\n")
    git(source, "add", ".")
    git(source, "commit", "-qm", "feature continuation")
    git(source, "push", "-q", "origin", "feature")
    git(source, "checkout", "-q", "main")
    (source / "advance.txt").write_text("advance\n")
    git(source, "add", ".")
    git(source, "commit", "-qm", "advance")
    git(source, "push", "-q", "origin", "main")
    git(source, "branch", "unrelated")
    git(source, "push", "-q", "origin", "unrelated")
    git(source, "checkout", "-qb", "synthetic-merge")
    git(source, "merge", "--no-ff", "-qm", "merge", "feature")
    git(source, "push", "-q", "origin", "HEAD:refs/pull/1/merge")
    git(checkout, "fetch", "--depth=1", "-q", "origin", "+refs/pull/1/merge:refs/remotes/pull/1/merge")
    git(checkout, "checkout", "-q", "--detach", "refs/remotes/pull/1/merge")
    assert git(checkout, "rev-parse", "--is-shallow-repository") == "true"  # g0:allow:secrets #128 public Git option
    proc, values = run_step(checkout, event="pull_request", base="main")
    assert proc.returncode == 0, proc.stderr
    assert values["source"] == "refs/remotes/origin/main...HEAD"
    assert git(checkout, "diff", "--name-only", values["source"]) == "feature.txt"
    assert not git(checkout, "for-each-ref", "--format=%(refname)", "refs/remotes/origin/unrelated")  # g0:allow:secrets #128 synthetic Git ref
    assert git(checkout, "rev-parse", "--is-shallow-repository") == "false"  # g0:allow:secrets #128 public Git option
    repeated, _ = run_step(checkout, event="pull_request", base="main")
    assert repeated.returncode == 0, repeated.stderr


def test_push_uses_exact_before_even_when_history_diverged(repositories):
    source, checkout = repositories
    before = git(source, "rev-parse", "HEAD")
    git(source, "branch", "old", before)
    git(source, "push", "-q", "origin", "old")
    git(source, "checkout", "--orphan", "replacement")
    git(source, "rm", "-q", "-rf", ".")
    (source / "new.txt").write_text("new\n")
    git(source, "add", ".")
    git(source, "commit", "-qm", "replacement")
    git(source, "push", "-q", "--force", "origin", "HEAD:refs/heads/main")
    git(checkout, "fetch", "--depth=1", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
    git(checkout, "checkout", "-q", "--detach", "refs/remotes/origin/main")
    proc, values = run_step(checkout, event="push", before=before)
    assert proc.returncode == 0, proc.stderr
    assert values["source"] == "refs/remotes/origin/push-base..HEAD"
    assert set(git(checkout, "diff", "--name-only", values["source"]).splitlines()) == {"base.txt", "new.txt"}


def test_push_with_unavailable_before_fails_closed(repositories):
    _, checkout = repositories
    git(checkout, "fetch", "--depth=1", "-q", "origin", "+refs/heads/main:refs/remotes/origin/main")
    git(checkout, "checkout", "-q", "--detach", "refs/remotes/origin/main")
    proc, _ = run_step(checkout, event="push", before="f" * 40)
    assert proc.returncode != 0
    assert not git(checkout, "for-each-ref", "--format=%(refname)", "refs/remotes/origin/push-base")  # g0:allow:secrets #138 public Git reference


def test_valid_metacharacter_branch_is_not_executed_as_shell(repositories):
    source, checkout = repositories
    base = "audit/$(touch${IFS}marker)"
    git(source, "branch", base)
    git(source, "push", "-q", "origin", f"refs/heads/{base}:refs/heads/{base}")
    git(source, "checkout", "-qb", "feature")
    (source / "feature.txt").write_text("feature\n")
    git(source, "add", ".")
    git(source, "commit", "-qm", "feature")
    git(source, "push", "-q", "origin", "feature")
    git(checkout, "fetch", "--depth=1", "-q", "origin", "+refs/heads/feature:refs/remotes/origin/feature")
    git(checkout, "checkout", "-q", "--detach", "refs/remotes/origin/feature")
    proc, values = run_step(checkout, event="pull_request", base=base)
    assert proc.returncode == 0, proc.stderr
    assert values["source"] == f"refs/remotes/origin/{base}...HEAD"
    assert git(checkout, "diff", "--name-only", values["source"]) == "feature.txt"
    assert not (checkout / "marker").exists()


@pytest.mark.parametrize(("event", "base", "before"), [
    ("push", "", "0" * 40),
    ("push", "", "bad;touch marker"),
    ("pull_request", "main;touch marker", ""),
    ("schedule", "main", "a" * 40),
])
def test_invalid_event_data_cannot_write_output_or_execute_shell(repositories, event, base, before):
    _, checkout = repositories
    proc, values = run_step(checkout, event=event, base=base, before=before)
    assert proc.returncode != 0
    assert values == {}
    assert not (checkout / "marker").exists()
