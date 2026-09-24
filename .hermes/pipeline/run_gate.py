#!/usr/bin/env python3
"""Vendored gate entry: run the generic gates and exit with the ladder code.

Usage: python .hermes/pipeline/run_gate.py [gate ...]
Self-contained: needs only pyyaml. No cross-repo imports.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent  # .hermes/pipeline -> repo root

sys.path.insert(0, str(HERE))

from runner import run_checks  # noqa: E402


def _diff() -> str:
    base = os.environ.get("GITHUB_BASE_REF")
    if base:
        subprocess.run(
            ["git", "fetch", "--no-tags", "--quiet", "origin", base],
            cwd=ROOT, check=False,
        )
        spec = f"origin/{base}...HEAD"
    else:
        spec = "HEAD~1...HEAD"  # push / local; empty diff on the first commit
    proc = subprocess.run(
        ["git", "diff", "--unified=0", spec],
        cwd=ROOT, capture_output=True, text=True,
    )
    return proc.stdout if proc.returncode == 0 else ""


def _pr_body():
    path = os.environ.get("GITHUB_EVENT_PATH")
    if not path:
        return None
    try:
        with open(path, encoding="utf-8") as fh:
            event = json.load(fh)
        body = (event.get("pull_request") or {}).get("body")
        return None if body is None else str(body)
    except (OSError, ValueError):
        return None


def main() -> int:
    gates = sys.argv[1:]
    return run_checks(
        ROOT, diff=_diff(), pr_body=_pr_body(),
        all_gates=bool(gates), only=gates or None,
    )


if __name__ == "__main__":
    sys.exit(main())
