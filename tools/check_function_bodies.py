#!/usr/bin/env python3
"""Per-function AST comparison against a ref, with an explicit verdict.

`check_no_behaviour_change.py` answers "did any executable code change in this
file". A reviewer also asks "in WHICH function", and a file-level answer
cannot tell a docstring edit from a logic edit inside a function that also
happens to have gained prose.

For every function and class in the file, this prints whether its body is
identical once the leading docstring is dropped. A function whose body differs
is listed by name so it can be read, not assumed.

Usage:

    uv run python tools/check_function_bodies.py [ref]
"""

from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

FILES = [
    "src/agentic_pipeline/diffsource.py",
    "src/agentic_pipeline/init.py",
]


def definitions(source: str) -> dict[str, str]:
    """AST dump per top-level definition, docstring removed."""
    out: dict[str, str] = {}
    for node in ast.parse(source).body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
            continue
        body = list(node.body)
        if (body and isinstance(body[0], ast.Expr)
                and isinstance(body[0].value, ast.Constant)
                and isinstance(body[0].value.value, str)):
            body = body[1:] or [ast.Pass()]
        out[node.name] = ast.dump(ast.Module(body=body, type_ignores=[]))
    return out


def main() -> int:
    ref = sys.argv[1] if len(sys.argv) > 1 else "origin/main"
    tree = Path(__file__).resolve().parent.parent
    changed: list[str] = []
    for name in FILES:
        before = subprocess.run(["git", "show", f"{ref}:{name}"], cwd=tree,
                                capture_output=True, text=True, check=False)
        if before.returncode != 0:
            print(f"{name}: not present at {ref} — skipped")
            continue
        old_defs = definitions(before.stdout)
        new_defs = definitions((tree / name).read_text(encoding="utf-8"))
        print(f"\n{name}")
        for fn in sorted(set(old_defs) | set(new_defs)):
            if fn not in old_defs:
                print(f"  {fn:<28} ADDED")
                changed.append(f"{name}:{fn}")
            elif fn not in new_defs:
                print(f"  {fn:<28} REMOVED")
                changed.append(f"{name}:{fn}")
            elif old_defs[fn] == new_defs[fn]:
                print(f"  {fn:<28} body identical")
            else:
                print(f"  {fn:<28} BODY CHANGED")
                changed.append(f"{name}:{fn}")
    print("\nbodies changed:", ", ".join(changed) if changed else "none")
    return 1 if changed else 0


if __name__ == "__main__":
    sys.exit(main())
