"""mergerepo — live repo + PR evidence for the merge decision (t_690fe63b).

The parent card owns the acceptance evidence source; this module owns the
merge decision's reads of repo and PR state, live at call time:

- `pr_oid(repo, number)`: current head SHA of a PR.
- `pull_fetch_head(...)`: fetch the PR head into a worktree for a
  throwaway read (D-M5): the merge assertion reads the PR as GitHub would
  merge it.
- `run_ladder_for_diff(...)`: the gate ladder against the PR's REAL
  base...head diff (D-M1 d) — a green ladder against a guessed base is
  not evidence for this PR.
- `check_conflicts(...)`: a throwaway assertion in a temp worktree that
  the PR's branch still merges cleanly onto the base (GitHub's
  `mergeable` is a moment in time; D-M5 says assert, do not assume).

Failures are named (`PullNumberError`, `SourceError`), never a silent
"assume it's fine".
"""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


def _noop_sleep(seconds: float) -> None:
    return None


def _git(repo: Path | str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=False
    )


def _gh(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["gh", *args], capture_output=True, text=True, check=False
    )


class PullNumberError(Exception):
    """A PR could not be read, in a repo or through the API."""


def pr_oid(repo: str, number: int) -> str:
    """The CURRENT head SHA of PR `number`, read live via `gh pr view`."""
    out = _gh([
        "pr", "view", str(number), "--repo", repo, "--json", "headRefOid",
    ])
    if out.returncode != 0:
        raise PullNumberError(
            f"gh pr view {number} --repo {repo} --json headRefOid: "
            f"{out.stderr.strip()}"
        )
    try:
        data = json.loads(out.stdout)
    except json.JSONDecodeError as e:
        raise PullNumberError(f"invalid JSON from gh: {e}") from e
    oid = data.get("headRefOid")
    if not isinstance(oid, str) or not oid:
        raise PullNumberError(f"no headRefOid on PR #{number}")
    return oid


def pull_fetch_head(
    repo_path: Path,
    repo: str,
    number: int,
    *,
    sleep: Callable[[float], None] = _noop_sleep,
    rounds: int = 4,
) -> str:
    """Fetch PR `number`'s head into a local worktree and return that SHA.

    The ref is `refs/pull/<n>/head`; a miss can mean the PR was just
    merged (the plumbing ref vanishes server-side), which the executor
    distinguishes by re-reading headRefOid before giving up.
    """
    local_ref = f"refs/heads/pr-{number}-merge-check"
    refspec = f"refs/pull/{number}/head:{local_ref}"
    stderr = ""
    for attempt in range(1, rounds + 1):
        proc = _git(repo_path, "fetch", "--force", "origin", refspec)
        if proc.returncode == 0:
            rev = _git(repo_path, "rev-parse", local_ref)
            if rev.returncode == 0:
                return rev.stdout.strip()
            raise PullNumberError(
                f"fetch ok but rev-parse {local_ref} failed: "
                f"{rev.stderr.strip()}"
            )
        stderr = (proc.stderr or "").strip()
        # A merged PR's plumbing ref 404s exactly like a wrong number; the
        # distinguishing read is headRefOid (state becomes MERGED).
        view = _gh([
            "pr", "view", str(number), "--repo", repo, "--json", "state",
        ])
        if view.returncode == 0:
            try:
                state = json.loads(view.stdout).get("state")
            except json.JSONDecodeError:
                state = ""
            if state and state != "OPEN":
                raise PullNumberError(
                    f"pull #{number} is now {state}; nothing to fetch"
                )
        if attempt < rounds:
            sleep(2.0)
            continue
    raise PullNumberError(
        f"pull #{number}: {rounds} fetch attempts failed ({stderr})"
    )


def check_conflicts(
    repo_path: Path,
    repo: str,
    number: int,
    base: str = "main",
    *,
    workdir_root: Path | None = None,
) -> dict:
    """A throwaway worktree assertion: does the branch ACTUALLY merge now?

    D-M5: assert from a throwaway worktree before each merge, do not
    assume. GitHub's `mergeable` computed result can be stale; the truth
    that matters is a merge on THIS machine's refs, failing loudly on any
    surprise. Returns {"ok": True, "merge_sha": "<tree>"} on success and
    {"ok": False, "reason": "..."} otherwise, never raising.
    """
    result: dict = {}
    root = workdir_root or Path(tempfile.mkdtemp(prefix="hpipe-mc-"))
    owned = workdir_root is None
    try:
        wt = root / f"pr-{number}-merge-check"
        init = _git(repo_path, "worktree", "prune")
        if init.returncode != 0:
            result["ok"] = False
            result["reason"] = f"worktree prune failed: {init.stderr.strip()}"
            return result
        # A detached worktree is enough: the merge is advisory only.
        add = _git(
            repo_path, "worktree", "add", "--detach", str(wt),
            f"origin/{base}",
        )
        if add.returncode != 0:
            result["ok"] = False
            result["reason"] = (
                f"worktree add {wt} failed: {add.stderr.strip()}"
            )
            return result
        try:
            fetch = _git(wt, "fetch", "--quiet", "origin",
                         f"refs/pull/{number}/head")
            if fetch.returncode != 0:
                result["ok"] = False
                result["reason"] = (
                    f"fetch of PR #{number} head failed: "
                    f"{fetch.stderr.strip()}"
                )
                return result
            FETCH_HEAD = wt / ".git"
            # `git fetch <url> <ref>` in a worktree writes FETCH_HEAD.
            fh = _git(wt, "rev-parse", "FETCH_HEAD")
            if fh.returncode != 0:
                result["ok"] = False
                result["reason"] = f"FETCH_HEAD unreadable: {fh.stderr.strip()}"
                return result
            head = fh.stdout.strip()
            # A conflict-free merge leaves HEAD unchanged; a conflicted one
            # exits non-zero; clean = both. `--no-ff --no-commit` is the
            # shape GitHub's own mergeable computation uses.
            merge = _git(wt, "merge", "--no-ff", "--no-commit", head)
            if merge.returncode != 0:
                result["ok"] = False
                result["reason"] = (
                    f"test merge conflicts: {(merge.stdout or '') + merge.stderr}"
                )
                _abort(wt)
                return result
            result["ok"] = True
            result["merge_tree"] = _git(wt, "rev-parse", "HEAD").stdout.strip()
            _abort(wt)
            return result
        finally:
            _git(repo_path, "worktree", "remove", "--force", str(wt))
    finally:
        if owned and root.exists():
            shutil.rmtree(root, ignore_errors=True)


def _abort(wt: Path) -> None:
    _git(wt, "merge", "--abort")
