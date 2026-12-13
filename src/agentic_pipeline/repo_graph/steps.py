"""STEP_DEFINED_BY edges: which step definitions match a scenario's steps (part of #421).

Derived for the whole snapshot on every build, like ``TESTED_BY``: an edge
depends on a ``.feature`` file and on every step file, so no one file owns it.
The store replaces the set as a unit. It reads the ``step`` nodes of the step
files and the ``scenario`` nodes of the ``.feature`` files out of the facts and
never re-reads a file; the matching itself is ``stepmatch``.

One edge per scenario and step definition, scenario to definition, with the
step lines in its props. A step that matches several definitions gives no edge
and is stored as ambiguous with its candidates; one that matches none is stored
as unmatched; one that a definition that was not evaluated could match is
stored as unknown. The same step of an outline can give several results (one
per example row). Nothing is derived while the repository has no step
definition: every step would be "unmatched" and say nothing.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
from typing import Any

from .ir import EdgeRecord, FileFacts
from .stepmatch import (
    BEHAVE,
    EXACT_CONFIDENCE,
    PLACEHOLDER_CONFIDENCE,
    NOT_EVALUATED_LIMIT,
    Matcher,
    Meter,
    StepDef,
    match_scenario,
)

STEP_DEFINED_BY = "STEP_DEFINED_BY"
PASS_NAME = "step-match"
STEP_TYPE = "step"


@dataclass(frozen=True)
class StepLinks:
    """What the pass derives: edges, the steps that gave none, and a count."""

    edges: tuple[EdgeRecord, ...] = ()
    #: Rows of ``step_results``: scenario id, line, keyword, text, status, detail.
    rows: tuple[tuple[Any, ...], ...] = ()
    definitions: int = 0
    evaluated: int = 0
    #: Work units the build spent (compiling, matching); at most the limit plus one step.
    work: int = 0
    #: Definitions the work limit left unevaluated.
    cut: int = 0
    #: Nothing the steps depend on changed (no feature file, no step file): they were
    #: not derived and the store keeps the rows of the last build.
    unchanged: bool = False


def definitions_of(facts: dict[str, FileFacts]) -> list[StepDef]:
    """The step definitions of the snapshot, from the ``step`` nodes of the facts."""
    out: list[StepDef] = []
    for path in sorted(facts):
        for node in facts[path].nodes:
            if node.type != STEP_TYPE:
                continue
            props = node.props
            out.append(StepDef(
                node.id, str(props.get("flavor", "")), props.get("step_keyword"),
                str(props.get("kind", "unknown")), props.get("value"),
                str(props.get("flags", "")), props.get("reason"),
                NOT_EVALUATED_LIMIT if props.get("limit") else None,
            ))
    # `use_step_matcher` changes behave's syntax from where it is called on, so
    # no behave pattern of the repository is read once it is used.
    changed = any(
        node.props.get("matcher_changed")
        for known in facts.values() for node in known.nodes if node.type == STEP_TYPE
    )
    if changed:
        out = [
            StepDef(
                d.id, d.flavor, d.keyword, d.kind, d.value, d.flags, d.reason,
                "use_step_matcher is used in the repository",
            ) if d.flavor == BEHAVE else d
            for d in out
        ]
    return out


def has_step_facts(facts: FileFacts) -> bool:
    """Does a file hold step definitions or scenarios (what the steps depend on)?"""
    return any(node.type in (STEP_TYPE, "scenario") for node in facts.nodes)


def steps_unchanged(
    prior: dict[str, FileFacts], files: dict[str, FileFacts], removed: set[str] | tuple[str, ...]
) -> bool:
    """True if no file that changed, was added or was removed holds (or held) a step
    definition or a scenario, so the last build's results still hold. The facts of
    a changed file are those of before and after: a file that stopped being a step
    file counts."""
    if not prior:
        return False
    return not any(
        has_step_facts(facts)
        for facts in (*files.values(), *(prior[p] for p in (*files, *removed) if p in prior))
    )


def derive_steps(
    service: str, all_paths: list[str], facts: dict[str, FileFacts], meter: Meter | None = None
) -> StepLinks:
    """The edges and the unmatched, ambiguous and unknown steps of the snapshot."""
    del service, all_paths  # ids in the facts are complete; kept for the shape of the passes
    definitions = definitions_of(facts)
    if not definitions:
        return StepLinks()
    matcher = Matcher(definitions, meter)
    edges: list[EdgeRecord] = []
    rows: list[tuple[Any, ...]] = []
    for path in sorted(facts):
        known = facts[path]
        if known.lang != "gherkin":
            continue
        for node in known.nodes:
            if node.type != "scenario":
                continue
            props = node.props
            linked, problems = match_scenario(
                matcher,
                props.get("background", []),
                props.get("steps", []),
                props.get("examples", []),
            )
            for definition_id in sorted(linked):
                entry = linked[definition_id]
                first = entry.lines[0]
                edges.append(EdgeRecord(
                    node.id, definition_id, STEP_DEFINED_BY, "syntactic",
                    PLACEHOLDER_CONFIDENCE if entry.placeholders else EXACT_CONFIDENCE,
                    PASS_NAME, first, first,
                    {"lines": entry.lines, "placeholders": entry.placeholders},
                ))
            for problem in problems:
                rows.append((
                    node.id, problem["line"], problem["keyword"], problem["text"],
                    problem["status"],
                    json.dumps(
                        {
                            "candidates": problem["candidates"],
                            "total": problem["total"],
                            "reason": problem["reason"],
                        },
                        sort_keys=True,
                    ),
                ))
    edges.sort(key=lambda e: (e.src, e.dst))
    rows.sort(key=lambda r: (r[0], r[1], r[4]))
    return StepLinks(
        tuple(edges), tuple(rows), len(definitions), matcher.evaluated,
        matcher.meter.work, matcher.cut,
    )
