"""Explicit, read-only version inventory; no delegation capability is inferred.

Run with ``python -m agentic_pipeline.harness_inventory``. This executes only
the discovered CLIs' ``--version`` commands; it does not start agent sessions.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess

HARNESSES = ("codex", "opencode", "claude")


def inventory() -> list[dict[str, str | None]]:
    results = []
    for name in HARNESSES:
        path = shutil.which(name)
        row = {"harness": name, "path": path, "status": "missing",
               "version": None, "delegation": "unverified"}
        if path is not None:
            try:
                result = subprocess.run(
                    [path, "--version"], stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                    text=True, encoding="utf-8", errors="replace", timeout=5, check=False,
                )
                version = result.stdout.strip().splitlines()
                if result.returncode == 0 and version and re.search(r"\b\d+\.\d+", version[0]):
                    row.update(status="available", version=version[0][:200])
                else:
                    row["status"] = "error"
            except subprocess.TimeoutExpired:
                row["status"] = "timeout"
            except OSError:
                row["status"] = "error"
        results.append(row)
    return results


def main() -> None:
    print(json.dumps(inventory(), indent=2))


if __name__ == "__main__":
    main()
