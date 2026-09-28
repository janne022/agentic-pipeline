"""Live verification harness for `hpipe refactor rename` (card t_d8a19365).

Runs the card's acceptance commands against the real repository and prints
each command with its real exit code. No output is ever synthesized.

Run from the repo root:  uv run python scripts/verify_rename_live.py
"""

from __future__ import annotations

from pathlib import Path
import json
import subprocess
import sys

SYMBOL = "python:{service}/src/hermes_pipeline/g0.py#_pragma_reference"
NEW = "_allow_pragma_reference"


def run(label: str, argv: list[str]) -> int:
    print(f"\n=== {label} ===")
    print("$ " + " ".join(argv))
    proc = subprocess.run(argv, capture_output=True, text=True)
    sys.stdout.write(proc.stdout)
    if proc.stderr.strip():
        sys.stderr.write(proc.stderr)
    print(f"[exit={proc.returncode}]")
    return proc.returncode


def main() -> int:
    repo = Path.cwd()
    service = repo.name
    symbol = SYMBOL.format(service=service)

    codes: dict[str, int] = {}
    codes["graph"] = run("graph build", ["uv", "run", "hpipe", "graph", "build", "--repo", "."])

    print("\n=== dry run (default: must write nothing) ===")
    print(f"$ uv run hpipe refactor rename --repo . --symbol {symbol} --to {NEW}")
    dry = subprocess.run(
        ["uv", "run", "hpipe", "refactor", "rename", "--repo", ".",
         "--symbol", symbol, "--to", NEW],
        capture_output=True, text=True,
    )
    sys.stdout.write(dry.stdout)
    payload = json.loads(dry.stdout or "{}")
    print(f"[exit={dry.returncode}]")
    codes["dry_run"] = dry.returncode

    status = subprocess.run(
        ["git", "status", "--porcelain"], capture_output=True, text=True
    ).stdout
    print("\n=== git status --porcelain after the default run ===")
    print(status or "(empty)")
    codes["status_after_dry_run"] = 1 if status else 0

    print("\n=== planned edits ===")
    for edit in payload.get("edits", []):
        print(f"  {edit['file']}:{edit['line']}")
        print(f"    - {edit['before_text']}")
        print(f"    + {edit['after_text']}")
    print("  reported_only (never rewritten):")
    for row in payload.get("reported_only", []):
        print(f"    {row['file']}:{row['line']} [{row['kind']}] {row['text']}")
    for note in payload.get("notes", []):
        print(f"  note: {note}")
    codes["planned_edits"] = 0 if payload.get("edits") else 1

    codes["apply"] = run("--apply", [
        "uv", "run", "hpipe", "refactor", "rename", "--repo", ".",
        "--symbol", symbol, "--to", NEW, "--apply",
    ])

    codes["diff"] = run("git diff (only the identifier sites)", ["git", "diff"])
    codes["verify"] = run("post-apply verification", [
        "uv", "run", "hpipe", "refactor", "rename", "--repo", ".",
        "--symbol", symbol, "--to", NEW, "--dry-run",
    ])

    print("\n=== restoring the renamed file ===")
    subprocess.run(["git", "checkout", "--", "src/hermes_pipeline/g0.py"], check=False)
    subprocess.run(["git", "status", "--porcelain"], capture_output=True, text=True)

    print("\n=== summary ===")
    for name, code in codes.items():
        print(f"  {name}: {'OK' if code == 0 else 'FAIL'} (exit {code})")
    return 0 if all(c == 0 for c in codes.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
