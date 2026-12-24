#!/usr/bin/env python3
"""Harvest qa-judge verdict comments into data/review-findings/ (read-only on GitHub).

Online:  python scripts/harvest_review_findings.py [--repo OWNER/NAME]
Offline: python scripts/harvest_review_findings.py --offline comments.jsonl
Check:   python scripts/harvest_review_findings.py --missing-since YYYY-MM-DD
         (lists verdict comments without a findings block, exit 1 if any)
Rows of pull requests outside --min-pr..--max-pr are kept as they are. Where --out
has a labels.jsonl, the default starts at PR 269, raw.jsonl keeps the labelled
findings and every other finding goes to later.jsonl. A row of recovered.jsonl that a posted block of
its head now holds is dropped; one that may be in it is kept and marked (`split_posted`).
The offline fixture is JSON lines with id, html_url, issue_url, created_at, body
(the shape `gh api repos/OWNER/NAME/issues/comments` returns).
"""
from __future__ import annotations

import argparse
import datetime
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
    return [json.loads(ln) for ln in out.split("\n") if ln.strip()]


def _day(value: str) -> str:
    return datetime.date.fromisoformat(value).isoformat()


def _merge(paths: list[Path], rows: list[dict], pr_of, lo: int, hi: int) -> list[dict]:
    """The new rows plus the files' rows of pull requests outside the harvested range, by PR."""
    kept = [r for path in paths for r in rf.read_jsonl(path) if not lo <= pr_of(r) <= hi]
    return sorted(kept + rows, key=pr_of)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default="janne022/agentic-pipeline")  # g0:allow:secrets #265 repo slug, not a credential
    ap.add_argument("--offline", type=Path, help="JSONL of comments instead of calling gh")
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "review-findings")  # g0:allow:secrets #265 repo path, not a credential
    ap.add_argument("--min-pr", type=int, help="default: 269 beside a labels.jsonl, else 120")
    ap.add_argument("--max-pr", type=int, default=10**9)
    ap.add_argument("--missing-since", type=_day, help="only check for verdict comments without a findings block")
    args = ap.parse_args(argv)
    comments = rf.read_jsonl(args.offline) if args.offline else fetch(args.repo)
    if args.missing_since:
        missing = rf.blockless_verdicts(comments, args.missing_since)
        for m in missing:
            print(f"{m['findings_block']}: {m['created_at'][:10]} {m['url']}")
        print(f"verdict comments without a findings block since {args.missing_since}: {len(missing)}")
        return 1 if missing else 0
    labelled = {x["id"] for x in rf.read_jsonl(args.out / "labels.jsonl")}
    if args.min_pr is None:
        args.min_pr = 269 if labelled else 120
    rows = rf.read_jsonl(args.out / "recovered.jsonl")
    # A head stays recovered after its rows are superseded, so its summary comment is not read again.
    recovered = frozenset([(r["pr"], r["head"][:12]) for r in rows]
                          + [(v["pr"], v["head"]) for v in rf.read_jsonl(args.out / "verdicts.jsonl")
                             if v.get("findings_block") == "recovered"])
    verdicts, findings, followups, unparsed = rf.harvest(comments, args.min_pr, args.max_pr, recovered)
    kept, superseded, unsure = rf.split_posted(rows, verdicts, findings)
    if kept != rows:  # a block was posted after the import: the comment's findings replace the ones it holds
        rf.write_jsonl(args.out / "recovered.jsonl", kept)
    def merged(names: tuple[str, ...], rows: list[dict], pr_of=lambda r: r["pr"]) -> list[dict]:
        return _merge([args.out / f"{n}.jsonl" for n in names], rows, pr_of, args.min_pr, args.max_pr)

    every = merged(("raw", "later"), findings)
    rf.write_jsonl(args.out / "raw.jsonl", [f for f in every if not labelled or f["id"] in labelled])
    rf.write_jsonl(args.out / "later.jsonl", [f for f in every if labelled and f["id"] not in labelled])
    rf.write_jsonl(args.out / "verdicts.jsonl", merged(("verdicts",), verdicts))
    rf.write_jsonl(args.out / "followups.jsonl", merged(("followups",), followups))
    rf.write_jsonl(args.out / "unparsed.jsonl",
                   merged(("unparsed",), unparsed, lambda r: int(r["verdict"].split(".")[0])))
    print(f"verdicts={len(verdicts)} findings={len(findings)} followup_comments={len(followups)} "
          f"unparsed={len(unparsed)}")
    print(f"recovered rows superseded={superseded} ambiguous={unsure}")
    blocks = [v["findings_block"] for v in verdicts]
    print(f"structured_blocks={blocks.count('present')} missing={blocks.count('missing')} "
          f"invalid={blocks.count('invalid')} (missing/invalid use the heuristic parser)")
    for u in unparsed:
        print(f"unparsed: {u['verdict']} {u['url']} ({u['reason']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
