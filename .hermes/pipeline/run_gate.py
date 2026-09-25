#!/usr/bin/env python3
"""Vendored gate entry: run the generic gates and exit with the ladder code.

Usage: python .hermes/pipeline/run_gate.py [gate ...]
Self-contained: needs only pyyaml. No cross-repo imports.

The diff is NAMED, not guessed (card t_2f933f3c). HPIPE_DIFF_SOURCE is set by
the generated workflow; GITHUB_BASE_REF is the older CI convention and still
honoured. When neither names a diff, the base is resolved and printed — and
there is no HEAD~1 fallback, because on a single-commit branch that fallback
is right by accident and wrong on every other branch.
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


def _declared_source():
    """The diff the caller named, or None to resolve one."""
    named = os.environ.get("HPIPE_DIFF_SOURCE")
    if named:
        return named
    base = os.environ.get("GITHUB_BASE_REF")
    if base:
        subprocess.run(
            ["git", "fetch", "--no-tags", "--quiet", "origin", base],
            cwd=ROOT, check=False,
        )
        return f"refs/remotes/origin/{base}...HEAD"
    return None


def _read_diff():
    """Return (diff_text, receipt). Raises SystemExit(2) when the diff cannot
    be obtained — never returns a scannable empty string for a failed command.
    """
    spec = _declared_source()
    if spec:
        proc = subprocess.run(
            ["git", "diff", "--unified=0", spec],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        if proc.returncode != 0:
            print(f"vendored runner: `git diff --unified=0 {spec}` exited "
                  f"{proc.returncode}: {(proc.stderr or '').strip()}",
                  file=sys.stderr)
            print("no gate ran: the diff could not be obtained.", file=sys.stderr)
            raise SystemExit(2)
        receipt = {
            "state": "SCANNED", "source": "git", "declared": spec,
            "base": spec.split("...", 1)[0], "resolved_via": "--diff-source",
            "command": f"git diff --unified=0 {spec}", "returncode": 0,
        }
        return proc.stdout, receipt

    base = _resolve_base()
    spec = f"{base}...HEAD"
    proc = subprocess.run(
        ["git", "diff", "--unified=0", spec],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        print(f"vendored runner: `git diff --unified=0 {spec}` exited "
              f"{proc.returncode}: {(proc.stderr or '').strip()}",
              file=sys.stderr)
        print("no gate ran: the diff could not be obtained.", file=sys.stderr)
        raise SystemExit(2)
    receipt = {
        "state": "SCANNED", "source": "git", "base": base,
        "resolved_via": "origin/HEAD" if base else "unresolved",
        "command": f"git diff --unified=0 {spec}", "returncode": 0,
    }
    if not proc.stdout.strip():
        receipt["state"] = "EMPTY"
        receipt["state_reason"] = f"no changes against {base}"
        print(f"EMPTY (no changes against {base})", file=sys.stderr)
    else:
        print(f"base: {base}", file=sys.stderr)
        print(f"command: git diff --unified=0 {spec}", file=sys.stderr)
    return proc.stdout, receipt


def _resolve_base():
    """The target of origin/HEAD, or the first remote branch. No HEAD~1."""
    proc = subprocess.run(
        ["git", "symbolic-ref", "refs/remotes/origin/HEAD"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    if proc.returncode == 0 and proc.stdout.strip():
        target = proc.stdout.strip()
        check = subprocess.run(
            ["git", "rev-parse", "--verify", "--quiet", f"{target}^{{commit}}"],
            cwd=ROOT, capture_output=True, text=True, check=False,
        )
        if check.returncode == 0:
            return target.replace("refs/heads/", "").replace(
                "refs/remotes/", "")
    listing = subprocess.run(
        ["git", "for-each-ref", "--format=%(refname)", "refs/remotes"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    for ref in sorted(listing.stdout.split()):
        if ref == "refs/remotes/origin/HEAD":
            continue
        return ref.replace("refs/remotes/", "")
    print("vendored runner: could not resolve a base for the diff. Name it "
          "with HPIPE_DIFF_SOURCE=<ref-range> — there is no HEAD~1 fallback.",
          file=sys.stderr)
    raise SystemExit(2)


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


def _write_empty_artifact(receipt):
    """EMPTY still gets an artifact. A reader must never find a missing or
    green-looking artifact and conclude the ladder passed."""
    out = ROOT / ".hermes" / "artifacts" / "last-check.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(
        {"exit_code": 0, "gates": [], "stopped_early": False, "diff": receipt},
        indent=2, sort_keys=True,
    ))


def main() -> int:
    gates = sys.argv[1:]
    diff, receipt = _read_diff()
    if receipt.get("state") == "EMPTY":
        _write_empty_artifact(receipt)
        print("no gate ran: there is nothing to scan (EMPTY is not a pass).",
              file=sys.stderr)
        return 0
    return run_checks(
        ROOT, diff=diff, pr_body=_pr_body(),
        all_gates=bool(gates), only=gates or None, diff_receipt=receipt,
    )


if __name__ == "__main__":
    sys.exit(main())
