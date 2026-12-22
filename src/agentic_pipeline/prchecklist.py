"""pr-checklist gate: PR body must carry `## Requirements` and `## Acceptance`,
and a ready (non-draft) PR may not leave an acceptance checkbox unticked (#469).

Boxes in fenced code, in HTML comments and outside the acceptance section do not
count. There is no bypass marker: an item that cannot be ticked in this PR is
moved out of Acceptance. A fence or comment that is never closed hides nothing,
so a typo cannot switch the check off.

The body is read twice and an item found by either reading is open (#764):
`_loose_lines` pairs markers wherever they stand, `_strict_lines` only within
the quote or list item that opened them, which is how GitHub does it. Neither is
a Markdown parser. The second reading can only add items to the first.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .g0 import Violation

_QUOTE = r"[ \t]*(?:>[ \t]*)*"
_MARKER = r"(?:[-*+]|\d{1,9}[.)])"
_BOX = r"\[[ \t]\](?:[ \t]+(.*))?$"
# Quote markers and list markers may be stacked in front of the last marker.
_PREFIX = rf"[ \t]*(?:(?:>|{_MARKER}[ \t])[ \t]*)*"
_UNTICKED = re.compile(rf"^{_PREFIX}{_MARKER}[ \t]+{_BOX}")
# A marker with nothing after it, whose box is on the next line.
_BARE = re.compile(rf"^{_PREFIX}{_MARKER}[ \t]*$")
_NEXT_LINE_BOX = re.compile(rf"^{_QUOTE}{_BOX}")
# A backtick fence's info string cannot hold a backtick (that is inline code).
_FENCE = re.compile(rf"^([ \t]*)(?:>[ \t]*)*(?:{_MARKER}[ \t]+)?(`{{3,}}(?=[^`]*$)|~{{3,}})")
_COMMENT = re.compile(rf"^{_QUOTE}<!--")
_HEADING = re.compile(r"^(#{1,6})(?:\s|$)")
_ACCEPTANCE = re.compile(r"^#{2,3}\s+.*acceptance", re.I)
_ITEM_CHARS = 80
_LISTED = 10

# The block starts of the strict reading, matched after the containers are removed.
_QUOTE_START = re.compile(r" {0,3}> ?")
_ITEM_START = re.compile(r" {0,3}(?:[-*+]|(\d{1,9})[.)])(?= |$)")
_BREAK = re.compile(r" {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$")
# Under a paragraph this makes a heading; otherwise a lone `-` is an empty list item.
_UNDERLINE = re.compile(r" {0,3}(?:=+|-+)[ \t]*$")
_ATX = re.compile(r" {0,3}#{1,6}(?: |$)")
_FENCE_START = re.compile(r" {0,3}(`{3,}(?=[^`]*$)|~{3,})")
_COMMENT_START = re.compile(r" {0,3}<!--")
# HTML blocks: (start, end). `None` ends at a blank line.
_HTML = [
    (re.compile(r" {0,3}<(?:pre|script|style|textarea)(?=[ >]|$)", re.I),
     re.compile(r"</(?:pre|script|style|textarea)>", re.I)),
    (re.compile(r" {0,3}<\?"), re.compile(r"\?>")),
    (re.compile(r" {0,3}<!\[CDATA\["), re.compile(r"\]\]>")),
    (re.compile(r" {0,3}<![A-Za-z]"), re.compile(r">")),
    (re.compile(
        r" {0,3}</?(?:address|article|aside|base|basefont|blockquote|body|caption|center|col|"
        r"colgroup|dd|details|dialog|dir|div|dl|dt|fieldset|figcaption|figure|footer|form|frame|"
        r"frameset|h[1-6]|head|header|hr|html|iframe|legend|li|link|main|menu|menuitem|nav|"
        r"noframes|ol|optgroup|option|p|param|search|section|summary|table|tbody|td|tfoot|th|"
        r"thead|title|tr|track|ul)(?=[ >]|/>|$)", re.I), None),
]
# Any other complete tag alone on its line; it cannot interrupt a paragraph.
_LONE_TAG = re.compile(
    r""" {0,3}(?:<[A-Za-z][A-Za-z0-9-]*(?: +[A-Za-z_:][\w.:-]*(?: *= *(?:[^ "'=<>`]+|'[^']*'|"[^"]*"))?)*"""
    r""" */?>|</[A-Za-z][A-Za-z0-9-]* *>) *$""")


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


def _loose_lines(text: str):
    """(line number, line, may end the section); markers pair across containers."""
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
            yield i + 1, lines[i], True
            i += 1
        else:
            i = end + 1


def _rule(rest: str, paragraph: bool) -> bool:
    """A thematic break, or a setext underline under a paragraph."""
    return bool(_BREAK.match(rest) or paragraph and _UNDERLINE.match(rest))


def _continued(line: str, stack: list[int]) -> tuple[int, str]:
    """(how many open containers `line` continues, the rest of the line).

    A container is the content width of a list item, or 0 for a block quote.
    """
    for depth, width in enumerate(stack):
        if width:
            if line.startswith(" " * width):
                line = line[width:]
            elif line.strip():
                return depth, line
            else:
                line = ""
        else:
            quote = _QUOTE_START.match(line)
            if not quote:
                return depth, line
            line = line[quote.end():]
    return len(stack), line


def _opened(rest: str, paragraph: bool) -> tuple[list[int], str]:
    """The containers that start on this line, and what follows them."""
    new: list[int] = []
    while not _rule(rest, paragraph):
        quote = _QUOTE_START.match(rest)
        if quote:
            new.append(0)
            rest = rest[quote.end():]
        else:
            item = _ITEM_START.match(rest)
            if not item:
                break
            tail = rest[item.end():]
            content = tail.lstrip(" ")
            # An empty item, or a number other than 1, does not interrupt a paragraph.
            if paragraph and (not content or item.group(1) not in (None, "1")):
                break
            spaces = len(tail) - len(content)
            if content and spaces <= 4:
                new.append(item.end() + spaces)
                rest = content
            else:  # empty, or the content is indented code
                new.append(item.end() + 1)
                rest = tail[1:]
        paragraph = False
    return new, rest


def _block(rest: str, paragraph: bool):
    """(ends on a line?, hides its lines?, ends on its first line?) or None."""
    fence = _FENCE_START.match(rest)
    if fence:
        marker = fence.group(1)
        closer = re.compile(rf" {{0,3}}{marker[0]}{{{len(marker)},}}[ \t]*$")
        return closer.match, True, False
    comment = _COMMENT_START.match(rest)
    if comment:  # `<!-->` closes itself
        return (lambda line: "-->" in line), True, "-->" in rest[comment.end() - 2:]
    for start, stop in _HTML:
        if start.match(rest):
            if stop:
                return stop.search, False, bool(stop.search(rest))
            return (lambda line: not line.strip()), False, False
    if not paragraph and _LONE_TAG.match(rest):
        return (lambda line: not line.strip()), False, False
    return None


def _strict_lines(text: str):
    """(line number, line, may end the section); markers pair within their container.

    A fence or comment hides its lines only when it is closed inside the quote
    or list item that opened it. Otherwise, and inside HTML blocks, every line
    is shown and no `#` line ends the section.
    """
    lines = re.split(r"\r\n?|\n", text)  # Markdown's line ends, not `splitlines()`'s
    parsed = [line.expandtabs(4) for line in lines]
    stack: list[int] = []
    paragraph = empty_item = False
    i = 0
    while i < len(lines):
        depth, rest = _continued(parsed[i], stack)
        new, rest = _opened(rest, paragraph and depth == len(stack))
        blank = not rest.strip()
        starts_block = bool(_ATX.match(rest) or _BREAK.match(rest) or _block(rest, True))
        if paragraph and not new and not blank and not starts_block:
            depth = len(stack)  # lazy continuation line
        stack = stack[:depth] + new
        if empty_item and blank and not new:
            del stack[-1:]  # an item cannot start with two blank lines
        empty_item = blank and bool(new) and new[-1] != 0
        block = _block(rest, paragraph and not new)
        if block is None:
            yield i + 1, lines[i], True
            indented = rest.startswith("    ") and not paragraph
            paragraph = not (blank or indented or _ATX.match(rest) or _rule(rest, paragraph))
            i += 1
            continue
        ends, hides, closed = block
        last = i
        if not closed:
            for j in range(i + 1, len(lines)):
                depth, inner = _continued(parsed[j], stack)
                if depth < len(stack):
                    break
                last = j
                if ends(inner):
                    closed = True
                    break
        if not (hides and closed):
            for j in range(i, last + 1):
                yield j + 1, lines[j], False
        paragraph = False
        i = last + 1


def _open_boxes(lines):
    """(line number, item text) of every unticked box under an acceptance heading."""
    level = 0  # heading level of the open acceptance section, 0 outside one
    bare = 0  # number of the line before, when it holds a list marker only
    for number, line, may_end in lines:
        heading = _HEADING.match(line)
        if heading:
            depth = len(heading.group(1))
            if _ACCEPTANCE.match(line):
                level = min(level or depth, depth)
                continue
            if may_end:
                if depth <= level:
                    level = 0
                continue
        box = _UNTICKED.match(line)
        if not box and bare == number - 1:
            box = _NEXT_LINE_BOX.match(line)
        bare = number if _BARE.match(line) else 0
        if level and box:
            yield number, (box.group(1) or "").strip() or "(empty item)"


def _unticked_items(text: str) -> list[tuple[int, str]]:
    """The open items of both readings of the body, in line order."""
    found = dict(_open_boxes(_loose_lines(text)))
    found.update(_open_boxes(_strict_lines(text)))
    return sorted(found.items())


def _shortened(items: list[tuple[int, str]]) -> str:
    shown = [(n, t if len(t) <= _ITEM_CHARS else t[:_ITEM_CHARS - 3] + "...")
             for n, t in items[:_LISTED]]
    more = len(items) - len(shown)
    listed = "; ".join(f"- [ ] {t} (line {n})" for n, t in shown)
    return listed + (f"; (+{more} more)" if more else "")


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
