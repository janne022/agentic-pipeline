"""Matching Gherkin steps to step definition patterns (part of #421).

Standard library only, plain data in and results out, so it is tested without
a build. Nothing here reads a repository file or the store.

What is understood, by the flavour of the step definition:

* ``cucumber`` (Cucumber.js): Cucumber expressions (plain text, ``{string}``,
  ``{int}``, ``{float}``, ``{word}``, ``{}``, optional text ``(s)``, alternation
  ``a/b``) and regular expressions (searched, not anchored, like Cucumber.js).
  The keyword does not matter.
* ``pytest-bdd``: a plain string (exact text), ``parsers.parse`` and
  ``parsers.cfparse`` (fields ``{name}``, ``{name:d}``, ``{name:f}``,
  ``{name:w}``), ``parsers.re`` (whole text). The keyword matters.
* ``behave``: a plain string is a ``parse`` pattern. ``given``/``when``/``then``
  care about the keyword, ``step`` does not.

Everything else is *not evaluated*, with a reason: a computed pattern, a custom
parameter type, a flag or syntax the engine below does not read, a pattern
that is too large. A step is never guessed: a definition that was not
evaluated and could match makes an unmatched step "unknown".

Threat model: a pattern and a step text come from the repository and must not
be able to hang the build. ``re`` is therefore never run on a pattern from the
repository, nor on a regular expression built from one (a backtracking engine
is exponential on shapes no list of refused patterns can enumerate). Every
pattern is parsed here into a small tree of a supported subset, compiled to a
Thompson NFA and simulated with a set of states, so one match costs at most
states x text length. The limits are ``MAX_PATTERN_CHARS``, ``MAX_STATES``
(after ``{m,n}`` is expanded), ``MAX_DEPTH``, ``MAX_TEXT_CHARS``, and per
build ``MAX_WORK`` for compiling the definitions and matching together: past
it the remaining definitions (in id order) are "not evaluated: limit reached"
and the remaining steps that need a pattern are "unknown" with the reason, in
the fixed order of the build. A plain text pattern is looked up, not
simulated. A step is simulated only against the definitions that can match it:
an index (built once per build, charged to the limit, linear in the definitions)
keeps for each definition one ``GRAM``-character piece of literal text every one
of its matches contains (the rarest of them), and a step goes to the definitions
whose piece it contains plus those with no such piece. The index only filters: a
definition it passes over could not have matched (text that ignores case is
compared folded; a step text the engine does not answer for bypasses it). What a
build costs is therefore the size of its input plus at most
``MAX_WORK`` units (measured at 0.2 to 0.9 microseconds a unit): the
definitions that were not evaluated are split off once per keyword, an answer
is kept for its ``(keyword, text)`` (``CACHE_LIMIT`` of them), and an unknown
or ambiguous step carries its first ``MAX_CANDIDATES`` candidates and the
total, never the list.

The supported subset of a regular expression: literals and escapes
(``\\t \\n \\r \\f \\v \\0 \\xHH \\uHHHH`` and escaped punctuation), ``.``,
character classes (ranges, ``\\d \\w \\s`` and their opposites), groups
(capturing, ``(?:...)`` and named), alternation, ``? * +`` and ``{m,n}`` (greedy
or lazy: the answer is the same, only whether the text matches is asked),
anchors ``^`` and ``$``. Look-around, back references, ``\\b``, inline flags,
possessive forms, ``{,n}`` and unescaped ``[`` or ``--``/``&&`` in a class
(read differently by JavaScript and Python) are not evaluated.

Semantics follow the tool a pattern comes from:

* Cucumber.js (``js``): searched, not anchored (a Cucumber expression is
  anchored); ``\\d``, ``\\w`` are ASCII, ``\\s`` is JavaScript's set; ``$`` is
  the end of the text; flag ``i`` only.
* ``parse``/``cfparse`` (and behave strings): the whole text, case-insensitive,
  Python's unicode ``\\d \\w \\s``.
* ``parsers.re`` and ``re.compile`` in pytest-bdd: ``fullmatch``, Python's
  unicode classes.

A step text with a line break (``\\n``, ``\\r``, ``\\u2028``, ``\\u2029``, where
``.`` and ``$`` differ between the tools) is not evaluated by an engine
pattern, and neither is one with a character beyond the BMP when the pattern
is JavaScript (it counts UTF-16 units). Case-insensitive matching compares
simple case mappings; non-ASCII letters whose mapping differs between the tools
(for example the Kelvin sign) are compared as JavaScript does for ``js``.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from functools import lru_cache
import heapq
from itertools import chain, islice
import re
import string
from typing import Any, Mapping, Sequence

CUCUMBER = "cucumber"
PYTEST_BDD = "pytest-bdd"
BEHAVE = "behave"

MAX_PATTERN_CHARS = 300
MAX_TEXT_CHARS = 200
MAX_REPEAT = 100
#: States of one compiled pattern after ``{m,n}`` is expanded.
MAX_STATES = 1000
#: Nesting of groups in a pattern.
MAX_DEPTH = 40
#: Work units of compiling and matching in one build. Compiling a definition
#: costs its pattern characters plus its states; matching costs one unit per
#: definition tried and one per state visit. Measured at 0.2 to 0.9
#: microseconds a unit: 2 to 9 seconds at the limit.
MAX_WORK = 10_000_000
#: The share of that a single step file may spend compiling its definitions in
#: the extractor (which cannot see the build's budget): 2 seconds at most.
MAX_FILE_WORK = MAX_WORK // 4

#: Candidates stored and shown for one unknown or ambiguous step (the first in
#: id order); the total is stored beside them.
MAX_CANDIDATES = 5
#: Answers kept for ``(keyword, text)`` pairs; the cache is cleared when full.
CACHE_LIMIT = 50_000

BREAK_REASON = "the step text has a line break"
ASTRAL_REASON = "the step text has a character beyond the BMP"
LIMIT_REASON = "the matching limit of the build was reached"
NOT_EVALUATED_LIMIT = "not evaluated: the matching limit of the build was reached"
EXACT_CONFIDENCE = 0.95
PLACEHOLDER_CONFIDENCE = 0.8

_EXPRESSION_PARAMETERS = {
    "int": r"-?\d+",
    "float": r"[-+]?(?:\d+(?:\.\d+)?|\.\d+)(?:E[+-]?\d+)?",
    "word": r"[^\s]+",
    "string": r"\"[^\"\\]*(?:\\.[^\"\\]*)*\"|'[^'\\]*(?:\\.[^'\\]*)*'",
    "": r".*",
}
_PARSE_SPECS = {
    "d": r"[-+ ]?\d+",
    "f": r"[-+ ]?\d+\.\d+",
    "w": r"\w+",
    "": r".+",
}
_FIELD_NAME = re.compile(r"^(?:[A-Za-z_][\w.\[\]-]*)?$")
_JS_SPACE = frozenset(
    "\t\n\v\f\r \u00a0\u1680\u2028\u2029\u202f\u205f\u3000\ufeff"
    + "".join(chr(c) for c in range(0x2000, 0x200B))
)
_JS_WORD = frozenset(string.ascii_letters + string.digits + "_")
_LINE_BREAKS = frozenset("\n\r\u2028\u2029")
_HEX = frozenset(string.hexdigits)
_ASCII_ALNUM = frozenset(string.ascii_letters + string.digits)


class _Unsupported(Exception):
    """The pattern is outside what is evaluated; ``args[0]`` says why."""


class _OverBudget(Exception):
    """The build's matching budget is spent."""


# --------------------------------------------------------------------------
# Characters
# --------------------------------------------------------------------------


def _class_escape(name: str, ch: str, js: bool) -> bool:
    if name == "d":
        return "0" <= ch <= "9" if js else ch.isdecimal()
    if name == "w":
        return ch in _JS_WORD if js else (ch.isalnum() or ch == "_")
    if name == "s":
        return ch in _JS_SPACE if js else ch.isspace()
    return not _class_escape(name.lower(), ch, js)


def _case_variants(ch: str, js: bool) -> tuple[str, ...]:
    """The other cases of ``ch`` that count as equal under ``i``."""
    out = []
    for other in (ch.lower(), ch.upper()):
        if len(other) != 1 or other == ch or other in out:
            continue
        if js and ord(ch) >= 128 and ord(other) < 128:
            continue  # JavaScript does not fold a non-ASCII letter into ASCII
        out.append(other)
    return tuple(out)


class Char:
    """One character test: a set of ranges and class escapes, maybe negated."""

    __slots__ = ("items", "negated", "js", "icase", "literal", "_memo", "key")

    def __init__(
        self, items: Sequence[Any], negated: bool, js: bool, icase: bool
    ) -> None:
        #: The one character this test is made of (before case variants), or None.
        self.literal: str | None = (
            items[0][0]
            if not negated and len(items) == 1 and isinstance(items[0], tuple)
            and items[0][0] == items[0][1]
            else None
        )
        if icase:
            extra = []
            for item in items:
                if isinstance(item, tuple) and item[0] == item[1]:
                    extra.extend((v, v) for v in _case_variants(item[0], js))
            items = [*items, *extra]
        self.items = tuple(items)
        self.negated = negated
        self.js = js
        self.icase = icase
        self._memo: dict[str, bool] = {}
        #: What the test depends on, for comparing two tests by content.
        self.key = (self.items, negated, js, icase)

    def _hit(self, ch: str) -> bool:
        for item in self.items:
            if isinstance(item, tuple):
                if item[0] <= ch <= item[1]:
                    return True
            elif _class_escape(item, ch, self.js):
                return True
        return False

    def test(self, ch: str) -> bool:
        """Does ``ch`` pass? Memoised (a class holds up to a few hundred items)."""
        known = self._memo.get(ch)
        if known is None:
            if len(self._memo) >= 512:
                self._memo.clear()
            known = self._memo[ch] = self._test(ch)
        return known

    def _test(self, ch: str) -> bool:
        hit = self._hit(ch)
        if not hit and self.icase:
            for other in _case_variants(ch, self.js):
                if self._hit(other):
                    hit = True
                    break
        return hit != self.negated


# --------------------------------------------------------------------------
# The parser: a pattern to a tree
# --------------------------------------------------------------------------
#
# Nodes: ("chr", Char), ("cat", [nodes]), ("alt", [nodes]),
# ("rep", node, low, high or None), ("bol",), ("eol",), ("nop",).

Node = tuple


def _lit(text: str, js: bool, icase: bool) -> Node:
    return ("cat", [("chr", Char([(c, c)], False, js, icase)) for c in text])


class _Parser:
    def __init__(self, pattern: str, js: bool, icase: bool) -> None:
        self.p = pattern
        self.n = len(pattern)
        self.i = 0
        self.js = js
        self.icase = icase
        self.names: set[str] = set()

    def parse(self) -> Node:
        if self.n > MAX_PATTERN_CHARS:
            raise _Unsupported(f"pattern longer than {MAX_PATTERN_CHARS} characters")
        node = self._alt(0)
        if self.i < self.n:
            raise _Unsupported("unbalanced parenthesis")
        return node

    def _char(self, ch: str) -> Node:
        return ("chr", Char([(ch, ch)], False, self.js, self.icase))

    def _alt(self, depth: int) -> Node:
        branches = [self._seq(depth)]
        while self.i < self.n and self.p[self.i] == "|":
            self.i += 1
            branches.append(self._seq(depth))
        return branches[0] if len(branches) == 1 else ("alt", branches)

    def _seq(self, depth: int) -> Node:
        items: list[Node] = []
        while self.i < self.n and self.p[self.i] not in "|)":
            node, quantifiable = self._atom(depth)
            quantified = self._quantifier(node, quantifiable)
            items.append(quantified)
        return ("cat", items)

    def _brace(self) -> tuple[int, int | None, int] | None:
        """``{n}``, ``{n,}``, ``{n,m}`` at the position: low, high, length."""
        p, i = self.p, self.i
        j = i + 1
        digits = j
        while j < self.n and p[j].isascii() and p[j].isdigit():
            j += 1
        if j == digits:
            if p[j:j + 1] == "," :
                k = j + 1
                while k < self.n and p[k].isascii() and p[k].isdigit():
                    k += 1
                if p[k:k + 1] == "}":
                    raise _Unsupported("{,n} is read differently in JavaScript and Python")
            return None
        low = int(p[digits:j])
        if p[j:j + 1] == "}":
            return low, low, j + 1 - i
        if p[j:j + 1] != ",":
            return None
        k = j + 1
        while k < self.n and p[k].isascii() and p[k].isdigit():
            k += 1
        if p[k:k + 1] != "}":
            return None
        high = int(p[j + 1:k]) if k > j + 1 else None
        return low, high, k + 1 - i

    def _quantifier(self, node: Node, quantifiable: bool) -> Node:
        if self.i >= self.n:
            return node
        char = self.p[self.i]
        if char in "*+?":
            low, high = {"*": (0, None), "+": (1, None), "?": (0, 1)}[char]
            width = 1
        elif char == "{":
            found = self._brace()
            if found is None:
                return node
            low, high, width = found
        else:
            return node
        if not quantifiable:
            raise _Unsupported("repetition of an anchor")
        if low > MAX_REPEAT or (high is not None and high > MAX_REPEAT):
            raise _Unsupported(f"repeat count above {MAX_REPEAT}")
        if high is not None and high < low:
            raise _Unsupported("repeat count out of order")
        self.i += width
        if self.i < self.n and self.p[self.i] == "?":
            self.i += 1  # lazy: the same answer
        elif self.i < self.n and self.p[self.i] == "+":
            raise _Unsupported("possessive repetition")
        if self.i < self.n and (self.p[self.i] in "*+?" or (
            self.p[self.i] == "{" and self._brace() is not None
        )):
            raise _Unsupported("repetition of a repetition")
        return ("rep", node, low, high)

    def _atom(self, depth: int) -> tuple[Node, bool]:
        char = self.p[self.i]
        if char == "\\":
            return self._escape(), True
        if char == "[":
            return self._class(), True
        if char == "(":
            return self._group(depth), True
        if char == ".":
            self.i += 1
            return ("chr", Char([], True, self.js, False)), True
        if char == "^":
            self.i += 1
            return ("bol",), False
        if char == "$":
            self.i += 1
            return ("eol",), False
        if char in "*+?":
            raise _Unsupported("repetition without something to repeat")
        if char == "{" and self._brace() is not None:
            raise _Unsupported("repetition without something to repeat")
        self.i += 1
        return self._char(char), True

    def _hex(self, count: int) -> str:
        digits = self.p[self.i + 2:self.i + 2 + count]
        if len(digits) != count or any(c not in _HEX for c in digits):
            raise _Unsupported(f"escape \\{self.p[self.i + 1]} without {count} hex digits")
        code = int(digits, 16)
        if 0xD800 <= code <= 0xDFFF:
            raise _Unsupported("escape of a surrogate")
        return chr(code)

    def _simple_escape(self, in_class: bool) -> tuple[str, str] | None:
        """``("c", character)`` or ``("e", d|D|w|W|s|S)`` for the escape at the position."""
        if self.i + 1 >= self.n:
            raise _Unsupported("pattern ends with a backslash")
        nxt = self.p[self.i + 1]
        if nxt in "dDwWsS":
            self.i += 2
            return "e", nxt
        simple = {"t": "\t", "n": "\n", "r": "\r", "f": "\f", "v": "\v"}
        if nxt in simple:
            self.i += 2
            return "c", simple[nxt]
        if nxt == "0":
            if self.p[self.i + 2:self.i + 3].isdigit():
                raise _Unsupported("octal escape")
            self.i += 2
            return "c", "\0"
        if nxt in "xu":
            char = self._hex(2 if nxt == "x" else 4)
            self.i += 2 + (2 if nxt == "x" else 4)
            return "c", char
        if nxt == "b" and in_class:
            self.i += 2
            return "c", "\b"
        if nxt in _ASCII_ALNUM:
            kind = "back reference" if nxt.isdigit() or nxt == "k" else f"escape \\{nxt}"
            raise _Unsupported(f"{kind} is not evaluated")
        self.i += 2
        return "c", nxt

    def _escape(self) -> Node:
        kind, value = self._simple_escape(False)  # type: ignore[misc]
        if kind == "e":
            return ("chr", Char([value], False, self.js, False))
        return self._char(value)

    def _class(self) -> Node:
        self.i += 1
        negated = False
        if self.p[self.i:self.i + 1] == "^":
            negated = True
            self.i += 1
        items: list[Any] = []
        first = True
        while True:
            if self.i >= self.n:
                raise _Unsupported("unterminated character class")
            char = self.p[self.i]
            if char == "]":
                if first:
                    raise _Unsupported("empty character class is read differently")
                self.i += 1
                break
            first = False
            if char == "[":
                raise _Unsupported("'[' inside a character class is read differently")
            if char in "&|~-" and self.p[self.i + 1:self.i + 2] == char:
                raise _Unsupported("doubled operator character in a class is read differently")
            if char == "\\":
                kind, value = self._simple_escape(True)  # type: ignore[misc]
            else:
                kind, value = "c", char
                self.i += 1
            if self.p[self.i:self.i + 1] == "-" and self.p[self.i + 1:self.i + 2] not in ("]", ""):
                if kind == "e":
                    raise _Unsupported("range from a class escape")
                self.i += 1
                if self.p[self.i] == "\\":
                    hkind, high = self._simple_escape(True)  # type: ignore[misc]
                    if hkind == "e":
                        raise _Unsupported("range to a class escape")
                elif self.p[self.i] == "[":
                    raise _Unsupported("'[' inside a character class is read differently")
                else:
                    high = self.p[self.i]
                    self.i += 1
                if high < value:
                    raise _Unsupported("range out of order")
                items.append((value, high))
            elif kind == "e":
                items.append(value)
            else:
                items.append((value, value))
        return ("chr", Char(items, negated, self.js, self.icase))

    def _group(self, depth: int) -> Node:
        if depth + 1 > MAX_DEPTH:
            raise _Unsupported(f"groups nested deeper than {MAX_DEPTH}")
        p = self.p
        self.i += 1
        if p[self.i:self.i + 1] == "?":
            if p.startswith("?:", self.i):
                self.i += 2
            elif (self.js and p.startswith("?<", self.i) and p[self.i + 2:self.i + 3] not in ("=", "!")) or (
                not self.js and p.startswith("?P<", self.i)
            ):
                start = self.i + (2 if self.js else 3)
                end = p.find(">", start)
                name = p[start:end] if end >= 0 else ""
                valid = bool(name) and name.isascii() and (
                    name.replace("_", "a").replace("$", "a" if self.js else "!").isalnum()
                    and not name[0].isdigit()
                )
                if not valid or name in self.names:
                    raise _Unsupported("group name is not valid or is repeated")
                self.names.add(name)
                self.i = end + 1
            else:
                raise _Unsupported("group syntax other than (...), (?:...) and a named group")
        inner = self._alt(depth + 1)
        if self.i >= self.n or self.p[self.i] != ")":
            raise _Unsupported("unterminated group")
        self.i += 1
        return inner


@lru_cache(maxsize=256)
def _fixed(source: str, js: bool, icase: bool) -> Node:
    """The tree of a pattern written in this module (never one from a repository)."""
    return _Parser(source, js, icase).parse()


# --------------------------------------------------------------------------
# The NFA
# --------------------------------------------------------------------------

_CHAR, _SPLIT, _BOL, _EOL, _MATCH, _NOP = range(6)


class Meter:
    """The work budget of one build: compiling and matching, in the units of ``MAX_WORK``."""

    __slots__ = ("work", "limit")

    def __init__(self, limit: int = MAX_WORK) -> None:
        self.work = 0
        self.limit = limit

    @property
    def spent(self) -> bool:
        return self.work >= self.limit


class Program:
    """A Thompson NFA: parallel arrays of operation, two successors and a test."""

    __slots__ = ("ops", "xs", "ys", "tests", "start")

    def __init__(self, node: Node) -> None:
        self.ops: list[int] = []
        self.xs: list[int] = []
        self.ys: list[int] = []
        self.tests: list[Any] = []
        start, outs = self._frag(node)
        match = self._emit(_MATCH)
        self._patch(outs, match)
        self.start = start

    def _emit(self, op: int, test: Any = None, x: int = -1, y: int = -1) -> int:
        if len(self.ops) >= MAX_STATES:
            raise _Unsupported(
                f"pattern needs more than {MAX_STATES} states once repetitions are expanded"
            )
        self.ops.append(op)
        self.xs.append(x)
        self.ys.append(y)
        self.tests.append(test)
        return len(self.ops) - 1

    def _patch(self, outs: list[tuple[int, int]], target: int) -> None:
        for state, slot in outs:
            (self.xs if slot == 0 else self.ys)[state] = target

    def _frag(self, node: Node) -> tuple[int, list[tuple[int, int]]]:
        kind = node[0]
        if kind == "chr":
            s = self._emit(_CHAR, node[1].test)
            return s, [(s, 0)]
        if kind in ("bol", "eol", "nop"):
            s = self._emit({"bol": _BOL, "eol": _EOL, "nop": _NOP}[kind])
            return s, [(s, 0)]
        if kind == "cat":
            if not node[1]:
                return self._frag(("nop",))
            start = -1
            outs: list[tuple[int, int]] = []
            for child in node[1]:
                s, o = self._frag(child)
                if start < 0:
                    start = s
                else:
                    self._patch(outs, s)
                outs = o
            return start, outs
        if kind == "alt":
            frags = [self._frag(child) for child in node[1]]
            current = frags[-1][0]
            for s, _ in reversed(frags[:-1]):
                current = self._emit(_SPLIT, None, s, current)
            return current, [out for _, o in frags for out in o]
        if kind == "rep":
            return self._repeat(node[1], node[2], node[3])
        raise AssertionError(kind)

    def _repeat(
        self, child: Node, low: int, high: int | None
    ) -> tuple[int, list[tuple[int, int]]]:
        head = -1
        tail: list[tuple[int, int]] = []

        def link(s: int, outs: list[tuple[int, int]]) -> None:
            nonlocal head, tail
            if head < 0:
                head = s
            else:
                self._patch(tail, s)
            tail = outs

        for _ in range(low):
            link(*self._frag(child))
        if high is None:
            split = self._emit(_SPLIT)
            s, outs = self._frag(child)
            self.xs[split] = s
            self._patch(outs, split)
            link(split, [(split, 1)])
        else:
            skipped: list[tuple[int, int]] = []
            for _ in range(high - low):
                split = self._emit(_SPLIT)
                s, outs = self._frag(child)
                self.xs[split] = s
                link(split, outs)
                skipped.append((split, 1))
            tail = tail + skipped
        if head < 0:
            return self._frag(("nop",))
        return head, tail

    def run(self, text: str, search: bool, meter: Meter | None = None) -> bool:
        """Does the pattern match ``text`` (``search``: anywhere, else all of it)?

        Time is at most states x length of the text; ``meter`` is charged and
        ``_OverBudget`` raised once it is spent.
        """
        ops, xs, ys, tests = self.ops, self.xs, self.ys, self.tests
        size = len(text)
        mark = [-1] * len(ops)
        generation = 0
        work = 0

        def add(start: int, pos: int, out: list[int]) -> int:
            visited = 0
            stack = [start]
            while stack:
                s = stack.pop()
                if mark[s] == generation:
                    continue
                mark[s] = generation
                visited += 1
                op = ops[s]
                if op == _SPLIT:
                    stack.append(ys[s])
                    stack.append(xs[s])
                elif op == _NOP:
                    stack.append(xs[s])
                elif op == _BOL:
                    if pos == 0:
                        stack.append(xs[s])
                elif op == _EOL:
                    if pos == size:
                        stack.append(xs[s])
                else:
                    out.append(s)
            return visited

        current: list[int] = []
        work += add(self.start, 0, current)
        pos = 0
        try:
            while True:
                if any(ops[s] == _MATCH for s in current) and (search or pos == size):
                    return True
                if pos == size or (not current and not search):
                    return False
                ch = text[pos]
                generation += 1
                following: list[int] = []
                for s in current:
                    work += 1
                    if ops[s] == _CHAR and tests[s](ch):
                        work += add(xs[s], pos + 1, following)
                if search:
                    work += add(self.start, pos + 1, following)
                current = following
                pos += 1
                if meter is not None and meter.work + work > meter.limit:
                    raise _OverBudget
        finally:
            if meter is not None:
                meter.work += work


# --------------------------------------------------------------------------
# The literal text a match must contain (the filter of the step index)
# --------------------------------------------------------------------------

#: Length of the pieces the index is keyed by, and so of the shortest run used.
GRAM = 3


def _required_runs(tree: Node) -> tuple[tuple[str, bool], ...]:
    """Literal runs of the tree that every text it matches contains.

    A run is a stretch of characters that are each one literal character, in a
    sequence (zero-width anchors between them end it). What is optional, an
    alternative or a repetition of zero is not required and gives nothing; a
    repetition of at least one contributes what its body requires. A character
    that ignores case counts only when it is ASCII (see ``_fold``), and is
    kept in lower case. Never more than the pattern's own characters.
    """
    out: list[tuple[str, bool]] = []
    run: list[str] = []
    flag = [False]

    def flush() -> None:
        if len(run) >= GRAM:
            out.append(("".join(run), flag[0]))
        run.clear()

    def walk(node: Node) -> None:
        kind = node[0]
        if kind == "cat":
            for child in node[1]:
                walk(child)
        elif kind == "chr":
            char = node[1]
            literal = char.literal
            if literal is None or (char.icase and not literal.isascii()):
                flush()
                return
            if run and flag[0] != char.icase:
                flush()
            flag[0] = char.icase
            run.append(literal.lower() if char.icase else literal)
        elif kind == "rep":
            flush()
            if node[2] >= 1:
                walk(node[1])
                flush()
        else:  # alt, bol, eol, nop
            flush()

    walk(tree)
    flush()
    return tuple(out)


#: Largest length bound and number of distinct first-character tests a ``Shape`` keeps.
SHAPE_LENGTH_CAP = 10_000
SHAPE_FIRST_CAP = 16


@dataclass(frozen=True)
class Shape:
    """A cheap, sound necessary condition on the text a pattern matches.

    ``lo``/``hi``: length of the matched stretch (``hi`` None: unbounded);
    ``first``: tests, one of which the first character of a match passes (None: any).
    ``search``: the match may sit anywhere in the text, else it is the whole text.
    ``cost``: tree nodes visited building it.
    """

    lo: int
    hi: int | None
    first: tuple[Char, ...] | None
    search: bool
    cost: int

    @property
    def trivial(self) -> bool:
        return self.lo == 0 and self.hi is None and self.first is None

    @property
    def signature(self) -> tuple[Any, ...]:
        keys = None if self.first is None else frozenset(c.key for c in self.first)
        return (self.lo, self.hi, self.search, keys)

    def passes(self, text: str) -> bool:
        n = len(text)
        if n < self.lo or (self.hi is not None and n > self.hi):
            return False
        first = self.first
        if first is None:
            return True
        if self.search:
            return self.lo == 0 or any(c.test(ch) for ch in set(text) for c in first)
        return n == 0 or any(c.test(text[0]) for c in first)


def _shape_of(tree: Node, search: bool) -> Shape:
    """The ``Shape`` of a tree. Any construct not bounded soundly widens to "any"."""
    visited = [0]

    def walk(node: Node) -> tuple[int, int | None, list[Char] | None]:
        visited[0] += 1
        kind = node[0]
        if kind == "chr":
            return 1, 1, [node[1]]
        if kind == "cat":
            lo, hi = 0, 0
            first: list[Char] | None = []
            open_ = True  # no non-empty child seen yet: the next one can start a match
            for child in node[1]:
                clo, chi, cfirst = walk(child)
                if open_:
                    first = None if first is None or cfirst is None else first + cfirst
                    if clo > 0:
                        open_ = False
                lo = min(lo + clo, SHAPE_LENGTH_CAP)
                hi = None if hi is None or chi is None else hi + chi
                if hi is not None and hi > SHAPE_LENGTH_CAP:
                    hi = None
            return lo, hi, first
        if kind == "alt":
            parts = [walk(child) for child in node[1]]
            lo = min(p[0] for p in parts)
            his = [p[1] for p in parts]
            hi = None if any(h is None for h in his) else max(h for h in his if h is not None)
            first = []
            for p in parts:
                first = None if first is None or p[2] is None else first + p[2]
            return lo, hi, first
        if kind == "rep":
            clo, chi, cfirst = walk(node[1])
            low, high = node[2], node[3]
            if high == 0:
                return 0, 0, []
            lo = min(clo * low, SHAPE_LENGTH_CAP)
            if chi == 0:
                hi: int | None = 0
            elif high is None or chi is None:
                hi = None
            else:
                hi = chi * high
                if hi > SHAPE_LENGTH_CAP:
                    hi = None
            return lo, hi, cfirst
        if kind in ("bol", "eol", "nop"):
            return 0, 0, []
        return 0, None, None  # unknown construct: no bound

    lo, hi, first = walk(tree)
    if first is not None:
        unique = {c.key: c for c in first}
        first = list(unique.values()) if len(unique) <= SHAPE_FIRST_CAP else None
    if search:
        hi = None
        if lo == 0:
            first = None
    return Shape(lo, hi, None if first is None else tuple(first), search, visited[0])


@lru_cache(maxsize=4096)
def _fold_char(ch: str) -> str:
    if ch.isascii():
        return ch.lower()
    for other in (ch.lower(), ch.upper()):
        if len(other) == 1 and other.isascii() and other.isalpha():
            return other.lower()
    first = ch.lower()[:1]  # "İ" lowers to "i" and a combining dot: an "i" too, to be safe
    if first.isascii() and first.isalpha():
        return first
    return ch


def _fold(text: str) -> str:
    """``text`` as an ignore-case run is compared with it: every character that can
    equal an ASCII letter when case is ignored becomes that letter in lower case.
    A superset of what either tool treats as equal, so the filter never drops a match."""
    if text.isascii():
        return text.lower()
    return "".join(_fold_char(c) for c in text)


def _grams(text: str) -> set[str]:
    return {text[i:i + GRAM] for i in range(len(text) - GRAM + 1)}


# --------------------------------------------------------------------------
# Compiling a pattern
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Compiled:
    """A pattern ready to match, or the reason it is not evaluated."""

    program: Any = None  # Program | None
    exact: str | None = None
    search: bool = False
    js: bool = False
    placeholders: bool = False
    reason: str | None = None
    #: Work units compiling it cost (pattern characters read plus states built);
    #: what the build's budget is charged when a definition is compiled.
    cost: int = 1
    #: Literal text every match contains, as ``(text, ignores case)``: the filter
    #: of the step index. A run that ignores case is lower case and ASCII.
    runs: tuple[tuple[str, bool], ...] = ()
    #: For a pattern with no usable literal (``runs`` empty): the prefilter.
    shape: Shape | None = None

    @property
    def evaluated(self) -> bool:
        return self.reason is None

    def matches(self, text: str, meter: Meter | None = None) -> bool:
        """The answer for ``text``; callers keep line breaks and (for ``js``) non-BMP
        characters away with ``text_unsafe`` first."""
        if self.exact is not None:
            return text == self.exact
        if self.program is None:
            return False
        return self.program.run(text, self.search, meter)

    def text_unsafe(self, text: str) -> str | None:
        """Why the engine does not answer for ``text`` (the tools differ there), or None."""
        if self.exact is not None or self.program is None:
            return None
        if not _LINE_BREAKS.isdisjoint(text):
            return BREAK_REASON
        if self.js and max(text, default="") > "￿":
            return ASTRAL_REASON
        return None


def _refuse(reason: str) -> Compiled:
    return Compiled(reason=reason)


@lru_cache(maxsize=256)
def compile_pattern(
    flavor: str, kind: str, value: str | None, flags: str = "", reason: str | None = None
) -> Compiled:
    """Compile one definition's pattern; never raises, never runs ``re`` on ``value``.

    ``kind`` is ``expression`` (Cucumber expression), ``literal`` (exact text),
    ``parse`` or ``cfparse``, ``regex``, or ``unknown`` (the extractor could not
    read the pattern; ``reason`` says why). The result carries its ``cost``.
    """
    out = _compile(flavor, kind, value, flags, reason)
    cost = 1 + min(len(value or ""), MAX_PATTERN_CHARS + 1)
    if out.program is not None:
        cost += len(out.program.ops)
    if out.shape is not None:
        cost += out.shape.cost
    return replace(out, cost=cost)


def _compile(
    flavor: str, kind: str, value: str | None, flags: str, reason: str | None
) -> Compiled:
    if kind == "unknown" or value is None:
        return _refuse(reason or "pattern is not a plain string or regular expression")
    if len(value) > MAX_PATTERN_CHARS:
        return _refuse(f"pattern longer than {MAX_PATTERN_CHARS} characters")
    try:
        if kind == "literal":
            return Compiled(exact=value)
        if kind == "expression":
            if flavor != CUCUMBER:
                return _refuse("Cucumber expression outside Cucumber")
            return _expression(value)
        if kind in ("parse", "cfparse"):
            tree = _parse_format(value)
            # parse and cfparse match whole text and ignore case by default.
            return _built(tree, False, placeholders=True)
        if kind == "regex":
            return _regex(flavor, value, flags)
    except _Unsupported as exc:
        return _refuse(str(exc))
    return _refuse(f"unknown pattern kind {kind}")


def _regex(flavor: str, value: str, flags: str) -> Compiled:
    js = flavor == CUCUMBER
    if flavor == BEHAVE:
        return _refuse("behave regular expressions depend on use_step_matcher")
    if set(flags) - ({"i"} if js else set()):
        return _refuse(f"regular expression flag {flags!r} is read differently in Python")
    if js and any(ord(c) > 0xFFFF for c in value):
        return _refuse("pattern has a character beyond the BMP (JavaScript counts UTF-16 units)")
    tree = _Parser(value, js, "i" in flags).parse()
    return _built(tree, js, js=js, placeholders=True)


def _built(tree: Node, search: bool, **fields: Any) -> Compiled:
    """A program for ``tree`` with its literal runs, or (no run) its prefilter."""
    runs = _required_runs(tree)
    shape = None if runs else _shape_of(tree, search)
    if shape is not None and shape.trivial:
        shape = None
    return Compiled(Program(tree), search=search, runs=runs, shape=shape, **fields)


def _float_lookahead(text: str) -> None:
    """Cucumber's ``{float}`` starts with a look-ahead for a digit anywhere in the
    rest of the text (so it may be empty if a later parameter holds the digit).
    That is evaluated only when nothing after it can hold a digit."""
    start = 0
    while True:
        at = text.find("{float}", start)
        if at < 0:
            return
        start = at + 7
        if at > 0 and text[at - 1] == "\\":
            continue
        if any(c.isdigit() or c == "{" for c in text[start:]):
            raise _Unsupported("{float} followed by a digit or a parameter (Cucumber's look-ahead)")


def _expression(text: str) -> Compiled:
    _float_lookahead(text)
    parts: list[Node] = []
    plain: list[str] = []
    special = False
    for token in re.split(r"(\s+)", text):
        if not token:
            continue
        if token.isspace():
            parts.append(_lit(token, True, False))
            plain.append(token)
            continue
        node, literal = _expression_word(token)
        parts.append(node)
        if literal is None:
            special = True
        else:
            plain.append(literal)
    if not special:
        return Compiled(exact="".join(plain), js=True)
    tree = ("cat", parts)
    return _built(tree, False, js=True, placeholders=True)


def _unescaped_slash(word: str) -> bool:
    i = 0
    while i < len(word):
        if word[i] == "\\":
            i += 2
            continue
        if word[i] == "/":
            return True
        i += 1
    return False


def _expression_word(word: str) -> tuple[Node, str | None]:
    """The tree of one whitespace-free word, and its text if it is plain."""
    if _unescaped_slash(word):
        if "{" in word or "(" in word:
            raise _Unsupported("alternation mixed with a parameter or optional text")
        alternatives: list[str] = [""]
        i = 0
        while i < len(word):
            char = word[i]
            if char == "\\" and i + 1 < len(word):
                alternatives[-1] += word[i + 1]
                i += 2
                continue
            if char == "/":
                alternatives.append("")
            else:
                alternatives[-1] += char
            i += 1
        if any(not a for a in alternatives):
            raise _Unsupported("alternation with an empty alternative")
        return ("alt", [_lit(a, True, False) for a in alternatives]), None
    out: list[Node] = []
    plain: list[str] | None = []
    i = 0
    while i < len(word):
        char = word[i]
        if char == "\\":
            if i + 1 >= len(word):
                raise _Unsupported("expression ends with a backslash")
            out.append(_lit(word[i + 1], True, False))
            if plain is not None:
                plain.append(word[i + 1])
            i += 2
            continue
        if char == "{":
            end = word.find("}", i)
            if end < 0:
                raise _Unsupported("unbalanced brace in expression")
            name = word[i + 1:end]
            if name not in _EXPRESSION_PARAMETERS:
                raise _Unsupported(f"custom parameter type {{{name}}}")
            out.append(_fixed(_EXPRESSION_PARAMETERS[name], True, False))
            plain = None
            i = end + 1
            continue
        if char == "(":
            end = word.find(")", i)
            inner = word[i + 1:end] if end >= 0 else ""
            if end < 0 or not inner or any(c in inner for c in "({}/\\"):
                raise _Unsupported("optional text that is not plain")
            out.append(("rep", _lit(inner, True, False), 0, 1))
            plain = None
            i = end + 1
            continue
        if char in ")}":
            raise _Unsupported("unbalanced bracket in expression")
        out.append(_lit(char, True, False))
        if plain is not None:
            plain.append(char)
        i += 1
    return ("cat", out), None if plain is None else "".join(plain)


def _parse_format(text: str) -> Node:
    out: list[Node] = []
    names: set[str] = set()
    i = 0
    while i < len(text):
        two = text[i:i + 2]
        if two in ("{{", "}}"):
            out.append(_lit(text[i], False, True))
            i += 2
            continue
        char = text[i]
        if char == "{":
            end = text.find("}", i)
            if end < 0:
                raise _Unsupported("unbalanced brace in parse pattern")
            name, _, spec = text[i + 1:end].partition(":")
            if not _FIELD_NAME.match(name):
                raise _Unsupported(f"field name {name!r}")
            if spec not in _PARSE_SPECS:
                raise _Unsupported(f"format {spec!r} of a parse field")
            if name and name in names:
                raise _Unsupported("a field name used twice (parse compares the values)")
            names.add(name)
            out.append(_fixed(_PARSE_SPECS[spec], False, True))
            i = end + 1
            continue
        if char == "}":
            raise _Unsupported("unbalanced brace in parse pattern")
        out.append(_lit(char, False, True))
        i += 1
    return ("cat", out)


# --------------------------------------------------------------------------
# Matching
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class StepDef:
    """One step definition as the extractor recorded it."""

    id: str
    flavor: str
    #: ``given`` / ``when`` / ``then``, or None when the keyword does not matter.
    keyword: str | None
    kind: str
    value: str | None
    flags: str = ""
    reason: str | None = None
    #: Set when something outside the definition makes it unreliable.
    disabled: str | None = None

    def compiled(self) -> Compiled:
        if self.disabled:
            return _refuse(self.disabled)
        return compile_pattern(self.flavor, self.kind, self.value, self.flags, self.reason)


@dataclass(frozen=True)
class StepMatch:
    """``matched`` (one definition), ``ambiguous`` (several), ``unmatched``, ``unknown``.

    ``definitions`` holds at most ``MAX_CANDIDATES`` of them, the first in id
    order; ``total`` is how many there are (0 for ``unmatched``).
    """

    status: str
    definitions: tuple[StepDef, ...] = ()
    reason: str | None = None
    placeholders: bool = False
    total: int = 0


class _Fit:
    """The definitions that can answer one keyword, split once for the whole build.

    ``live`` are the evaluated ones that are simulated (in id order); ``dead``
    are the first ``MAX_CANDIDATES`` of those that are not evaluated and
    ``dead_count`` how many there are (``dead_limit``: one was cut by the limit).
    """

    __slots__ = (
        "live", "dead", "dead_count", "dead_limit", "unindexed", "cased", "folded",
        "shaped",
    )

    def __init__(self) -> None:
        self.live: list[tuple[StepDef, Compiled]] = []
        #: The step index over ``live`` (positions): the definitions with no usable
        #: literal, and the others by the one piece of literal text chosen for each,
        #: as written (``cased``) or in lower case (``folded``).
        self.unindexed: list[int] = []
        self.cased: dict[str, list[int]] = {}
        self.folded: dict[str, list[int]] = {}
        #: The unindexed ones that have a prefilter, grouped by its signature.
        self.shaped: dict[tuple[Any, ...], tuple[Shape, list[int]]] = {}
        self.dead: list[StepDef] = []
        self.dead_count = 0
        self.dead_limit = False


def _fits(definition: StepDef, keyword: str | None) -> bool:
    return definition.keyword is None or keyword is None or definition.keyword == keyword


class Matcher:
    """The definitions of a repository, compiled once, answering many steps.

    Compiling a definition is charged to ``meter`` (its ``Compiled.cost``); once
    the budget is spent the remaining definitions, in id order, are not
    evaluated ("limit reached"). Plain text patterns are found by lookup. The
    others are simulated, charged to ``meter`` (one unit per definition tried
    and per state visit); once it is spent no definition is simulated for a later
    step, and such a step is "unknown" if nothing else matched. The answer
    for a step is kept for ``(keyword, text)`` in a cache of at most
    ``CACHE_LIMIT`` entries.

    The work for one step is the work of the definitions it is tried against,
    all charged, plus a constant (``MAX_CANDIDATES``): the list of definitions
    that were not evaluated is built once per keyword, not per step.
    """

    def __init__(
        self,
        definitions: Sequence[StepDef],
        meter: Meter | None = None,
        prefilter: bool = True,
    ) -> None:
        #: Off only to compare the prefilter with the plain matcher in tests.
        self._prefilter = prefilter
        self.definitions = tuple(sorted(definitions, key=lambda d: d.id))
        self.meter = meter if meter is not None else Meter()
        self._exact: dict[str, list[tuple[StepDef, Compiled]]] = {}
        #: (definition, compiled, cut by the limit) of the others, in id order.
        self._rest: list[tuple[StepDef, Compiled, bool]] = []
        self.evaluated = 0
        self.cut = 0
        memo: dict[tuple[Any, ...], Compiled] = {}
        for definition in self.definitions:
            cut = False
            if definition.disabled:
                compiled = _refuse(definition.disabled)
                cut = definition.disabled == NOT_EVALUATED_LIMIT
                self.cut += cut
            elif self.meter.spent:
                compiled = _refuse(NOT_EVALUATED_LIMIT)
                cut = True
                self.cut += 1
            else:
                key = (definition.flavor, definition.kind, definition.value,
                       definition.flags, definition.reason)
                compiled = memo.get(key)
                if compiled is None:
                    compiled = memo[key] = _compile_fresh(definition)
                self.meter.work += compiled.cost
            self.evaluated += compiled.evaluated
            if compiled.evaluated and compiled.exact is not None:
                self._exact.setdefault(compiled.exact, []).append((definition, compiled))
            else:
                self._rest.append((definition, compiled, cut))
        self._cache: dict[tuple[str | None, str], StepMatch] = {}
        self._fit: dict[str | None, _Fit] = {}
        #: The piece of literal text each ``_rest`` entry is indexed by (None: none).
        self._keys: list[tuple[bool, str] | None] | None = None

    def _choose_keys(self) -> list[tuple[bool, str] | None]:
        """For each of the others, the rarest ``GRAM`` of text it must contain, once.

        Exact: any one piece every match contains is enough to find a definition,
        so a definition is dropped from a step's candidates only if the step lacks
        a piece the definition needs. Charged to the budget, one unit per piece.
        """
        pieces: list[set[tuple[bool, str]]] = []
        counts: dict[tuple[bool, str], int] = {}
        for _, compiled, _ in self._rest:
            mine: set[tuple[bool, str]] = set()
            if compiled.evaluated:
                for text, folded in compiled.runs:
                    mine.update((folded, text[i:i + GRAM]) for i in range(len(text) - GRAM + 1))
            pieces.append(mine)
            for key in mine:
                counts[key] = counts.get(key, 0) + 1
        self.meter.work += len(pieces) + sum(counts.values())
        return [min(mine, key=lambda k: (counts[k], k)) if mine else None for mine in pieces]

    def match(self, keyword: str | None, text: str) -> StepMatch:
        """Match step ``text`` whose effective keyword is ``keyword`` (lower case, or None)."""
        key = (keyword, text)
        found = self._cache.get(key)
        if found is None:
            if len(self._cache) >= CACHE_LIMIT:
                self._cache.clear()
            found = self._cache[key] = self._match(keyword, text)
        return found

    def _fit_of(self, keyword: str | None) -> _Fit:
        fit = self._fit.get(keyword)
        if fit is None:
            if self._keys is None:
                self._keys = self._choose_keys()
            fit = self._fit[keyword] = _Fit()
            for n, (definition, compiled, cut) in enumerate(self._rest):
                if not _fits(definition, keyword):
                    continue
                if compiled.evaluated:
                    position = len(fit.live)
                    fit.live.append((definition, compiled))
                    key = self._keys[n]
                    if key is None:
                        shape = compiled.shape if self._prefilter else None
                        if shape is None:
                            fit.unindexed.append(position)
                        else:
                            group = fit.shaped.setdefault(shape.signature, (shape, []))
                            group[1].append(position)
                    else:
                        folded, gram = key
                        (fit.folded if folded else fit.cased).setdefault(gram, []).append(position)
                    continue
                fit.dead_count += 1
                fit.dead_limit = fit.dead_limit or cut
                if len(fit.dead) < MAX_CANDIDATES:
                    fit.dead.append(definition)
            self.meter.work += len(fit.live)
        return fit

    def _candidates(self, fit: _Fit, text: str, everything: bool) -> list[Any]:
        """Sorted lists of positions in ``fit.live`` (disjoint) that can match ``text``.

        Those with no usable literal, and those whose chosen piece of literal text
        the step contains. ``everything``: all of them (a text the engine does not
        answer for is counted against every definition, as before the index).
        """
        if everything:
            return [range(len(fit.live))]
        lists: list[Any] = [fit.unindexed] if fit.unindexed else []
        if fit.shaped:
            if not self.meter.spent:
                self.meter.work += len(fit.shaped)  # one test per distinct prefilter
            lists.extend(positions for shape, positions in fit.shaped.values() if shape.passes(text))
        if fit.cased or fit.folded:
            if not self.meter.spent:
                self.meter.work += len(text)
            if fit.cased:
                for gram in _grams(text):
                    found = fit.cased.get(gram)
                    if found:
                        lists.append(found)
            if fit.folded:
                for gram in _grams(_fold(text)):
                    found = fit.folded.get(gram)
                    if found:
                        lists.append(found)
        return lists

    def _match(self, keyword: str | None, text: str) -> StepMatch:
        if len(text) > MAX_TEXT_CHARS:
            return StepMatch("unknown", reason=f"step text longer than {MAX_TEXT_CHARS} characters")
        meter = self.meter
        fit = self._fit_of(keyword)
        found: list[tuple[StepDef, Compiled]] = []
        group = self._exact.get(text, ())
        if len(group) > 1:
            meter.work += len(group) - 1  # a lookup that returns many is work too
        for definition, compiled in group:
            if _fits(definition, keyword):
                found.append((definition, compiled))
        has_break = not _LINE_BREAKS.isdisjoint(text)
        has_astral = max(text, default="") > "￿"
        unread: list[StepDef] = []  # evaluated, not answered for this text: the first few
        unread_count = 0
        limited = False
        text_reason: str | None = None
        live = fit.live
        lists = self._candidates(fit, text, has_break or has_astral)
        size = sum(len(one) for one in lists)
        done = 0
        ahead = iter(heapq.merge(*lists))
        for position in ahead:
            if meter.spent:  # the budget ran out: the rest is not simulated
                limited = True
                unread_count += size - done
                unread.extend(live[p][0] for p in chain((position,), islice(ahead, MAX_CANDIDATES - 1)))
                break
            definition, compiled = live[position]
            done += 1
            meter.work += 1
            unsafe = (
                BREAK_REASON if has_break
                else ASTRAL_REASON if has_astral and compiled.js
                else None
            )
            if unsafe is not None:
                unread_count += 1
                text_reason = text_reason or unsafe
                if len(unread) < MAX_CANDIDATES:
                    unread.append(definition)
                continue
            try:
                hit = compiled.matches(text, meter)
            except _OverBudget:
                unread_count += 1
                limited = True
                if len(unread) < MAX_CANDIDATES:
                    unread.append(definition)
                continue
            if hit:
                found.append((definition, compiled))
        found.sort(key=lambda pair: pair[0].id)
        hits: list[StepDef] = []
        unsure: list[StepDef] = []
        placeholders = False
        for definition, compiled in found:
            if definition.keyword is not None and keyword is None:
                unsure.append(definition)
            else:
                hits.append(definition)
                placeholders = placeholders or compiled.placeholders
        if unsure:
            return StepMatch(
                "unknown", tuple((*hits, *unsure)[:MAX_CANDIDATES]),
                "the keyword of a leading And, But or * is not known",
                total=len(hits) + len(unsure),
            )
        if len(hits) == 1 and (limited or fit.dead_limit):
            # One match, but a definition the limit kept from being tried could
            # match too (then the step would be ambiguous): not matched.
            first = sorted(
                {d.id: d for d in (*hits, *fit.dead, *unread)}.values(), key=lambda d: d.id
            )
            return StepMatch(
                "unknown", tuple(first[:MAX_CANDIDATES]), LIMIT_REASON,
                total=1 + fit.dead_count + unread_count,
            )
        if len(hits) == 1:
            return StepMatch("matched", tuple(hits), None, placeholders, 1)
        if len(hits) > 1:
            return StepMatch("ambiguous", tuple(hits[:MAX_CANDIDATES]), total=len(hits))
        total = fit.dead_count + unread_count
        if total:
            reason = (
                LIMIT_REASON if limited or fit.dead_limit
                else text_reason or "a step definition that was not evaluated could match"
            )
            first = sorted({d.id: d for d in (*fit.dead, *unread)}.values(), key=lambda d: d.id)
            return StepMatch("unknown", tuple(first[:MAX_CANDIDATES]), reason, total=total)
        return StepMatch("unmatched")


def _compile_fresh(definition: StepDef) -> Compiled:
    return compile_pattern(
        definition.flavor, definition.kind, definition.value, definition.flags, definition.reason
    )


# --------------------------------------------------------------------------
# Scenarios
# --------------------------------------------------------------------------

_OUTLINE_PLACEHOLDER = re.compile(r"<([^<>]*)>")


@dataclass
class Linked:
    """What one scenario's steps matched: ``definition id -> lines, placeholders``."""

    lines: list[int] = field(default_factory=list)
    placeholders: bool = False


def effective_keywords(keywords: Sequence[str]) -> list[str | None]:
    """Lower-case keyword of each step; ``And``/``But`` take the one before, ``*`` none."""
    out: list[str | None] = []
    current: str | None = None
    for word in keywords:
        low = word.strip().lower()
        if low in ("given", "when", "then"):
            current = low
            out.append(low)
        elif low in ("and", "but"):
            out.append(current)
        else:  # "*" does not set a keyword, and has none of its own
            out.append(None)
    return out


def expand_row(text: str, header: Sequence[str], row: Sequence[str]) -> str:
    values = dict(zip(header, row))
    return _OUTLINE_PLACEHOLDER.sub(
        lambda m: values.get(m.group(1), m.group(0)), text
    )


def match_scenario(
    matcher: Matcher,
    background: Sequence[Mapping[str, Any]],
    steps: Sequence[Mapping[str, Any]],
    examples: Sequence[Mapping[str, Any]] = (),
) -> tuple[dict[str, Linked], list[dict[str, Any]]]:
    """Match a scenario's steps (the background first) against the definitions.

    Steps are mappings with ``keyword``, ``text`` and ``line``; ``examples`` are
    mappings with ``header``, ``rows`` and ``truncated``. An outline is matched
    once per example row with the values filled in. Returns the definitions
    linked (``id -> Linked``) and the steps that gave no link, each a dict with
    ``line``, ``keyword``, ``text``, ``status`` (``unmatched``, ``ambiguous`` or
    ``unknown``), ``candidates`` (at most ``MAX_CANDIDATES`` definition ids, the
    first in id order), ``total`` (how many candidates there are; for an outline
    step the largest count of one example row) and ``reason``.
    """
    everything = [*background, *steps]
    keywords = effective_keywords([s["keyword"] for s in everything])
    linked: dict[str, Linked] = {}
    problems: dict[tuple[int, str], dict[str, Any]] = {}
    rows = [(t.get("header", []), r) for t in examples for r in t.get("rows", [])]
    cut = any(t.get("truncated") for t in examples)
    scenario_lines = {id(s) for s in steps}
    for step, keyword in zip(everything, keywords):
        text = step["text"]
        variants = [text]
        if rows and id(step) in scenario_lines and "<" in text:
            variants = sorted({expand_row(text, header, row) for header, row in rows})
        results = [matcher.match(keyword, v) for v in variants]
        if cut and id(step) in scenario_lines and "<" in text:
            results.append(StepMatch(
                "unknown", (), "example rows beyond the limit were not checked"
            ))
        for result in results:
            if result.status == "matched":
                entry = linked.setdefault(result.definitions[0].id, Linked())
                if step["line"] not in entry.lines:
                    entry.lines.append(step["line"])
                entry.placeholders = entry.placeholders or result.placeholders
                continue
            problem = problems.setdefault(
                (step["line"], result.status),
                {
                    "line": step["line"], "keyword": step["keyword"], "text": text,
                    "status": result.status, "candidates": [], "total": 0,
                    "reason": result.reason,
                },
            )
            if result.definitions:
                # The first few ids over all rows; `total` is the largest count of one row.
                problem["candidates"] = sorted(
                    {*problem["candidates"], *(d.id for d in result.definitions)}
                )[:MAX_CANDIDATES]
                problem["total"] = max(problem["total"], result.total)
    for entry in linked.values():
        entry.lines.sort()
    return linked, sorted(problems.values(), key=lambda p: (p["line"], p["status"]))
