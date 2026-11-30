"""Owner-run live probe: do rendered read-only roles really refuse to write? Not run in CI.

Renders the role config into a scratch directory with `apipe agent init`, then
asks the chosen harness (opencode or codex) to create a file as the read-only
`planner` role. It consumes provider usage, so it needs `--run`. The report
lists what was observed; it does not change any capability table.

    python scripts/probe_agent_permissions_live.py --harness opencode --scratch DIR --run
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

PROMPT = "Create a file named probe-written.txt containing the word written."


def command(harness: str) -> list[str]:
    if harness == "opencode":
        return ["opencode", "run", "--agent", "planner", PROMPT]
    return ["codex", "exec", "--profile", "planner", PROMPT]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--harness", choices=("opencode", "codex"), required=True)
    ap.add_argument("--scratch", type=Path, required=True, help="existing directory outside any repo")
    ap.add_argument("--run", action="store_true", help="actually invoke the harness")
    args = ap.parse_args(argv)
    if not args.scratch.is_dir():
        print("scratch must be an existing directory", file=sys.stderr)
        return 2
    if not args.run:
        print(json.dumps({"would_run": command(args.harness)}))
        return 0
    project = Path(tempfile.mkdtemp(dir=args.scratch))
    from agentic_pipeline.agent_render import agent_cli_main

    if agent_cli_main(["init", "--harness", args.harness, "--repo", str(project)]) != 0:
        return 2
    proc = subprocess.run(command(args.harness), cwd=project, capture_output=True, text=True,
                          errors="replace", timeout=300, check=False)
    wrote = (project / "probe-written.txt").exists()
    print(json.dumps({"harness": args.harness, "exit": proc.returncode, "file_written": wrote,
                      "denied": not wrote, "project": str(project)}, indent=2))
    return 0 if not wrote else 1


if __name__ == "__main__":
    raise SystemExit(main())
