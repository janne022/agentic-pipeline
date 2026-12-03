"""worktrees — `apipe worktrees`: list git worktrees, classify, optionally prune.

Status per non-main worktree: ``prunable`` (git reports the directory gone),
``dirty`` (uncommitted or untracked changes; wins over merged), ``merged``
(branch head is a proper ancestor of ``origin/<base>``, or ``gh`` says the
branch's PR is MERGED; a missing or failing ``gh`` is unknown, never merged) or
``active``. A branch whose head equals the ``origin/<base>`` tip (e.g. freshly
created) counts as merged only when ``gh`` reports its PR MERGED.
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
import shutil
import subprocess
import sys
from pathlib import Path


def _git(args: list[str], cwd: Path | str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8")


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


def _gh_pr_state(branch: str, cwd: Path) -> str | None:
    """PR state for ``branch`` via gh, or None when gh is absent or fails."""
    if shutil.which("gh") is None:
        return None
    try:
        res = subprocess.run(
            ["gh", "pr", "view", branch, "--json", "state"],
            cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        if res.returncode != 0:
            return None
        return json.loads(res.stdout).get("state")
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        return None


def _is_merged(entry: dict, main: Path, base: str, use_gh: bool) -> bool:
    ref = f"refs/remotes/origin/{base}"
    tip = _git(["rev-parse", "--verify", "-q", ref], main)
    if entry["head"] and tip.returncode == 0:
        # A head equal to the base tip is trivially an ancestor (a fresh branch),
        # so the ancestor check proves nothing there; only gh can say MERGED.
        at_tip = tip.stdout.strip() == entry["head"]
        if not at_tip and _git(["merge-base", "--is-ancestor", entry["head"], ref], main).returncode == 0:
            return True
    if use_gh and entry["branch"]:
        return _gh_pr_state(entry["branch"], main) == "MERGED"
    return False


def classify(entry: dict, main: Path, base: str, use_gh: bool = True) -> str:
    path = Path(entry["path"])
    if entry["prunable"] or not path.is_dir():
        return "prunable"
    st = _git(["status", "--porcelain"], path)
    if st.returncode != 0 or st.stdout.strip():
        return "dirty"
    if _is_merged(entry, main, base, use_gh):
        return "merged"
    return "active"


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
        items.append({
            "path": e["path"],
            "branch": e["branch"],
            "head": e["head"],
            "status": classify(e, main, base, use_gh),
            "removed": False,
            "note": "",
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
    return (f"{len(items)} worktrees: {n('active')} active, {n('merged')} merged, "
            f"{n('dirty')} dirty, {n('prunable')} prunable; removed {removed}")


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
        print(f"{i['status']:9} {i['branch'] or '(detached)'}  {i['head'][:10]}  {i['path']}{extra}")
    for w in report["warnings"]:
        print(f"warning: {w}")
    print(report["summary"])
    return 0
