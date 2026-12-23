#!/usr/bin/env python3
"""Write findings recovered from a session log into data/review-findings/ (offline).

--rows: JSON lines, one finding per line in the `json findings` schema plus `head` (40 hex) and `at`.
--comments: the pull request comments, as `harvest_review_findings.py --offline` reads them.
--prs: JSON lines {"pr", "head", "commits": [sha]}, for example from
  gh api graphql --paginate -f query='query($endCursor:String){repository(owner:"O",name:"N"){
    pullRequests(first:50,after:$endCursor){pageInfo{hasNextPage endCursor}
    nodes{number headRefOid commits(first:100){nodes{commit{oid}}}}}}}'
    --jq '.data.repository.pullRequests.nodes[] | {pr:.number, head:.headRefOid, commits:[.commits.nodes[].commit.oid]}'
A finding is left out only when a posted block of its head holds it (`review_findings.split_posted`); one that may
be there is written with `maybe_posted_as`.
Writes recovered.jsonl and recovered-unmapped.jsonl (heads without one pull request; no text).
A `gate_note` added by hand to a row of recovered.jsonl (a reviewed allow marker) is kept.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from agentic_pipeline import review_findings as rf  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--rows", type=Path, required=True)
    ap.add_argument("--comments", type=Path, required=True)
    ap.add_argument("--prs", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=ROOT / "data" / "review-findings")
    args = ap.parse_args(argv)
    for path in (args.rows, args.comments, args.prs):
        if not path.is_file():
            ap.error(f"no such file: {path}")
    rows = rf.read_jsonl(args.rows)
    comments = rf.read_jsonl(args.comments)
    verdicts, posted, _, _ = rf.harvest(comments, 1, 10**9)
    found, unmapped, duplicates = rf.recover(rows, verdicts, rf.read_jsonl(args.prs), comments, posted)
    notes = {r["id"]: r["gate_note"] for r in rf.read_jsonl(args.out / "recovered.jsonl") if "gate_note" in r}
    found = [dict(f, gate_note=notes[f["id"]]) if f["id"] in notes else f for f in found]
    rf.write_jsonl(args.out / "recovered.jsonl", found)
    rf.write_jsonl(args.out / "recovered-unmapped.jsonl", unmapped)
    print(f"rows={len(rows)} recovered={len(found)} duplicates_of_posted_blocks={duplicates} "
          f"ambiguous={sum('maybe_posted_as' in f for f in found)} unmapped_reviews={len(unmapped)} without_round={sum(f['round'] is None for f in found)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
