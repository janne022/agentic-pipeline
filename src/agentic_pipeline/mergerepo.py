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
from pathlib import Path
from typing import Callable

from . import gh_run


def _noop_sleep(seconds: float) -> None:
    return None


def _run(*args, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(
        *args, capture_output=True, text=True, encoding="utf-8", check=False
    )


def _git(repo: Path | str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8", check=False
    )


def _gh(args: list[str]) -> subprocess.CompletedProcess:
    try:
        return gh_run.run(["gh", *args])
    except subprocess.TimeoutExpired as exc:  # both callers only read
        return subprocess.CompletedProcess(args, 124, "", gh_run.timeout_message(exc))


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
    root = workdir_root or Path(tempfile.mkdtemp(prefix="apipe-mc-"))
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


_OUTPUT_TAIL = 600


def _output_tail(*parts: object) -> str:
    """The end of a failed program's output, on one line, redacted before it is cut (#838)."""
    from .failure_handoff import redact  # here: it imports ci_verdict, which imports this module

    text = "\n".join(p.decode("utf-8", "replace") if isinstance(p, bytes) else str(p) for p in parts if p)
    return " | ".join(line.strip() for line in redact(text).splitlines() if line.strip())[-_OUTPUT_TAIL:]


def _gate_status(gate: dict) -> str:
    """A row's status; a FAIL carries the end of what the gate recorded."""
    status = gate.get("status", "?")
    if status != "FAIL":
        return status
    violations = gate.get("violations")
    tail = _output_tail(*violations) if isinstance(violations, list) else ""
    return f"{status}: {tail}" if tail else status


def _run_ladder_in_worktree(
    repo_path: Path,
    fetched_sha: str,
    base: str = "origin/main",
    gates: list[str] | None = None,
) -> tuple[int, list[tuple[str, str]]]:
    """Run `apipe check` against the PR's REAL diff, in a throwaway worktree.

    D-M1(d): the ladder must judge the diff a reviewer would judge, i.e.
    base...fetched-HEAD, not the local branch's latest guess at a base. A
    worktree at `fetched_sha` is created, `apipe check --diff-source
    base...fetched` is run inside it, and (exit_code, named-check lines)
    come back for the decision's evidence string.

    Returns exit_code from the ladder and a list of (gate_name, status)
    rows read from last-check.json; the artifact is the ladder's own
    record, which is the same file CI's runner writes, so the local read
    and the CI read cannot disagree.

    ``gates`` names the gates to run; None runs the whole plan (#838).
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
              f"judge a remembered base: {_output_tail(base_why)}")],
        )
    try:
        wt_dir = tempfile.mkdtemp(prefix="apipe-ml-")
        Path(wt_dir).rmdir()  # git wants to create the directory itself
        proc = _run(
            ["git", "-C", str(repo_path), "worktree", "add", "--detach",
             wt_dir, fetched_sha]
        )
        if proc.returncode != 0:
            return (
                2,
                [("ladder",
                  f"FAIL: worktree add failed: {_output_tail(proc.stderr)}")],
            )
        # The worktree path is the one THIS function made and handed to git
        # two lines above. Reading it back out of git's output was a parse
        # that never worked: `worktree added at '<path>'` goes to STDERR
        # (measured: stdout carries only `HEAD is now at <sha>`), so the
        # regex always found nothing, `Path("")` was the CWD, and the
        # `finally` rmtree'd it. The path we passed in is the path that
        # exists — no parsing, no guessing, nothing to fail.
        wt_path = Path(wt_dir)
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
                  f"({_output_tail(proc.stdout, proc.stderr)})")],
            )
        # Use this toolkit's installation, not the target checkout's uv
        # project (which may not even be Python).
        argv = [str(Path(sys.executable).parent / "apipe"), "check"]
        # The base goes on the command line, the way `apipe check --base`
        # actually reads it. Setting APIPE_BASE instead would be a comment:
        # no code reads that variable, so the caller's named base would be
        # dropped and the ladder would resolve its own.
        argv = [*argv, "--base", base, *(gates or [])]
        try:
            proc2 = subprocess.run(
                argv, cwd=wt_path, capture_output=True, check=False,
            )
        except OSError as exc:
            return 2, [("ladder", f"FAIL: cannot execute {argv[0]}: {exc}")]
        artifact = wt_path / ".apipe" / "artifacts" / "last-check.json"
        checks: list[tuple[str, str]] = []
        output = _output_tail(getattr(proc2, "stdout", None), getattr(proc2, "stderr", None))
        said = f": {output}" if output else ""
        if artifact.exists():
            try:
                data = json.loads(artifact.read_text(encoding="utf-8"))
                checks = [(g.get("name", "?"), _gate_status(g))
                          for g in data.get("gates", [])]
                errors = data.get("errors") or [(data.get("diff") or {}).get("error")]
                if not checks and any(errors):
                    checks.append(("ladder", f"FAIL: {_output_tail(*errors)}"))
            except (json.JSONDecodeError, OSError):
                checks.append(("artifact", f"unreadable{said}"))
        else:
            checks.append(("artifact", f"missing after exit {proc2.returncode}{said}"))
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
