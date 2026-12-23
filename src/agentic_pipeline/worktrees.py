"""worktrees — `apipe worktrees`: list git worktrees, classify, optionally prune.

Status per non-main worktree: ``prunable`` (git reports the directory gone),
``unreadable`` (something about it cannot be read), ``dirty`` (uncommitted or
untracked changes; wins over merged), ``merged``, ``no commits yet`` or
``active``. A clean worktree stopped in a rebase, am, bisect, merge,
cherry-pick or revert is ``active``, and its line names the operation.

Ancestry alone cannot tell a fresh branch from a fast-forwarded one: both heads
are in ``origin/<base>``. The branch's reflog can: a branch is ``merged`` when
its head is in ``origin/<base>`` and holds a commit that the reflog shows was
made on this branch (commit, cherry-pick, revert, am, merge commit or a rebase
that replayed commits) since it was last created or reset. It is also ``merged``
when ``gh`` says its PR is MERGED, its head is that PR's head or an ancestor of
it, and either the branch has such a commit, its head is the PR's head, or its
head is not in ``origin/<base>`` (squash). A MERGED PR that does not hold the
local head is an older one of the same branch name: the listing says so. A
missing or failing ``gh`` is unknown, never merged. Without that evidence a
head in ``origin/<base>`` is ``no commits yet`` and kept; this includes a branch
whose reflog is off or expired, and one whose commits were made elsewhere. A
detached head has no reflog: it is ``merged`` when a proper ancestor of
``origin/<base>``.

``--prune`` removes only ``merged`` and ``prunable`` ones, never with
``--force``, never the main checkout or the current working directory.

Without ``--prune`` the one side effect is ``git fetch origin <base>``; pass
``--no-fetch`` to skip it. In ``prune()``, when ``git worktree remove`` fails
for a prunable entry whose directory is gone, the fallback ``git worktree
prune`` drops every worktree entry whose directory is missing, not only the
listed ones.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path


class _Unreadable(Exception):
    """Something about a worktree cannot be read, so it must be kept."""


def _git(args: list[str], cwd: Path | str) -> subprocess.CompletedProcess:
    # Commit subjects and paths need not be UTF-8; a bad byte must not raise.
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


def _read(args: list[str], cwd: Path | str) -> str:
    """stdout of a git command that has to succeed for the worktree to be judged."""
    res = _git(args, cwd)
    if res.returncode != 0:
        raise _Unreadable(res.stderr.strip() or f"git {args[0]} failed")
    return res.stdout


# Reflog subjects of the entries that put a new commit on a branch.
_MADE_COMMIT = re.compile(
    r"^(?:commit(?: \([^)]*\))?|revert|am|cherry-pick(?!: fast-forward)): |^(?:merge|pull)\b.*: Merge made by ")
# A finished rebase made commits only when the new head is not the "onto" commit.
_REBASED = re.compile(r"^(?:rebase|pull)\b.*(?:\(finish\)|finished): \S+ onto ([0-9a-f]+)")
_NO_COMMITS_NOTE = ("kept: git shows no commit made on this branch "
                    "(fresh, or fast-forwarded without a reflog)")
_OLDER_PR_NOTE = ("an older PR with the same branch name was merged; "
                  "it is not known to hold this head")
# Files in a worktree's own git directory while an operation is unfinished.
_OPERATIONS = (("rebase-merge", "rebase or am"), ("rebase-apply", "rebase or am"), ("BISECT_LOG", "bisect"),
               ("MERGE_HEAD", "merge"), ("CHERRY_PICK_HEAD", "cherry-pick"), ("REVERT_HEAD", "revert"),
               ("sequencer", "cherry-pick or revert"))


def _norm(p: str | Path) -> str:
    return os.path.normcase(os.path.realpath(str(p)))


def _inside(child: str, parent: str) -> bool:
    return child != parent and child.startswith(parent.rstrip("/\\") + os.sep)


def resolve_main(repo: Path) -> Path:
    """Main worktree of the repo that contains ``repo`` (works from a linked worktree)."""
    flag = "--git-common-dir"
    res = _git(["rev-parse", flag], repo)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or "not a git repository")
    common = Path(res.stdout.strip())
    if not common.is_absolute():
        common = Path(repo) / common
    return common.parent if common.name == ".git" else common


def parse_porcelain(text: str) -> list[dict]:
    entries: list[dict] = []
    cur: dict | None = None
    for line in text.splitlines():
        if not line.strip():
            cur = None
            continue
        key, _, val = line.partition(" ")
        if key == "worktree":
            cur = {"path": val, "head": "", "branch": None, "prunable": False, "bare": False}
            entries.append(cur)
        elif cur is None:
            continue
        elif key == "HEAD":
            cur["head"] = val
        elif key == "branch":
            cur["branch"] = val[len("refs/heads/"):] if val.startswith("refs/heads/") else val
        elif key == "prunable":
            cur["prunable"] = True
        elif key == "bare":
            cur["bare"] = True
    return entries


def _gh_pr(branch: str, cwd: Path) -> tuple[str, str] | None:
    """(state, head sha) of ``branch``'s PR via gh, or None when gh is absent or fails."""
    if shutil.which("gh") is None:
        return None
    try:
        res = subprocess.run(
            ["gh", "pr", "view", branch, "--json", "state,headRefOid"],
            cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60,
        )
        if res.returncode != 0:
            return None
        data = json.loads(res.stdout)
        return data.get("state"), data.get("headRefOid")
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return None


def _is_ancestor(commit: str, ref: str, main: Path) -> bool:
    return _git(["merge-base", "--is-ancestor", commit, ref], main).returncode == 0


def _has_own_commits(main: Path, branch: str, head: str) -> bool:
    """True when ``head`` holds a commit the reflog shows was made on ``branch``.

    Entries older than the last re-creation or reset belong to earlier work.
    No reflog means no evidence, so False.
    """
    log = _read(["log", "-g", "--format=%H%x09%gs", f"refs/heads/{branch}", "--"], main)
    for line in log.splitlines():  # newest first
        sha, _, subject = line.partition("\t")
        if subject.startswith("branch: Reset to ") or (
                subject.startswith("reset: moving to ") and subject != "reset: moving to HEAD"):
            break
        rebased = _REBASED.match(subject)
        made = not sha.startswith(rebased[1]) if rebased else _MADE_COMMIT.match(subject) is not None
        if made and _is_ancestor(sha, head, main):
            return True
    return False


def _merge_status(entry: dict, main: Path, base: str, use_gh: bool) -> tuple[str, str]:
    """(``merged``, ``no commits yet`` or ``active``; note) for a clean worktree."""
    head, branch = entry["head"], entry["branch"]
    ref = f"refs/remotes/origin/{base}"
    tip = _git(["rev-parse", "--verify", "-q", ref], main)
    has_base = bool(head) and tip.returncode == 0
    in_base = False
    if has_base:
        res = _git(["merge-base", "--is-ancestor", head, ref], main)
        if res.returncode not in (0, 1):
            raise _Unreadable(res.stderr.strip() or "git merge-base failed")
        in_base = res.returncode == 0
    if not branch:
        # A head equal to the base tip is trivially an ancestor, so it proves nothing.
        return ("merged" if in_base and tip.stdout.strip() != head else "active"), ""
    own = _has_own_commits(main, branch, head)
    if in_base and own:
        return "merged", ""
    note = ""
    pr = _gh_pr(branch, main) if use_gh else None
    if pr and pr[0] == "MERGED":
        # A branch name can be used again: the PR speaks for this head only when
        # it holds it. A PR head that git does not have locally proves nothing.
        if not (pr[1] and (pr[1] == head or _is_ancestor(head, pr[1], main))):
            note = _OLDER_PR_NOTE
        elif own or pr[1] == head or (has_base and not in_base):
            return "merged", ""
    status = "no commits yet" if in_base and not own else "active"
    if status == "no commits yet":
        note = f"{_NO_COMMITS_NOTE}; {note}" if note else _NO_COMMITS_NOTE
    return status, note


def _in_progress(path: Path) -> str | None:
    """Name of the unfinished git operation in the worktree at ``path``, or None."""
    git_dir = Path(_read(["rev-parse", "--absolute-git-dir"], path).rstrip("\n"))
    for marker, operation in _OPERATIONS:
        try:
            os.lstat(git_dir / marker)  # not exists(): that hides read errors
        except FileNotFoundError:
            continue
        return operation
    return None


def _inspect(entry: dict, main: Path, base: str, use_gh: bool) -> tuple[str, str]:
    if "\ufffd" in entry["path"] + (entry["branch"] or ""):
        raise _Unreadable("its path or branch name is not UTF-8")
    path = Path(entry["path"])
    if entry["prunable"] or not path.is_dir():
        return "prunable", ""
    st = _git(["status", "--porcelain"], path)
    # git exits 0 when it cannot open a directory, and then cannot call it clean.
    if st.returncode != 0 or "could not open directory" in st.stderr:
        raise _Unreadable(st.stderr.strip() or "git status failed")
    operation = _in_progress(path)
    note = f"kept: {operation} in progress" if operation else ""
    if st.stdout.strip():
        return "dirty", note
    if operation:
        return "active", note
    return _merge_status(entry, main, base, use_gh)


def classify(entry: dict, main: Path, base: str, use_gh: bool = True) -> tuple[str, str]:
    """(status, note) of one worktree; a read failure keeps it and never raises."""
    try:
        return _inspect(entry, main, base, use_gh)
    except (_Unreadable, OSError, ValueError, subprocess.SubprocessError) as exc:
        reason = (str(exc).splitlines() or [type(exc).__name__])[0]
        return "unreadable", f"kept: cannot read this worktree: {reason}"


def collect(repo: Path, base: str, fetch: bool = True, use_gh: bool = True) -> dict:
    main = resolve_main(repo)
    if fetch:
        _git(["fetch", "origin", base], main)
    res = _git(["worktree", "list", "--porcelain"], main)
    if res.returncode != 0:
        raise RuntimeError(res.stderr.strip() or "git worktree list failed")
    entries = parse_porcelain(res.stdout)
    main_n = _norm(main)
    others = [e for e in entries if _norm(e["path"]) != main_n and not e["bare"]]
    items = []
    for e in others:
        status, note = classify(e, main, base, use_gh)
        items.append({
            "path": e["path"],
            "branch": e["branch"],
            "head": e["head"],
            "status": status,
            "removed": False,
            "note": note,
        })
    warnings = []
    for a in others:
        for b in others:
            if _inside(_norm(a["path"]), _norm(b["path"])):
                warnings.append(f"nested worktree: {a['path']} is inside {b['path']}")
    return {"main": str(main), "base": base, "worktrees": items, "warnings": warnings}


def prune(report: dict, cwd: Path | None = None) -> None:
    main = Path(report["main"])
    here = _norm(cwd or Path.cwd())
    for item in report["worktrees"]:
        if item["status"] not in ("merged", "prunable"):
            continue
        wt = _norm(item["path"])
        if here == wt or _inside(here, wt):
            item["note"] = "kept: current working directory"
            continue
        res = _git(["worktree", "remove", item["path"]], main)
        if res.returncode != 0 and item["status"] == "prunable" and not Path(item["path"]).exists():
            res = _git(["worktree", "prune"], main)
        if res.returncode != 0:
            item["note"] = "remove failed: " + res.stderr.strip()
            continue
        item["removed"] = True
        if item["branch"]:
            br = _git(["branch", "-d", item["branch"]], main)
            if br.returncode != 0:
                item["note"] = f"branch kept: {br.stderr.strip()}"


def summary_line(report: dict) -> str:
    items = report["worktrees"]

    def n(s: str) -> int:
        return sum(1 for i in items if i["status"] == s)

    removed = sum(1 for i in items if i["removed"])
    unreadable = f"{n('unreadable')} unreadable, " if n("unreadable") else ""
    return (f"{len(items)} worktrees: {n('active')} active, {n('merged')} merged, "
            f"{n('dirty')} dirty, {n('prunable')} prunable, {n('no commits yet')} no commits yet; "
            f"{unreadable}removed {removed}")


def worktrees_main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="apipe worktrees", description="list and prune git worktrees")
    p.add_argument("--repo", default=".")
    p.add_argument("--base", default="main")
    p.add_argument("--prune", action="store_true", help="remove merged and prunable worktrees")
    p.add_argument("--no-fetch", action="store_true", help="skip git fetch origin <base>")
    p.add_argument("--json", action="store_true")
    args = p.parse_args(argv)
    try:
        report = collect(Path(args.repo), args.base, fetch=not args.no_fetch)
    except RuntimeError as exc:
        print(f"apipe worktrees: {exc}", file=sys.stderr)
        return 2
    if args.prune:
        prune(report)
    report["summary"] = summary_line(report)
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    for i in report["worktrees"]:
        extra = f"  [{i['note']}]" if i["note"] else ""
        print(f"{i['status']:14} {i['branch'] or '(detached)'}  {i['head'][:10]}  {i['path']}{extra}")
    for w in report["warnings"]:
        print(f"warning: {w}")
    print(report["summary"])
    return 0
