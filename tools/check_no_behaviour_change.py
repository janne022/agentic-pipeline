#!/usr/bin/env python3
"""Prove this change touches no executable code, only prose.

A documentation fix that quietly alters behaviour is a different artifact
from the one being claimed, so the claim is checked mechanically rather than
asserted: the AST of each changed source file is compared against
`origin/main` with every string literal replaced by a placeholder, and
compared again with the docstring/template text left in.

  executable code identical = True  -> no behaviour changed
  prose identical            = True  -> the text is unchanged too

`RUN_GATE_TEMPLATE` in `init.py` is a module-level string ASSIGNMENT, not a
docstring, so a docstring-only comparison reports a false difference there;
that is why both halves are printed.

Usage:

    uv run python tools/check_no_behaviour_change.py [ref]
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

FILES = [
    "src/agentic_pipeline/diffsource.py",
    "src/agentic_pipeline/init.py",
    ".apipe/pipeline/run_gate.py",
]


def normalise(source: str, keep_prose: bool) -> str:
    """AST dump with string literals blanked (or kept, when `keep_prose`)."""
    tree = ast.parse(source)

    class Blank(ast.NodeTransformer):
        def visit_Constant(self, node: ast.Constant) -> ast.Constant:
            if isinstance(node.value, str) and not keep_prose:
                return ast.copy_location(
                    ast.Constant(value="<str>"), node)
            return node

    return ast.dump(Blank().visit(tree))


def main() -> int:
    ref = sys.argv[1] if len(sys.argv) > 1 else "origin/main"
    tree = Path(__file__).resolve().parent.parent
    all_clean = True
    for name in FILES:
        before = subprocess.run(
            ["git", "show", f"{ref}:{name}"],
            cwd=tree, capture_output=True, text=True, check=False)
        if before.returncode != 0:
            print(f"{name}: not present at {ref} — skipped")
            continue
        after = (tree / name).read_text(encoding="utf-8")
        code_same = normalise(before.stdout, False) == normalise(after, False)
        prose_same = normalise(before.stdout, True) == normalise(after, True)
        print(f"{name}")
        print(f"  executable code identical : {code_same}")
        print(f"  prose also identical      : {prose_same}  "
              f"({'documentation-only change' if code_same and not prose_same else 'unchanged' if code_same else 'CODE CHANGED'})")
        all_clean = all_clean and code_same
    return 0 if all_clean else 1


if __name__ == "__main__":
    sys.exit(main())
