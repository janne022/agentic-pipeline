"""Time a Claude Code hook command: median, min and p90 wall time in milliseconds.

    python scripts/bench_guard_hook.py --payload payload.json [--command CMD]
        [--cwd DIR] [-n 20] [--warmups 2]

``--command`` defaults to the installed-target hook command
(``agentic_pipeline.install_claude.hook_command()``), run under ``sh -c`` with
the payload on stdin; ``APIPE_HOME`` must point at a checkout with a ``.venv``.
Nothing is run but the command itself: no git commands of its own.
"""

from __future__ import annotations

import argparse
import statistics
import subprocess
import sys
import time
from pathlib import Path


def percentile(sorted_ms: list[float], fraction: float) -> float:
    index = min(len(sorted_ms) - 1, int(round(fraction * (len(sorted_ms) - 1))))
    return sorted_ms[index]


def bench(command: str, payload: str, cwd: Path | None, runs: int, warmups: int) -> list[float]:
    times = []
    for i in range(warmups + runs):
        start = time.perf_counter()
        subprocess.run(["sh", "-c", command], input=payload, text=True, capture_output=True,
                       cwd=cwd, timeout=300)
        elapsed = (time.perf_counter() - start) * 1000
        if i >= warmups:
            times.append(elapsed)
    return times


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--payload", type=Path, required=True, help="JSON file sent on stdin")
    parser.add_argument("--command", help="shell command (default: the installed hook command)")
    parser.add_argument("--cwd", type=Path, default=None)
    parser.add_argument("-n", "--runs", type=int, default=20)
    parser.add_argument("--warmups", type=int, default=2)
    args = parser.parse_args(argv)
    command = args.command
    if command is None:
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
        from agentic_pipeline import install_claude

        command = install_claude.hook_command()
    times = sorted(bench(command, args.payload.read_text(encoding="utf-8"), args.cwd,
                         args.runs, args.warmups))
    print(f"runs={len(times)} median={statistics.median(times):.1f} ms "
          f"min={times[0]:.1f} ms p90={percentile(times, 0.9):.1f} ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
