"""`hpipe handoff`: a bounded, read-only brief for the next session (#314 item 8).

Reads open PRs and issues (two `gh ... list` calls), git worktrees (no fetch,
no gh) and guard refusals from the activity ledger. See docs/handoff.md.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path

from . import activity_ledger, worktrees

DEFAULT_MAX_BYTES = 8000
MAX_SHAPE_CHARS = 120
MIN_MAX_BYTES = 200
LEDGER_TAIL_LINES = 2000
GH_TIMEOUT = 60

_CTRL = re.compile(r"[\x00-\x1f\x7f-\x9f  ]+")


def _default_runner(argv, cwd):
    return subprocess.run(
        argv, cwd=str(cwd), capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=GH_TIMEOUT,
    )


def _git(repo: Path, *args: str) -> str | None:
    try:
        res = subprocess.run(["git", *args], cwd=str(repo), capture_output=True, text=True,
                             encoding="utf-8", errors="replace", timeout=GH_TIMEOUT)
    except (OSError, subprocess.SubprocessError):
        return None
    return res.stdout.strip() if res.returncode == 0 else None


def _gh_list(runner, repo: Path, label: str, argv: list[str], errors: list[str]) -> list[dict]:
    try:
        res = runner(argv, repo)
    except (OSError, subprocess.SubprocessError) as exc:
        errors.append(f"{label}: {type(exc).__name__}: {exc}"[:200])
        return []
    if res.returncode != 0:
        msg = (res.stderr or "").strip().splitlines()
        errors.append(f"{label}: exit {res.returncode}: {msg[0] if msg else 'no output'}"[:200])
        return []
    try:
        data = json.loads(res.stdout)
    except ValueError:
        errors.append(f"{label}: bad JSON")
        return []
    if not isinstance(data, list):
        errors.append(f"{label}: unexpected JSON shape")
        return []
    return [d for d in data if isinstance(d, dict)]


def _refusals(repo: Path) -> list[dict]:
    runs = repo / ".hermes" / "runs"
    counts: dict[str, Counter] = {}
    if runs.is_dir():
        for path in sorted(runs.glob("*.jsonl")):
            try:
                entries = activity_ledger.read_tail(path, LEDGER_TAIL_LINES)
            except OSError:
                continue
            for e in entries:
                rid = e.get("rule_id")
                if not isinstance(rid, str) or not rid:
                    continue
                shape = e.get("command_shape")
                shape = shape if isinstance(shape, str) else "?"
                counts.setdefault(rid, Counter())[shape[:MAX_SHAPE_CHARS]] += 1
    out = [
        {"rule_id": rid, "count": sum(c.values()),
         "top_shapes": [{"shape": s, "count": n}
                        for s, n in sorted(c.items(), key=lambda kv: (-kv[1], kv[0]))[:3]]}
        for rid, c in counts.items()
    ]
    out.sort(key=lambda r: (-r["count"], r["rule_id"]))
    return out


def collect(repo, *, base: str = "main", runner=None) -> dict:
    repo = Path(repo)
    runner = runner or _default_runner
    errors: list[str] = []
    prs_raw = _gh_list(
        runner, repo, "gh pr list",
        ["gh", "pr", "list", "--state", "open", "--limit", "50", "--json",
         "number,title,headRefName,headRefOid,isDraft,url"], errors)
    issues_raw = _gh_list(
        runner, repo, "gh issue list",
        ["gh", "issue", "list", "--state", "open", "--limit", "50", "--json",
         "number,title,labels"], errors)
    wts: list[dict] = []
    try:
        report = worktrees.collect(repo, base, fetch=False, use_gh=False)
        wts = [{"path": w["path"], "branch": w["branch"], "head": w["head"], "status": w["status"]}
               for w in report["worktrees"]]
    except RuntimeError as exc:
        errors.append(f"worktrees: {exc}"[:200])
    return {
        "repo": str(repo),
        "base": base,
        "branch": _git(repo, "rev-parse", "--abbrev-ref", "HEAD") or "?",
        "head": _git(repo, "rev-parse", "HEAD") or "?",
        "prs": [{"number": p.get("number"), "title": p.get("title") or "",
                 "branch": p.get("headRefName") or "", "head_sha": p.get("headRefOid") or "",
                 "draft": bool(p.get("isDraft"))} for p in prs_raw],
        "issues": [{"number": i.get("number"), "title": i.get("title") or ""} for i in issues_raw],
        "worktrees": wts,
        "refusals": _refusals(repo),
        "errors": errors,
    }


def _one(value) -> str:
    return _CTRL.sub(" ", str(value))


def _sections(brief: dict) -> list[tuple[str, list[str], str]]:
    prs = [f"- #{p['number']} {_one(p['title'])} ({_one(p['branch'])}, {_one(p['head_sha'])[:12]})"
           + (" [draft]" if p["draft"] else "") for p in brief["prs"]]
    issues = [f"- #{i['number']} {_one(i['title'])}" for i in brief["issues"]]
    wts = [f"- {_one(w['status'])} {_one(w['branch'])} {_one(w['head'])[:10]} {_one(w['path'])}"
           for w in brief["worktrees"]]
    refs = [f"- {_one(r['rule_id'])} {r['count']}: "
            + "; ".join(f"{_one(s['shape'])} ({s['count']})" for s in r["top_shapes"])
            for r in brief["refusals"]]
    errs = [f"- {_one(e)}" for e in brief["errors"]]
    secs = [
        ("Open PRs", prs, "none"),
        ("Open issues", issues, "none"),
        ("Worktrees", wts, "none"),
        ("Guard refusals", refs, "no refusals recorded"),
    ]
    if errs:
        secs.append(("Errors", errs, ""))
    return secs


def _assemble(header: list[str], secs, keep: list[int]) -> str:
    lines = list(header)
    for (title, items, empty), k in zip(secs, keep):
        lines += ["", f"## {title}"]
        if not items:
            lines.append(empty)
            continue
        lines += items[:k]
        if k < len(items):
            lines.append(f"... truncated ({len(items) - k} more)")
    return "\n".join(lines)


def render(brief: dict, max_bytes: int = DEFAULT_MAX_BYTES) -> str:
    header = [
        "# Handoff brief",
        f"repo: {_one(brief['repo'])}",
        f"branch: {_one(brief['branch'])}",
        f"head: {_one(brief['head'])[:12]}",
    ]
    secs = _sections(brief)
    keep = [len(items) for _, items, _ in secs]
    text = _assemble(header, secs, keep)
    while len(text.encode("utf-8")) > max_bytes and any(keep):
        i = max(range(len(keep)), key=lambda j: (keep[j], -j))
        keep[i] -= 1
        text = _assemble(header, secs, keep)
    data = text.encode("utf-8")
    if len(data) > max_bytes:
        text = data[:max_bytes].decode("utf-8", errors="ignore")
    return text


def handoff_main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="hpipe handoff", description="bounded next-session brief")
    ap.add_argument("--repo", default=".", type=Path)
    ap.add_argument("--base", default="main")
    ap.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES)
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args(argv)
    if args.max_bytes < MIN_MAX_BYTES:
        print(f"hpipe handoff: --max-bytes must be >= {MIN_MAX_BYTES}", file=sys.stderr)
        return 2
    if not args.repo.is_dir() or _git(args.repo, "rev-parse", "--git-dir") is None:
        print(f"hpipe handoff: not a git repository: {args.repo}", file=sys.stderr)
        return 2
    # look the runner up at call time so tests can monkeypatch it
    brief = collect(args.repo, base=args.base, runner=_default_runner)
    text = json.dumps(brief, indent=2) if args.json else render(brief, args.max_bytes)
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text + "\n")
    else:
        sys.stdout.buffer.write((text + "\n").encode("utf-8"))
        sys.stdout.buffer.flush()
    return 0
