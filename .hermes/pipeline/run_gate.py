#!/usr/bin/env python3
"""Vendored gate entry: run the generic gates and exit with the ladder code.

Usage: python .hermes/pipeline/run_gate.py [gate ...]
Self-contained: needs only pyyaml. No cross-repo imports.

The logic lives in the sibling `gate_entry.py`, the same module `hpipe gate`
runs, so a vendored target and a target that pins a released wheel give the
same exit code and the same report. HPIPE_DIFF_SOURCE (set by the generated
workflow) names the diff; there is no HEAD~1 fallback.
"""

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent  # .hermes/pipeline -> repo root

sys.path.insert(0, str(HERE))

import gate_entry  # noqa: E402


if __name__ == "__main__":
    sys.exit(gate_entry.main(ROOT, sys.argv[1:]))
