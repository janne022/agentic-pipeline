#!/usr/bin/env python3
"""Measure the V0 UI rules against a real TSX corpus. Evidence, not a gate.

The four V0 rules (`ui-field-count`, `ui-native-confirm`,
`ui-icon-button-no-label`, `ui-list-no-empty-state`) are regex heuristics, so
the number that decides whether they can ever become blocking is the measured
noise rate on real code. This script produces that number and nothing else: it
is not a test, it is not on any gate ladder, and CI never runs it.

Both directions are measured, because a rule that never fires is
indistinguishable from a dead rule:

  false positives — run every real file through the rules as a full-file diff
      (the worst case: a real diff exposes fewer lines) and check each warning
      against an independent oracle that reads the whole file. A warning on a
      file that genuinely has the defect is a true positive; a warning on a
      compliant file is a false positive.

  detection — inject exactly one instance of each rule per file, rescan, and
      count how many files the rule caught.

Usage:

    uv run python tools/probe_v0_ui_noise.py <corpus-root> [<corpus-root> ...]
    uv run python tools/probe_v0_ui_noise.py ~/proj/web/src ~/other/frontend/src

Corpus roots are explicit arguments, never hardcoded: the same command on the
same roots prints the same table, which is what makes a number in a pull
request checkable. Duplicate files (identical content, e.g. the same worktree
checked out twice) are collapsed by content hash so a corpus is a set of
distinct files.
"""

from __future__ import annotations

import hashlib
import re
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agentic_pipeline.g0 import g0_scan  # noqa: E402

SUFFIXES = (".tsx", ".ts", ".jsx", ".js", ".mjs", ".cjs")
RULES = (
    "ui-field-count",
    "ui-native-confirm",
    "ui-icon-button-no-label",
    "ui-list-no-empty-state",
)

# --- independent oracle: whole-file checks, written against the rule's intent ---

_GUARD_RE = re.compile(
    r"\.length|\.size\b|isEmpty|\bEmpty[A-Z]|\bEmpty\b|NoResults|NoItems|NoData"
    r"|no\s+\w+\b[^<]{0,16}\b(?:yet|found|matches)\b",
    re.I,
)
_MAP_RE = re.compile(r"\.map\s*\(")
_JSX_RE = re.compile(r"<[A-Za-z]")
_CONTROL = r"<(?:input|select|textarea)\b"


def _has_collection_render(text: str) -> bool:
    """A `.map(` whose JSX is on the same line or on the lines it spans.

    Mirrors the rule's own detection so the oracle judges the empty-state
    question only, not whether a list is there at all.
    """
    lines = text.splitlines()
    for i, line in enumerate(lines):
        mapped = _MAP_RE.search(line)
        if mapped is None or line.strip().startswith(("//", "/*", "*", "<!--")):
            continue
        if _JSX_RE.search(line):
            return True
        for after in lines[i + 1 :]:
            if _JSX_RE.search(after):
                return True
            if re.search(r"[);]\s*$", line[mapped.end() :]) and not _JSX_RE.search(after):
                break
            line = after
    return False


def oracle_list_empty_state(text: str) -> bool:
    """True when a list render really has no empty-state path in the file.

    The guard search skips comment text, so an empty-state marker written
    inside a `//` comment does not count as handling — the same rule the gate
    applies.
    """
    if not _has_collection_render(text):
        return False
    for line in text.splitlines():
        code = line.split("//")[0]
        if _GUARD_RE.search(code):
            return True  # a guard exists -> the file is compliant
    return False


def oracle_icon_button(text: str) -> bool:
    """True when the file really contains an unlabelled icon-only button."""
    for m in re.finditer(r"<button\b([^>]*)>(.*?)</button>", text, re.DOTALL):
        opening, body = m.group(1), m.group(2)
        if re.search(r"aria-label(?:ledby)?\s*=", opening):
            continue
        if "sr-only" in body:
            continue
        inner = re.sub(r"<[^<>]*>", " ", body)
        if inner.strip():
            continue
        children = re.findall(r"<([\w.]+)", body)
        if children and all(
            c.lower() == "svg" or c.lower().endswith(("icon", "icons")) for c in children
        ):
            return True
    return False


def oracle_field_count(text: str) -> bool:
    """True when the file really has a form-like region with > 8 controls.

    Counts the controls of every form-like region in the whole file, the way a
    reviewer reading the file would. Controls after a region's closing tag on
    the same line belong to what follows, exactly as the rule now requires.
    """
    stack: list[tuple[str, int]] = []
    counts: list[int] = []
    for line in text.splitlines():
        pos = 0
        while pos < len(line):
            opened = re.search(
                r"<form\b|role\s*=\s*[\"']dialog[\"']|<\w*(?:Dialog|Modal|Sheet|Drawer)\b",
                line[pos:],
            )
            closed = re.search(r"<\s*/\s*(\w+)\s*>", line[pos:])
            if opened and (not closed or opened.start() < closed.start()):
                tag = opened.group(0)
                inner = line[pos : pos + closed.start()] if closed else line[pos:]
                stack.append((tag.lower(), len(re.findall(_CONTROL, inner))))
                pos += opened.end()
                continue
            inside = line[pos : pos + closed.start()] if closed else line[pos:]
            if stack:
                stack[-1] = (stack[-1][0], stack[-1][1] + len(re.findall(_CONTROL, inside)))
            if closed:
                tag = closed.group(1).lower()
                for depth in range(len(stack) - 1, -1, -1):
                    if stack[depth][0].lstrip("<").startswith(tag):
                        counts.append(stack.pop(depth)[1])
                        break
            pos = len(line) if not closed else pos + closed.end()
    counts += [count for _, count in stack]
    return any(count > 8 for count in counts)


def oracle_native_confirm(text: str) -> bool:
    return bool(re.search(r"\bwindow\.confirm\s*\(|(?<![.\w])alert\s*\(", text))


ORACLES = {
    "ui-list-no-empty-state": oracle_list_empty_state,
    "ui-icon-button-no-label": oracle_icon_button,
    "ui-field-count": oracle_field_count,
    "ui-native-confirm": oracle_native_confirm,
}

# --- injection: exactly one instance of each rule, appended to a real file ---

INJECTIONS = {
    "ui-field-count": [
        "function __ProbeForm() {",
        "  return (",
        "    <form onSubmit={save}>",
        *(
            f'      <input name="p{i}" />'
            for i in range(9)
        ),
        "    </form>",
        "  )",
        "}",
    ],
    "ui-native-confirm": [
        "function __ProbeConfirm(onDelete) {",
        "  if (!window.confirm('Delete this item?')) return;",
        "  onDelete()",
        "}",
    ],
    "ui-icon-button-no-label": [
        "function __ProbeIconButton({ onDelete }) {",
        "  return (",
        '    <button type="button" onClick={onDelete}>',
        "      <TrashIcon />",
        "    </button>",
        "  )",
        "}",
    ],
    "ui-list-no-empty-state": [
        "function __ProbeList({ rows }) {",
        "  return <ul>{rows.map((r) => <li key={r.id}>{r.k}</li>)}</ul>;",
        "}",
    ],
}


def as_diff(path: str, lines: list[str]) -> str:
    out = [
        f"diff --git a/{path} b/{path}",
        f"--- a/{path}",
        f"+++ b/{path}",
        f"@@ -0,0 +1,{len(lines)} @@",
    ]
    out += [f"+{ln}" for ln in lines]
    return "\n".join(out) + "\n"


def corpus(roots: list[Path]) -> list[Path]:
    """Distinct files by content hash — a worktree checked out twice is one file."""
    seen: dict[str, Path] = {}
    duplicates = 0
    for root in roots:
        if not root.is_dir():
            print(f"  (skipped missing root: {root})", file=sys.stderr)
            continue
        for path in sorted(root.rglob("*")):
            if path.suffix not in SUFFIXES or "node_modules" in path.parts:
                continue
            digest = hashlib.sha256(path.read_bytes()).hexdigest()
            if digest in seen:
                duplicates += 1
                continue
            seen[digest] = path
    print(f"corpus: {len(seen)} distinct JS/TS files ({duplicates} duplicate copies collapsed)")
    return list(seen.values())


def main(argv: list[str]) -> int:
    roots = [Path(a).expanduser() for a in argv[1:]]
    if not roots:
        print(__doc__)
        return 2
    files = corpus(roots)
    if not files:
        print("no corpus found", file=sys.stderr)
        return 1

    false_positives: Counter[str] = Counter()
    true_positives: Counter[str] = Counter()
    fired: Counter[str] = Counter()
    detected: Counter[str] = Counter()
    fp_detail: list[tuple[str, str, int]] = []
    total_lines = 0

    for path in files:
        text = path.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        total_lines += len(lines)
        res = g0_scan(as_diff(path.name, lines), stacks=["node"])
        for v in res.warnings:
            fired[v.rule] += 1
            oracle = ORACLES.get(v.rule)
            if oracle is None or oracle(text):
                true_positives[v.rule] += 1
            else:
                false_positives[v.rule] += 1
                fp_detail.append((v.rule, str(path), v.line))

        for rule, injection in INJECTIONS.items():
            probe = as_diff(path.name, lines + injection)
            if any(w.rule == rule for w in g0_scan(probe, stacks=["node"]).warnings):
                detected[rule] += 1

    n = len(files)
    print(f"presented as full-file diffs; {total_lines} lines scanned\n")
    header = f"{'rule':26s} {'fires':>7s} {'true':>6s} {'FALSE-POS':>11s} {'detected':>9s}"
    print(header)
    print("-" * len(header))
    for rule in RULES:
        print(
            f"{rule:26s} {fired[rule]:7d} {true_positives[rule]:6d} "
            f"{false_positives[rule]:11d} {detected[rule]:9d}"
        )
    total_fp = sum(false_positives.values())
    total_fires = sum(fired.values())
    print(
        f"\nfalse positives: {total_fp}/{total_fires} warnings on compliant files "
        f"({n} files) — detection: "
        + ", ".join(f"{rule} {detected[rule]}/{n}" for rule in RULES)
    )
    for rule, path, line in fp_detail:
        print(f"  FALSE POSITIVE {rule} -> {path}:{line}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
