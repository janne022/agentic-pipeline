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
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable


def _noop_sleep(seconds: float) -> None:
    return None


def _run(*args, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(*args, capture_output=True, text=True, check=False)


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


def fetch_base(repo_path: Path, base: str) -> tuple[bool, str]:
    """Read the CURRENT base, not the one this clone remembers.

    D-M5 exists because "it merged cleanly last time" is not evidence about
    now: the previous merge moves the base, and a worktree built at the
    local `origin/<base>` asserts against a ref the server may have moved
    past. Returns (ok, reason).
    """
    branch = _branch_of(base)
    proc = _git(repo_path, "fetch", "--quiet", "origin", branch)
    if proc.returncode != 0:
        return False, (
            f"fetch of the base '{branch}' failed: "
            f"{(proc.stderr or '').strip()}"
        )
    return True, ""


def _branch_of(base: str) -> str:
    """`origin/main` -> `main`: the branch a remote fetch takes."""
    return base.rsplit("/", 1)[-1] if "/" in base else base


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

    The base is FETCHED first. Without that fetch this asserted against a
    stale local `origin/<base>` and reported `ok: True` for a merge that
    in fact conflicts — precisely the "do not assume it still holds after
    the previous merge" case D-M5 exists for. A base that cannot be read is
    `ok: False` naming the fetch, never an optimistic default.
    """
    result: dict = {}
    root = workdir_root or Path(tempfile.mkdtemp(prefix="hpipe-mc-"))
    owned = workdir_root is None
    try:
        wt = root / f"pr-{number}-merge-check"
        base_ok, base_why = fetch_base(repo_path, base)
        if not base_ok:
            result["ok"] = False
            result["reason"] = f"base not readable: {base_why}"
            return result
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


def _run_ladder_in_worktree(
    repo_path: Path,
    fetched_sha: str,
    base: str = "origin/main",
) -> tuple[int, list[tuple[str, str]]]:
    """Run `hpipe check` against the PR's REAL diff, in a throwaway worktree.

    D-M1(d): the ladder must judge the diff a reviewer would judge, i.e.
    base...fetched-HEAD, not the local branch's latest guess at a base. A
    worktree at `fetched_sha` is created, `hpipe check --diff-source
    base...fetched` is run inside it, and (exit_code, named-check lines)
    come back for the decision's evidence string.

    Returns exit_code from the ladder and a list of (gate_name, status)
    rows read from last-check.json; the artifact is the ladder's own
    record, which is the same file CI's runner writes, so the local read
    and the CI read cannot disagree.
    """
    worktree: Path | None = None
    # The base the caller named is READ, not remembered: `--base
    # origin/main` resolves a LOCAL ref, so a worktree at a stale
    # `origin/main` judges the diff against a base the server has moved
    # past — the same root cause as the D-M5 stale-base defect. Checked
    # before the worktree exists, so an unreadable base costs no worktree.
    base_ok, base_why = fetch_base(repo_path, base)
    if not base_ok:
        return (
            2,
            [("ladder",
              f"FAIL: the base {base} is not readable, so the ladder would "
              f"judge a remembered base: {base_why}")],
        )
    try:
        wt_dir = tempfile.mkdtemp(prefix="hpipe-ml-")
        Path(wt_dir).rmdir()  # git wants to create the directory itself
        proc = _run(
            ["git", "-C", str(repo_path), "worktree", "add", "--detach",
             wt_dir, fetched_sha]
        )
        if proc.returncode != 0:
            return (
                2,
                [("ladder",
                  f"FAIL: worktree add failed: {proc.stderr.strip()}")],
            )
        # `worktree add` prints `Preparing worktree (checking out '17fc8f4…')`
        # on stderr and `worktree added at '<path>'` on stdout. The stdout
        # line carries the created path; parsing stderr's last word instead
        # yields the head SHA in parentheses.
        created = _path_from_quotes(proc.stdout)
        if not created:
            # No path is not a path named ".". `Path("")` is the CWD, and
            # the `finally` below rmtree's what it is given — during pytest
            # the CWD is the repo root, so an unparsed stdout deleted the
            # checkout (measured: 18 failed / 23 errors in CI on files the
            # tree does contain). Nothing was created, so there is nothing
            # to clean up and nothing was judged.
            return (
                2,
                [("ladder",
                  "FAIL: worktree add printed no path, so the diff was "
                  f"never judged (stdout: {proc.stdout.strip() or 'empty'}; "
                  f"stderr: {proc.stderr.strip() or 'empty'})")],
            )
        wt_path = Path(created)
        # Registered HERE, so the `finally` below can see it: a leaked
        # registration outlives the directory, `git worktree prune` reclaims
        # none of it, and this is the hot path (merge_exec decides twice per
        # merge; the backlog card drains 9 PRs through it).
        worktree = wt_path
        if not wt_path.is_dir():
            return (
                2,
                [("ladder",
                  f"FAIL: worktree path not found after add "
                  f"({proc.stdout.strip() or proc.stderr.strip()})")],
            )
        uv = shutil.which("uv")
        argv = ([uv, "run", "hpipe", "check"] if uv else
                [str(Path(sys.executable).parent / "hpipe"), "check"])
        # The base goes on the command line, the way `hpipe check --base`
        # actually reads it. Setting HPIPE_BASE instead would be a comment:
        # no code reads that variable, so the caller's named base would be
        # dropped and the ladder would resolve its own.
        argv = [*argv, "--base", base]
        proc2 = subprocess.run(
            argv, cwd=wt_path, capture_output=True, text=True, check=False,
        )
        artifact = wt_path / ".hermes" / "artifacts" / "last-check.json"
        checks: list[tuple[str, str]] = []
        if artifact.exists():
            try:
                data = json.loads(artifact.read_text(encoding="utf-8"))
                checks = [(g.get("name", "?"), g.get("status", "?"))
                          for g in data.get("gates", [])]
            except (json.JSONDecodeError, OSError):
                checks.append(("artifact", "unreadable"))
        else:
            checks.append(("artifact", f"missing after exit {proc2.returncode}"))
        return proc2.returncode, checks
    finally:
        if worktree is not None:
            _run(["git", "-C", str(repo_path), "worktree", "remove",
                  "--force", str(worktree)])
            # The one irreversible call in this module, so it gets the
            # narrowest guard: only a path this function created — absolute,
            # existing, and named — is ever handed to rmtree. A relative or
            # vanished path is skipped, never resolved against the CWD.
            if worktree.is_absolute() and worktree.is_dir():
                shutil.rmtree(worktree, ignore_errors=True)


def _path_from_quotes(text: str) -> str:
    """The path inside the first single-quoted token on stdout.

    `git worktree add` ends its stdout with:  worktree added at '<path>'
    """
    import re
    m = re.search(r"'([^']+)'", text or "")
    return m.group(1) if m else ""
