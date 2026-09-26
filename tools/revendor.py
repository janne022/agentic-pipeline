#!/usr/bin/env python3
"""Regenerate the committed `.hermes/pipeline/` from its generator.

`.hermes/pipeline/` is written by `vendor_pipeline()`: `run_gate.py` from
`RUN_GATE_TEMPLATE`, the flat modules from `src/`. The committed copy is what
the generated CI workflow executes, and
`test_committed_vendored_runner_matches_its_generator` compares the two
byte-for-byte. So a change to a docstring inside the template must be
re-emitted here rather than hand-edited into the vendored file — hand-editing
produces a tree the guard rejects, or worse, one that passes because the edit
was made in both places and the generator was left stale.

Usage:

    uv run python tools/revendor.py            # rewrite, report what changed
    uv run python tools/revendor.py --check    # report drift, change nothing
"""

from __future__ import annotations

import filecmp
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from hermes_pipeline.init import vendor_pipeline  # noqa: E402


def main() -> int:
    check_only = "--check" in sys.argv
    tree = Path(__file__).resolve().parent.parent
    committed = tree / ".hermes" / "pipeline"

    with tempfile.TemporaryDirectory() as raw:
        generated = Path(raw) / ".hermes" / "pipeline"
        generated.parent.mkdir(parents=True, exist_ok=True)
        vendor_pipeline(Path(raw))
        drifted = [
            name for name in sorted(p.name for p in generated.iterdir())
            if not (committed / name).exists()
            or not filecmp.cmp(generated / name, committed / name, shallow=False)
        ]
        if not drifted:
            print("no drift: committed .hermes/pipeline/ matches its generator")
            return 0
        print("drifted files:", ", ".join(drifted))
        if check_only:
            return 1
        for name in drifted:
            target = committed / name
            target.write_text(
                (generated / name).read_text(encoding="utf-8"), encoding="utf-8")
            print("rewrote", target.relative_to(tree))
        still = [
            name for name in drifted
            if not filecmp.cmp(generated / name, committed / name, shallow=False)
        ]
        print("post-write drift:", ", ".join(still) if still else "none")
        return 1 if still else 0


if __name__ == "__main__":
    sys.exit(main())
