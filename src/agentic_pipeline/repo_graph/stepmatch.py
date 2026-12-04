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
parameter type, a flag or syntax Python's ``re`` reads differently, a pattern
that could be slow. A step is never guessed: a definition that was not
evaluated and could match makes an unmatched step "unknown".

A pattern comes from the repository and must not be able to hang the build.
Regular expressions are evaluated only if ``regex_problem`` finds none (see
there); the length of pattern and step text is limited.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
import re
from typing import Any, Mapping, Sequence

CUCUMBER = "cucumber"
PYTEST_BDD = "pytest-bdd"
BEHAVE = "behave"

MAX_PATTERN_CHARS = 300
MAX_TEXT_CHARS = 200
#: Unbounded repetitions (``*``, ``+``, ``{n,}``) in one regular expression.
#: With the text limit this bounds the worst case at a polynomial of low degree.
MAX_UNBOUNDED = 3
MAX_REPEAT = 100
#: ``.*`` / ``.+?`` style parameters in one pattern.
MAX_WILDCARDS = 3
MAX_PARAMETERS = 12

EXACT_CONFIDENCE = 0.95
PLACEHOLDER_CONFIDENCE = 0.8

_STRING = (
    r"(?:\"[^\"\\]*(?:\\.[^\"\\]*)*\"|'[^'\\]*(?:\\.[^'\\]*)*')"
)
_EXPRESSION_PARAMETERS = {
    "int": (r"-?\d+", False),
    "float": (r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)", False),
    "word": (r"[^\s]+", False),
    "string": (_STRING, False),
    "": (r".*", True),
}
_PARSE_SPECS = {
    "d": (r"[-+ ]?\d+", False),
    "f": (r"[-+ ]?\d+\.\d+", False),
    "w": (r"\w+", False),
    "": (r".+?", True),
}
_FIELD_NAME = re.compile(r"^(?:[A-Za-z_][\w.\[\]-]*)?$")
_BRACES = re.compile(r"\{(\d+)(?:(,)(\d*))?\}")


class _Unsupported(Exception):
    """The pattern is valid but outside what is evaluated; ``args[0]`` says why."""


# --------------------------------------------------------------------------
# The regular expression check
# --------------------------------------------------------------------------


class _Frame:
    def __init__(self, carry: bool) -> None:
        self.alt = False
        self.repeat = False
        self.saved_carry = carry  # the parent's state when the group opened


def regex_problem(pattern: str, *, js: bool) -> str | None:
    """Why ``pattern`` is not evaluated, or None.

    An explicit, simple and strict check, not a proof of speed. It refuses
    what makes a backtracking engine exponential or hard to bound:

    * nested repetition: a group that holds any repetition (``*``, ``+``, ``?``,
      ``{n,m}``) and is itself repeated more than once, for example ``(a+)+`` or
      ``(a?){50}``;
    * an alternation inside a group that is repeated more than once, for
      example ``(a|a)*``;
    * two unbounded repetitions next to each other, for example ``\\d+\\d*``;
    * back references, look-around, conditionals, inline flags and every group
      other than ``(``, ``(?:`` and ``(?P<name>``;
    * more than ``MAX_UNBOUNDED`` unbounded repetitions, or a count above
      ``MAX_REPEAT``, and a pattern longer than ``MAX_PATTERN_CHARS``.

    What is left is polynomial of degree at most ``MAX_UNBOUNDED`` in the
    length of the step text, which the text limit keeps small. A harmless
    pattern may be refused; a slow one is not accepted. With ``js`` it also
    refuses escapes and syntax that JavaScript and Python's ``re`` read
    differently (``\\p{..}``, named groups with ``(?<name>``, ``\\u{..}``).
    """
    if len(pattern) > MAX_PATTERN_CHARS:
        return f"pattern longer than {MAX_PATTERN_CHARS} characters"
    stack = [_Frame(False)]
    unbounded = 0
    # State of the current frame: the last atom (None: nothing to repeat), the
    # facts a repeated group needs, and the "unbounded neighbour" flags.
    last: tuple[bool, bool, bool] | None = None  # (is_group, inner_alt, inner_repeat)
    quantified = False
    last_unbounded = False
    carry = False
    size = len(pattern)
    i = 0

    def atom(group: tuple[bool, bool, bool] = (False, False, False)) -> None:
        nonlocal last, quantified, carry, last_unbounded
        carry = last_unbounded
        last_unbounded = False
        last = group
        quantified = False

    while i < size:
        char = pattern[i]
        if char == "\\":
            if i + 1 >= size:
                return "pattern ends with a backslash"
            nxt = pattern[i + 1]
            if nxt.isdigit() and nxt != "0":
                return "back reference"
            if nxt == "k":
                return "back reference"
            if js and nxt in "pPcAZzGhHRXLNQE":
                return f"escape \\{nxt} is read differently in JavaScript and Python"
            if js and nxt == "u" and pattern[i + 2:i + 3] == "{":
                return "escape \\u{...} is read differently in JavaScript and Python"
            if nxt in "bBAZ":
                last = None
                last_unbounded = False
                carry = False
            else:
                atom()
            i += 2
            continue
        if char == "[":
            j = i + 1
            if j < size and pattern[j] == "^":
                j += 1
            if j < size and pattern[j] == "]":
                j += 1
            while j < size and pattern[j] != "]":
                j += 2 if pattern[j] == "\\" else 1
            if j >= size:
                return "unterminated character class"
            atom()
            i = j + 1
            continue
        if char == "(":
            if pattern.startswith("(?", i):
                if pattern.startswith("(?:", i):
                    i += 3
                elif not js and pattern.startswith("(?P<", i) and ">" in pattern[i:]:
                    i = pattern.index(">", i) + 1
                else:
                    return "group syntax other than (...), (?:...) and (?P<name>...)"
            else:
                i += 1
            stack.append(_Frame(last_unbounded))
            last, quantified, last_unbounded, carry = None, False, False, False
            continue
        if char == ")":
            if len(stack) == 1:
                return "unbalanced parenthesis"
            frame = stack.pop()
            if frame.repeat:
                stack[-1].repeat = True
            carry = frame.saved_carry
            last_unbounded = False
            last = (True, frame.alt, frame.repeat)
            quantified = False
            i += 1
            continue
        if char == "|":
            stack[-1].alt = True
            last, quantified, last_unbounded, carry = None, False, False, False
            i += 1
            continue
        if char in "^$":
            last, last_unbounded, carry = None, False, False
            i += 1
            continue
        low = high = None
        width = 0
        if char in "*+?":
            low, high, width = {"*": (0, None), "+": (1, None), "?": (0, 1)}[char] + (1,)
        elif char == "{":
            found = _BRACES.match(pattern, i)
            if found and last is not None:
                low = int(found.group(1))
                high = (
                    low if found.group(2) is None
                    else (int(found.group(3)) if found.group(3) else None)
                )
                width = found.end() - i
        if width:
            if last is None:
                return "repetition without something to repeat"
            if quantified:
                return "repetition of a repetition"
            if low > MAX_REPEAT or (high is not None and high > MAX_REPEAT):
                return f"repeat count above {MAX_REPEAT}"
            repeating = high is None or high > 1
            if repeating and last[0] and (last[1] or last[2]):
                return "nested repetition or alternation in a repeated group"
            stack[-1].repeat = True
            if high is None:
                unbounded += 1
                if unbounded > MAX_UNBOUNDED:
                    return f"more than {MAX_UNBOUNDED} unbounded repetitions"
                if carry:
                    return "two unbounded repetitions next to each other"
                last_unbounded = True
            quantified = True
            i += width
            if i < size and pattern[i] == "?":
                i += 1
            elif i < size and pattern[i] == "+":
                return "possessive repetition"
            continue
        atom()
        i += 1
    if len(stack) > 1:
        return "unterminated group"
    return None


# --------------------------------------------------------------------------
# Compiling a pattern
# --------------------------------------------------------------------------


@dataclass(frozen=True)
class Compiled:
    """A pattern ready to match, or the reason it is not evaluated."""

    regex: Any = None  # re.Pattern | None
    exact: str | None = None
    search: bool = False
    placeholders: bool = False
    reason: str | None = None

    @property
    def evaluated(self) -> bool:
        return self.reason is None

    def matches(self, text: str) -> bool:
        if self.exact is not None:
            return text == self.exact
        if self.regex is None:
            return False
        found = self.regex.search(text) if self.search else self.regex.fullmatch(text)
        return found is not None


def _refuse(reason: str) -> Compiled:
    return Compiled(reason=reason)


@lru_cache(maxsize=8192)
def compile_pattern(
    flavor: str, kind: str, value: str | None, flags: str = "", reason: str | None = None
) -> Compiled:
    """Compile one definition's pattern; never raises.

    ``kind`` is ``expression`` (Cucumber expression), ``literal`` (exact text),
    ``parse`` or ``cfparse``, ``regex``, or ``unknown`` (the extractor could not
    read the pattern; ``reason`` says why).
    """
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
            source, placeholders = _expression(value)
            return Compiled(re.compile(source), placeholders=placeholders)
        if kind in ("parse", "cfparse"):
            source, placeholders = _parse_format(value)
            # parse and cfparse match whole text and ignore case by default.
            return Compiled(re.compile(source, re.IGNORECASE), placeholders=placeholders)
        if kind == "regex":
            return _regex(flavor, value, flags)
    except _Unsupported as exc:
        return _refuse(str(exc))
    except re.error as exc:
        return _refuse(f"not a pattern Python's re reads ({exc})")
    return _refuse(f"unknown pattern kind {kind}")


def _regex(flavor: str, value: str, flags: str) -> Compiled:
    js = flavor == CUCUMBER
    if flavor == BEHAVE:
        return _refuse("behave regular expressions depend on use_step_matcher")
    if set(flags) - ({"i"} if js else set()):
        return _refuse(f"regular expression flag {flags!r} is read differently in Python")
    problem = regex_problem(value, js=js)
    if problem:
        return _refuse(problem)
    options = (re.ASCII if js else 0) | (re.IGNORECASE if "i" in flags else 0)
    return Compiled(re.compile(value, options), search=js, placeholders=True)


def _expression(text: str) -> tuple[str, bool]:
    parts: list[str] = []
    placeholders = False
    wildcards = parameters = 0
    for token in re.split(r"(\s+)", text):
        if not token:
            continue
        if token.isspace():
            parts.append(re.escape(token))
            continue
        regex, params, wild = _expression_word(token)
        parts.append(regex)
        parameters += params
        wildcards += wild
        placeholders = placeholders or params > 0 or "(?:" in regex
    if parameters > MAX_PARAMETERS or wildcards > MAX_WILDCARDS:
        raise _Unsupported("too many parameters")
    return "^" + "".join(parts) + "$", placeholders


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


def _expression_word(word: str) -> tuple[str, int, int]:
    """Regex of one whitespace-free word; counts of parameters and wildcards."""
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
        return "(?:" + "|".join(re.escape(a) for a in alternatives) + ")", 0, 0
    out: list[str] = []
    params = wild = 0
    after_parameter = False
    i = 0
    while i < len(word):
        char = word[i]
        if char == "\\":
            if i + 1 >= len(word):
                raise _Unsupported("expression ends with a backslash")
            out.append(re.escape(word[i + 1]))
            after_parameter = False
            i += 2
            continue
        if char == "{":
            end = word.find("}", i)
            if end < 0:
                raise _Unsupported("unbalanced brace in expression")
            name = word[i + 1:end]
            if name not in _EXPRESSION_PARAMETERS:
                raise _Unsupported(f"custom parameter type {{{name}}}")
            if after_parameter:
                raise _Unsupported("two parameters next to each other")
            regex, wildcard = _EXPRESSION_PARAMETERS[name]
            out.append(f"({regex})")
            params += 1
            wild += 1 if wildcard else 0
            after_parameter = True
            i = end + 1
            continue
        if char == "(":
            end = word.find(")", i)
            inner = word[i + 1:end] if end >= 0 else ""
            if end < 0 or not inner or any(c in inner for c in "({}/\\"):
                raise _Unsupported("optional text that is not plain")
            out.append("(?:" + re.escape(inner) + ")?")
            params += 1
            after_parameter = False
            i = end + 1
            continue
        if char in ")}":
            raise _Unsupported("unbalanced bracket in expression")
        out.append(re.escape(char))
        after_parameter = False
        i += 1
    return "".join(out), params, wild


def _parse_format(text: str) -> tuple[str, bool]:
    out: list[str] = []
    placeholders = False
    wildcards = fields = 0
    after_field = False
    i = 0
    while i < len(text):
        two = text[i:i + 2]
        if two in ("{{", "}}"):
            out.append(re.escape(text[i]))
            after_field = False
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
            if after_field:
                raise _Unsupported("two fields next to each other")
            regex, wildcard = _PARSE_SPECS[spec]
            out.append(f"({regex})")
            fields += 1
            wildcards += 1 if wildcard else 0
            placeholders = True
            after_field = True
            i = end + 1
            continue
        if char == "}":
            raise _Unsupported("unbalanced brace in parse pattern")
        out.append(re.escape(char))
        after_field = False
        i += 1
    if fields > MAX_PARAMETERS or wildcards > MAX_WILDCARDS:
        raise _Unsupported("too many fields")
    return "^" + "".join(out) + "$", placeholders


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
    """``matched`` (one definition), ``ambiguous`` (several), ``unmatched``, ``unknown``."""

    status: str
    definitions: tuple[StepDef, ...] = ()
    reason: str | None = None
    placeholders: bool = False


class Matcher:
    """The definitions of a repository, compiled once, answering many steps."""

    def __init__(self, definitions: Sequence[StepDef]) -> None:
        self.definitions = tuple(sorted(definitions, key=lambda d: d.id))
        self._compiled = [(d, d.compiled()) for d in self.definitions]
        self._cache: dict[tuple[str | None, str], StepMatch] = {}

    def match(self, keyword: str | None, text: str) -> StepMatch:
        """Match step ``text`` whose effective keyword is ``keyword`` (lower case, or None)."""
        key = (keyword, text)
        found = self._cache.get(key)
        if found is None:
            found = self._cache[key] = self._match(keyword, text)
        return found

    def _match(self, keyword: str | None, text: str) -> StepMatch:
        if len(text) > MAX_TEXT_CHARS:
            return StepMatch("unknown", reason=f"step text longer than {MAX_TEXT_CHARS} characters")
        hits: list[StepDef] = []
        unsure: list[StepDef] = []
        unread: list[StepDef] = []
        placeholders = False
        for definition, compiled in self._compiled:
            keyed = definition.keyword is not None
            if keyed and keyword is not None and definition.keyword != keyword:
                continue
            if not compiled.evaluated:
                unread.append(definition)
            elif compiled.matches(text):
                if keyed and keyword is None:
                    unsure.append(definition)
                else:
                    hits.append(definition)
                    placeholders = placeholders or compiled.placeholders
        if unsure:
            return StepMatch(
                "unknown", (*hits, *unsure),
                "the keyword of a leading And, But or * is not known",
            )
        if len(hits) == 1:
            return StepMatch("matched", tuple(hits), None, placeholders)
        if len(hits) > 1:
            return StepMatch("ambiguous", tuple(hits))
        if unread:
            return StepMatch(
                "unknown", tuple(unread),
                "a step definition that was not evaluated could match",
            )
        return StepMatch("unmatched")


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
    ``unknown``), ``candidates`` (definition ids) and ``reason``.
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
                    "status": result.status, "candidates": [], "reason": result.reason,
                },
            )
            for definition in result.definitions:
                if definition.id not in problem["candidates"]:
                    problem["candidates"].append(definition.id)
    for entry in linked.values():
        entry.lines.sort()
    ordered = sorted(problems.values(), key=lambda p: (p["line"], p["status"]))
    for problem in ordered:
        problem["candidates"].sort()
    return linked, ordered
