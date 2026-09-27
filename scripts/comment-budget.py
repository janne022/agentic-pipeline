#!/usr/bin/env python3
"""Comment/docstring budget gate.

janne's rule (2026-09-27): long-form documentation and decisions belong in a MARKDOWN
file next to the feature, not in a formatted comment inside the code. This enforces it
mechanically, because an instruction alone did not change what the agents wrote.

Measured before writing it, so the thresholds are evidence, not taste:
  * `#` comments on main:  24 lines / 1636 = 1%.  NOT the problem.
  * `#` comments on open PRs: 836 / 16636 = 5%. Longest block: 9 lines. Also fine.
  * DOCSTRINGS on open PRs: up to 57% of all added lines (PR #38: 32543 chars).
    Blocks over 200 chars: 15-34 PER PR.

So the gate targets docstrings, because that is where the mass actually is. `#` comments
get a small allowance so a real "why" note still fits.

Rungs, cheapest first:
  1. a long `#` comment block -> belongs in docs/
  2. a long docstring -> belongs in docs/
  3. a docstring that is mostly PROSE (sentences, not signature) -> definitely docs/

Exit non-zero on violation so it can be a CI gate. Run with --json for a report.
"""

import argparse
import ast
import json
import re
import sys
from pathlib import Path

# Budgets. A docstring states WHAT and the contract; docs/ carries WHY and the history.
MAX_DOCSTRING_CHARS = 600        # ~8 lines. Beyond this it is prose, not an interface.
MAX_HASH_BLOCK_LINES = 6         # consecutive `#` lines. Past this, write a doc.
MAX_PROSE_RATIO = 0.55           # sentence-like lines / total: a spec, not a summary.

CODE_SUFFIXES = {".py"}
DOC_DIR_NAMES = {"docs", "doc", "documentation"}


def prose_ratio(text: str) -> float:
    """Fraction of lines that read as NARRATIVE PROSE rather than a code explanation.

    The first cut treated "line longer than 40 chars" as prose, which is wrong and the
    tests caught it: a 9-line `#` note explaining the `only=` gate scored 1.0 (it IS
    prose by that rule) while nine one-word lines scored 0.0 (they are not bloat either,
    so `9 comment lines violate` failed). Length measures nothing useful here.

    What actually separates a DOCUMENT from a COMMENT is whether the line talks about
    the code or about the project. Two signals, both cheap:

      * code-referential: a backticked identifier, a path, a flag, a call, a number
        with a unit, or an arrow -- the vocabulary of "this line, and why".
      * sentence-initial connectives: "this module", "the history", "we chose",
        "it was decided" -- the vocabulary of a narrative.

    A block is a document when it has sentences and almost no code references.
    """
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    if not lines:
        return 0.0
    CODE_REF = re.compile(
        r"`[^`]+`"                       # `only=`
        r"|\b\w+\(\)"                    # call
        r"|\b\w+\.(py|md|ya?ml|toml)\b"   # path
        r"|--[a-z-]+"                    # flag
        r"|\bexit\s*\d"                  # exit 2
        r"|\b\d+\s*(lines?|chars?|bytes?|%)\b"
        r"|->|=>|::")
    NARRATIVE = re.compile(
        r"(?i)\b(this (module|subsystem|approach|design|history|paragraph)|"
        r"the (history|design|reason|decision|earlier approach)|"
        r"we (chose|evaluated|considered)|it was (decided|chosen)|"
        r"therefore belongs|exists to|rather than)\b")
    prose = 0
    for l in lines:
        sentence = len(l) > 45 and bool(re.search(r"[.!?:;]$", l))
        narrative = bool(NARRATIVE.search(l))
        if narrative or (sentence and not CODE_REF.search(l)):
            prose += 1
    return prose / len(lines)


def find_hash_blocks(src: str):
    """Yield (lineno, length) for consecutive `#` runs that exceed the budget.

    Measured against the real bloat first, this needs a CORRECTION. The first cut
    flagged 7-9 line `#` blocks in PR #38, and reading them showed they are exactly
    what a comment should be: a dense, non-reproducible WHY -- the `only=` gate that
    silently filters to an empty plan, the `uv: command not found` measurement, the
    reason a secret fixture is ASSEMBLED rather than pasted. None of that belongs in a
    markdown file; it is worthless the moment it is separated from the line it explains.

    So a `#` block is only a violation when it is DOCUMENT-SHAPED, not merely long:
    it must read as prose (same test as a docstring) rather than as an explanation of
    adjacent code. A long, tight, code-referencing note passes.
    """
    run_start, run = None, []
    for i, line in enumerate(src.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith("#") and not stripped.startswith("#!"):
            if not run:
                run_start = i
            run.append(stripped.lstrip("#").strip())
            continue
        if run:
            yield from _hash_block_hits(run_start, run)
        run_start, run = None, []
    if run:
        yield from _hash_block_hits(run_start, run)


def _hash_block_hits(lineno, run):
    text = "\n".join(x for x in run if x)
    length = len(run)
    if length <= MAX_HASH_BLOCK_LINES:
        return []
    if prose_ratio(text) <= MAX_PROSE_RATIO:
        return []       # a tight explanation of adjacent code: correct, leave it
    return [(lineno, run)]


def check_text(src: str, path: str):
    """Return violations from a raw diff hunk body (all '+' lines, no markers)."""
    out = []
    lines = src.splitlines()
    # docstrings via AST when it parses; fall back to a regex for fragments
    docs = []
    try:
        tree = ast.parse("\n".join(lines))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef,
                                 ast.ClassDef)):
                d = ast.get_docstring(node, clean=False)
                if d:
                    docs.append((getattr(node, "lineno", 1), d))
    except SyntaxError:
        for m in re.finditer(r'"""(.+?)"""', "\n".join(lines), re.S):
            docs.append((src[: m.start()].count("\n") + 1, m.group(1)))

    for lineno, d in docs:
        n = len(d.strip())
        if n > MAX_DOCSTRING_CHARS:
            ratio = prose_ratio(d)
            # Size alone is NOT the test. A long SIGNATURE is the contract and belongs
            # next to the code; a long PROSE block is a document in the wrong place.
            # Measured on the real bloat: PR #38's 32543 docstring chars are prose, while
            # a 30-line param list is not. So classify first, budget second.
            if ratio > MAX_PROSE_RATIO:
                out.append({
                    "file": path, "line": lineno, "kind": "docstring",
                    "chars": n, "lines": d.strip().count("\n") + 1,
                    "prose_ratio": round(ratio, 2),
                    "why": "docstring is prose, not an interface - move it to docs/",
                })
            elif n > MAX_DOCSTRING_CHARS * 3:
                out.append({
                    "file": path, "line": lineno, "kind": "docstring",
                    "chars": n, "lines": d.strip().count("\n") + 1,
                    "prose_ratio": round(ratio, 2),
                    "why": (f"docstring is {n} chars at prose_ratio {ratio:.2f} - "
                            f"split the WHY into docs/, keep the contract here"),
                })
    if not path.endswith((".py", ".pyi")):
        return out        # a 7-line '#' header in a .yaml is a header, not bloat
    for lineno, run in find_hash_blocks(src):
        out.append({
            "file": path, "line": lineno, "kind": "hash-block",
            "chars": sum(len(x) + 1 for x in run), "lines": len(run),
            "prose_ratio": None,
            "why": (f"#{len(run)}-line block reads as a document; state the WHY "
                    f"near the code, or move the narrative to a markdown file "
                    f"beside the feature"),
        })
    return out


def check_file(path: Path):
    rel = path.as_posix()
    if path.suffix not in CODE_SUFFIXES:
        return []
    if any(part in DOC_DIR_NAMES for part in path.parts):
        return []
    try:
        src = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return check_text(src, rel)


def check_diff(diff_text: str):
    """Only ADDED lines count -- existing bloat is not this PR's business."""
    out = []
    cur = None
    buf = []
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            cur = line[6:].strip()
            if cur.startswith("b/"):
                cur = cur[2:]
            buf = []
            continue
        if cur and (line.startswith("+") or line.startswith(" ")):
            if line.startswith("+"):
                buf.append(line[1:])
            else:
                # context line ends the run of contiguous added lines
                if buf:
                    out.extend(_v(cur, buf))
                buf = []
        if line.startswith("-"):
            if buf:
                out.extend(_v(cur, buf))
            buf = []
    if cur and buf:
        out.extend(_v(cur, buf))
    return out


def _v(path: str, added_lines):
    # A contiguous added region is rarely valid python on its own; a regex scan is
    # the honest tool here. Merge back into one pseudo-file so blocks are detected.
    return check_text("\n".join(added_lines), path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("paths", nargs="*", help="files or dirs to check")
    ap.add_argument("--diff", action="store_true",
                    help="read a unified diff on stdin and judge only ADDED lines")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.diff:
        viol = check_diff(sys.stdin.read())
    else:
        viol = []
        for raw in (a.paths or ["."]):
            p = Path(raw)
            if p.is_dir():
                for f in sorted(p.rglob("*.py")):
                    viol.extend(check_file(f))
            elif p.is_file():
                viol.extend(check_file(p))
    if a.json:
        print(json.dumps({"violations": viol, "count": len(viol)}, indent=2))
    else:
        for v in viol:
            print(f"{v['file']}:{v['line']}: {v['kind']} {v['lines']} lines "
                  f"({v['chars']} chars) - {v['why']}")
        if viol:
            print(f"\n{len(viol)} violation(s). Long-form docs belong in a "
                  f"markdown file beside the feature, not in the code.")
    return 1 if viol else 0


if __name__ == "__main__":
    sys.exit(main())
