"""A small deterministic Gherkin reader for the repository graph.

Standard library only. It reads what the graph needs from an English
``.feature`` file: the feature (name, tags, line span) and its scenarios
(keyword, name, tags, line span, steps). It is a line parser, not a full
Gherkin implementation: no other languages, no AST of tables or doc strings.
Anything it cannot read as an English feature raises ``GherkinError`` and the
caller degrades the file instead of failing the build.

Line numbers are one-based and inclusive. A scenario's span runs from its
keyword line to its last content line (a step, table row, doc string line,
description line or ``Examples`` line); the tags above it belong to it but are
not part of the span, and comments and blank lines never extend a span.
"""

from __future__ import annotations

from dataclasses import dataclass
import re

__all__ = [
    "Feature",
    "GherkinError",
    "Scenario",
    "Step",
    "parse_feature",
    "parse_feature_bytes",
]

_KEYWORD = re.compile(
    r"^(Scenario Outline|Scenario Template|Scenarios|Scenario|Examples|Example"
    r"|Feature|Rule|Background):\s*(.*)$"
)
_STEP = re.compile(r"^(Given|When|Then|And|But|\*)\s+(.*)$")
_LANGUAGE = re.compile(r"^#\s*language\s*:\s*(\S+)\s*$", re.IGNORECASE)
_DOC_STRING = ('"""', "```")
_SCENARIO_KEYWORDS = {
    "Scenario",
    "Example",
    "Scenario Outline",
    "Scenario Template",
}


class GherkinError(ValueError):
    """The file is not an English Gherkin feature this reader understands."""


@dataclass(frozen=True)
class Step:
    keyword: str
    text: str
    line: int


@dataclass(frozen=True)
class Scenario:
    keyword: str
    name: str
    tags: tuple[str, ...]
    start: int
    end: int
    steps: tuple[Step, ...]
    #: Name of the enclosing ``Rule``, or ``None``.
    rule: str | None = None


@dataclass(frozen=True)
class Feature:
    name: str
    tags: tuple[str, ...]
    start: int
    end: int
    scenarios: tuple[Scenario, ...]
    #: Steps of the ``Background`` blocks, which are not scenarios.
    background: tuple[Step, ...] = ()


class _Open:
    """A scenario being read."""

    def __init__(self, keyword: str, name: str, tags: list[str], start: int, rule: str | None):
        self.keyword = keyword
        self.name = name
        self.tags = tags
        self.start = start
        self.end = start
        self.steps: list[Step] = []
        self.rule = rule

    def close(self) -> Scenario:
        return Scenario(
            self.keyword, self.name, tuple(self.tags), self.start, self.end,
            tuple(self.steps), self.rule,
        )


def parse_feature_bytes(data: bytes) -> Feature:
    """Parse UTF-8 bytes (a BOM is allowed); anything else is a ``GherkinError``."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise GherkinError(f"not valid UTF-8: {exc.reason}") from exc
    return parse_feature(text)


def parse_feature(text: str) -> Feature:
    if text.startswith("﻿"):
        text = text[1:]
    lines = re.split(r"\r\n|\r|\n", text)

    feature_name: str | None = None
    feature_tags: tuple[str, ...] = ()
    feature_start = 0
    last_content = 0
    scenarios: list[Scenario] = []
    background: list[Step] = []
    current: _Open | None = None
    in_background = False
    rule: str | None = None
    pending: list[str] = []
    fence: str | None = None

    def touch(number: int) -> None:
        nonlocal last_content
        last_content = number
        if current is not None:
            current.end = number

    for number, raw in enumerate(lines, start=1):
        line = raw.strip()
        if fence is not None:
            touch(number)
            if line.startswith(fence):
                fence = None
            continue
        if not line:
            continue
        if line.startswith("#"):
            match = _LANGUAGE.match(line)
            if match and feature_name is None and match.group(1).lower() != "en":
                raise GherkinError(f"unsupported language: {match.group(1)}")
            continue
        if line.startswith("@"):
            pending.extend(_tags(line))
            continue
        keyword = _KEYWORD.match(line)
        if keyword:
            word, title = keyword.group(1), keyword.group(2).strip()
            if word == "Feature":
                if feature_name is not None:
                    raise GherkinError("more than one Feature")
                feature_name, feature_tags = title, tuple(pending)
                feature_start = number
                pending = []
                last_content = number
                continue
            if feature_name is None:
                raise GherkinError("content before Feature")
            if word == "Rule":
                current = _finish(current, scenarios)
                in_background = False
                rule = title
                pending = []
                touch(number)
                continue
            if word == "Background":
                current = _finish(current, scenarios)
                in_background = True
                pending = []
                touch(number)
                continue
            if word in _SCENARIO_KEYWORDS:
                current = _finish(current, scenarios)
                in_background = False
                current = _Open(word, title, pending, number, rule)
                pending = []
                touch(number)
                continue
            # Examples / Scenarios: a table of the outline above, not a scenario.
            pending = []
            touch(number)
            continue
        if feature_name is None:
            raise GherkinError("content before Feature")
        pending = []
        if line.startswith(_DOC_STRING):
            fence = line[:3]
            touch(number)
            continue
        step = _STEP.match(line)
        if step and (current is not None or in_background):
            parsed = Step(step.group(1), step.group(2).strip(), number)
            if in_background:
                background.append(parsed)
            elif current is not None:
                current.steps.append(parsed)
        touch(number)

    if fence is not None:
        raise GherkinError("unclosed doc string")
    if feature_name is None:
        raise GherkinError("no Feature: line")
    _finish(current, scenarios)
    return Feature(
        feature_name, feature_tags, feature_start, max(last_content, feature_start),
        tuple(scenarios), tuple(background),
    )


def _finish(current: _Open | None, scenarios: list[Scenario]) -> None:
    if current is not None:
        scenarios.append(current.close())
    return None


def _tags(line: str) -> list[str]:
    tags: list[str] = []
    for token in line.split():
        if token.startswith("#"):
            break
        if token.startswith("@"):
            tags.append(token)
    return tags
