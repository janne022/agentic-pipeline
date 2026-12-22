"""pr-checklist gate: PR body must carry `## Requirements` and `## Acceptance`,
and a ready (non-draft) PR may not leave an acceptance checkbox unticked (#469).

Boxes in fenced code, in HTML comments and outside the acceptance section do not
count. There is no bypass marker: an item that cannot be ticked in this PR is
moved out of Acceptance. A fence or comment that is never closed hides nothing,
so a typo cannot switch the check off.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .g0 import Violation

_QUOTE = r"[ \t]*(?:>[ \t]*)*"
_MARKER = r"(?:[-*+]|\d{1,9}[.)])"
_UNTICKED = re.compile(rf"^{_QUOTE}{_MARKER}[ \t]+\[[ \t]\](?:[ \t]+(.*))?$")
# A backtick fence's info string cannot hold a backtick (that is inline code).
_FENCE = re.compile(rf"^([ \t]*)(?:>[ \t]*)*(?:{_MARKER}[ \t]+)?(`{{3,}}(?=[^`]*$)|~{{3,}})")
_COMMENT = re.compile(rf"^{_QUOTE}<!--")
_HEADING = re.compile(r"^(#{1,6})(?:\s|$)")
_ACCEPTANCE = re.compile(r"^#{2,3}\s+.*acceptance", re.I)
_ITEM_CHARS = 80
_LISTED = 10


@dataclass
class ChecklistResult:
    violations: list[Violation] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def __iter__(self):
        return iter(self.violations)

    def __len__(self) -> int:
        return len(self.violations)


def _closing_line(lines: list[str], start: int, opener: re.Match[str]) -> int | None:
    """Index of the line that closes the fence opened on `lines[start]`."""
    indent, fence = opener.group(1), opener.group(2)
    closer = re.compile(rf"^([ \t]*)(?:>[ \t]*)*{fence[0]}{{{len(fence)},}}[ \t]*$")
    for i in range(start + 1, len(lines)):
        m = closer.match(lines[i])
        if m and len(m.group(1)) <= len(indent) + 3:
            return i
    return None


def _visible_lines(text: str):
    """(line number, line) for the lines outside closed fences and comments."""
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        end = None
        if _COMMENT.match(lines[i]):
            start = lines[i].index("<!--") + 2  # `<!-->` closes itself
            if "-->" in lines[i][start:]:
                end = i
            else:
                end = next((j for j in range(i + 1, len(lines)) if "-->" in lines[j]), None)
        else:
            opener = _FENCE.match(lines[i])
            if opener:
                end = _closing_line(lines, i, opener)
        if end is None:
            yield i + 1, lines[i]
            i += 1
        else:
            i = end + 1


def _unticked_items(text: str) -> list[tuple[int, str]]:
    """(line number, item text) of every unticked box under an acceptance heading."""
    items: list[tuple[int, str]] = []
    level = 0  # heading level of the open acceptance section, 0 outside one
    for number, line in _visible_lines(text):
        heading = _HEADING.match(line)
        if heading:
            depth = len(heading.group(1))
            if _ACCEPTANCE.match(line):
                level = min(level or depth, depth)
            elif depth <= level:
                level = 0
            continue
        box = _UNTICKED.match(line) if level else None
        if box:
            items.append((number, (box.group(1) or "").strip() or "(empty item)"))
    return items


def _shortened(items: list[tuple[int, str]]) -> str:
    shown = [t if len(t) <= _ITEM_CHARS else t[:_ITEM_CHARS - 3] + "..." for _, t in items[:_LISTED]]
    more = len(items) - len(shown)
    return "; ".join(f"- [ ] {t}" for t in shown) + (f"; (+{more} more)" if more else "")


def check_pr_body(body: str | None, draft: bool = False) -> ChecklistResult:
    """Check the headings, then the acceptance boxes (case-insensitive).

    `draft` is True only when the caller knows the PR is a draft; an unknown
    state is treated as ready.
    """
    result = ChecklistResult()
    text = body or ""
    has_req = re.search(r"^#{2,3}\s+.*requirements", text, re.I | re.M) is not None
    has_acc = re.search(r"^#{2,3}\s+.*acceptance", text, re.I | re.M) is not None
    if not has_req:
        result.violations.append(
            Violation(
                "missing-heading",
                "PR_BODY",
                0,
                "PR body is missing a `## Requirements` heading",
                gate="pr-checklist",
            )
        )
    if not has_acc:
        result.violations.append(
            Violation(
                "missing-heading",
                "PR_BODY",
                0,
                "PR body is missing an `## Acceptance` heading",
                gate="pr-checklist",
            )
        )
    items = _unticked_items(text)
    if not items:
        return result
    listed = f"{len(items)} unticked acceptance item(s)"
    if draft:
        result.notes.append(
            f"draft PR: {listed}; marking it ready fails this gate: {_shortened(items)}"
        )
    else:
        result.violations.append(
            Violation(
                "unticked-acceptance",
                "PR_BODY",
                items[0][0],
                f"{listed} in a ready PR (tick what is verified, move the rest out of "
                f"Acceptance): {_shortened(items)}",
                gate="pr-checklist",
            )
        )
    return result
