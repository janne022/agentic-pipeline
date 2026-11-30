#!/usr/bin/env python3
"""Harvest qa-judge verdict comments into data/review-findings/ (read-only on GitHub).

Online:  python scripts/harvest_review_findings.py [--repo OWNER/NAME]
Offline: python scripts/harvest_review_findings.py --offline comments.jsonl
The offline fixture is JSON lines with id, html_url, issue_url, created_at, body
(the shape `gh api repos/OWNER/NAME/issues/comments` returns).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agentic_pipeline import review_findings as rf  # noqa: E402

_JQ = ".[] | {id, html_url, issue_url, created_at, body}"


def fetch(repo: str) -> list[dict]:
    out = subprocess.run(
        ["gh", "api", "--paginate", f"repos/{repo}/issues/comments?per_page=100", "--jq", _JQ],
        check=True, capture_output=True, text=True, encoding="utf-8").stdout
    return [json.loads(ln) for ln in out.splitlines() if ln.strip()]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default="janne022/agentic-pipeline")  # g0:allow:secrets #265 repo slug, not a credential
    ap.add_argument("--offline", type=Path, help="JSONL of comments instead of calling gh")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "review-findings")  # g0:allow:secrets #265 repo path, not a credential
    ap.add_argument("--min-pr", type=int, default=120)
    ap.add_argument("--max-pr", type=int, default=268)
    args = ap.parse_args(argv)
    comments = rf.read_jsonl(args.offline) if args.offline else fetch(args.repo)
    verdicts, findings, followups, unparsed = rf.harvest(comments, args.min_pr, args.max_pr)
    rf.write_jsonl(args.out / "verdicts.jsonl", verdicts)
    rf.write_jsonl(args.out / "raw.jsonl", findings)
    rf.write_jsonl(args.out / "followups.jsonl", followups)
    rf.write_jsonl(args.out / "unparsed.jsonl", unparsed)
    print(f"verdicts={len(verdicts)} findings={len(findings)} followup_comments={len(followups)} "
          f"unparsed={len(unparsed)}")
    blocks = [v["findings_block"] for v in verdicts]
    print(f"structured_blocks={blocks.count('present')} missing={blocks.count('missing')} "
          f"invalid={blocks.count('invalid')} (missing/invalid use the heuristic parser)")
    for u in unparsed:
        print(f"unparsed: {u['verdict']} {u['url']} ({u['reason']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
