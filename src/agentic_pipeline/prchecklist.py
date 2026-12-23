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

Both take time linear in the body. The second follows `_DEPTH` nested containers;
from a line that goes deeper it shows every line and lets none end the section.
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
# A marker whose item begins with a link definition: GitHub removes it, so the
# box on the next line begins the item.
_DEFINITION = re.compile(rf"^{_PREFIX}{_MARKER}[ \t]+\[[^\]]+\]:")
# A backtick fence's info string cannot hold a backtick (that is inline code).
_FENCE = re.compile(rf"^([ \t]*)(?:>[ \t]*)*(?:{_MARKER}[ \t]+)?(`{{3,}}(?=[^`]*$)|~{{3,}})")
_CLOSER = re.compile(r"^([ \t]*)(?:>[ \t]*)*(`{3,}|~{3,})[ \t]*$")
_COMMENT = re.compile(rf"^{_QUOTE}<!--")
_HEADING = re.compile(r"^(#{1,6})(?:\s|$)")
# `(?!\s)` keeps a long run of spaces linear and changes no match.
_REQUIREMENTS = re.compile(r"^#{2,3}\s+(?!\s).*requirements", re.I | re.M)
_ACCEPTANCE = re.compile(r"^#{2,3}\s+(?!\s).*acceptance", re.I | re.M)
_ITEM_CHARS = 80
_LISTED = 10
_DEPTH = 100  # nested containers the second reading follows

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


def _fence_ends(lines: list[str]) -> dict[int, int | None]:
    """For each line that opens a fence, the index of the line that closes it.

    Read from the end, keeping only the closers below that can still be the
    first match: one is dropped for a nearer one that is as long and no more
    indented. The kept ones differ in length or indent, so they stay few.
    """
    ends: dict[int, int | None] = {}
    below: dict[str, list[tuple[int, int, int]]] = {"`": [], "~": []}  # nearest first
    for i in range(len(lines) - 1, -1, -1):
        opener = _FENCE.match(lines[i])
        if opener:
            indent, fence = opener.groups()
            ends[i] = next((j for j, ind, size in below[fence[0]]
                            if size >= len(fence) and ind <= len(indent) + 3), None)
        closer = _CLOSER.match(lines[i])
        if closer:
            indent, fence = closer.groups()
            below[fence[0]] = [(i, len(indent), len(fence))] + [
                c for c in below[fence[0]] if c[2] > len(fence) or c[1] < len(indent)]
    return ends


def _loose_lines(text: str):
    """(line number, line, may end the section); markers pair across containers."""
    lines = text.splitlines()
    fences = _fence_ends(lines)
    comment_ends: list[int | None] = [None] * len(lines)  # the next line with `-->`
    following = None
    for i in range(len(lines) - 1, -1, -1):
        comment_ends[i] = following
        if "-->" in lines[i]:
            following = i
    i = 0
    while i < len(lines):
        if _COMMENT.match(lines[i]):
            start = lines[i].index("<!--") + 2  # `<!-->` closes itself
            end = i if "-->" in lines[i][start:] else comment_ends[i]
        else:
            end = fences.get(i)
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
    if not line.strip():  # continues every list item down to the first quote
        return (stack.index(0) if 0 in stack else len(stack)), ""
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


def _opened(rest: str, paragraph: bool, room: int) -> tuple[list[int], str] | None:
    """The containers that start on this line, and what follows them.

    None if the line starts more than `room` of them.
    """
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
        if len(new) > room:
            return None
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
    or list item that opened it. Otherwise, inside HTML blocks and from a line
    nested deeper than `_DEPTH`, every line is shown and no `#` line ends the
    section.
    """
    lines = re.split(r"\r\n?|\n", text)  # Markdown's line ends, not `splitlines()`'s
    parsed = [line.expandtabs(4) for line in lines]
    stack: list[int] = []
    paragraph = empty_item = False
    i = 0
    while i < len(lines):
        depth, rest = _continued(parsed[i], stack)
        opened = _opened(rest, paragraph and depth == len(stack), _DEPTH - depth)
        if opened is None:  # too deep to follow: nothing from here on is hidden
            for j in range(i, len(lines)):
                yield j + 1, lines[j], False
            return
        new, rest = opened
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
        bare = number if _BARE.match(line) or _DEFINITION.match(line) else 0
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
    has_req = _REQUIREMENTS.search(text) is not None
    has_acc = _ACCEPTANCE.search(text) is not None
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
