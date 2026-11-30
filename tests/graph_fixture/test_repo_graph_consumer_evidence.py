"""Behavior tests for the extraction pass's consumer evidence.

The graph's only edge type is ``CALLS``, so a name supplied as a parameter, read
as an attribute, used inside a ``with``, or named by a decorator has no edge at
all - which is how a contract view came to list live symbols as unconsumed. The
extraction pass emits that missing evidence as located use sites. These tests
pin each settled usage form, the declaration-only negative (``as_query_dict``),
determinism, and that the existing ``CALLS`` output is untouched.
"""

from __future__ import annotations

from pathlib import Path

from agentic_pipeline.repo_graph import extract


def _position(source: bytes, needle: str, occurrence: int = 0) -> tuple[int, int]:
    """Line and column of a literal in the source, computed rather than counted."""
    text = source.decode()
    index = -1
    for _ in range(occurrence + 1):
        index = text.index(needle, index + 1)
    return text.count("\n", 0, index) + 1, index - (text.rfind("\n", 0, index) + 1)


def _found(source: bytes, relative: str, symbol: str) -> list[tuple[str, int, int]]:
    """``(kind, line, column)`` for every use site of ``symbol``."""
    return [
        (record.kind, record.line, record.column)
        for record in extract.consumer_evidence(source, relative)
        if record.symbol == symbol
    ]


SEEDED_FIXTURE = b"""\
from pathlib import Path

import pytest


@pytest.fixture
def seeded(tmp_path: Path) -> Path:
    return tmp_path / "graph.json"


def test_view(self, seeded: Path) -> None:
    assert seeded.exists()
"""

REAL_FIXTURE = b"""\
def real() -> dict:
    return {}


def test_projection(self, real):
    return real()["counts"]
"""

PROPERTIES = b"""\
class Snapshot:
    @property
    def counts(self) -> dict:
        return {"nodes": 1}

    @property
    def lines(self) -> list[str]:
        return ["a"]


def report(snapshot: Snapshot) -> str:
    return f"{snapshot.counts} on {snapshot.lines}"
"""

WITH_POSITION = b"""\
def seeded():
    return 1


def test_context(self, seeded):
    with seeded:
        assert True
"""

DECORATOR_POSITION = b"""\
import pytest


@pytest.fixture
def thing():
    return 1


class Snapshot:
    @property
    def counts(self) -> int:
        return 1
"""

VALUE_POSITION = b"""\
UNTITLED = "draft"


def render(other) -> str:
    total = UNTITLED
    return other(total)
"""

DECLARATION_ONLY = b"""\
def as_query_dict(self) -> dict:
    return {}


class Record:
    def as_query_dict(self) -> dict:
        return {}
"""

BINDING_ONLY = b"""\
COUNT = 1


def bump() -> int:
    global COUNT
    total = COUNT
    return total
"""

CALLS_SOURCE = b"""\
from .helpers import helper_func


def render() -> str:
    rows = helper_func("ada")
    return rows
"""


class TestConsumerEvidenceForms:
    def test_annotated_test_parameter_is_a_consumer(self) -> None:
        records = extract.consumer_evidence(SEEDED_FIXTURE, "tests/test_view.py")

        assert _found(SEEDED_FIXTURE, "tests/test_view.py", "seeded") == [
            ("parameter", *_position(SEEDED_FIXTURE, "seeded: Path")),
            ("value", *_position(SEEDED_FIXTURE, "seeded.exists")),
        ]
        fixture_use = next(r for r in records if r.symbol == "seeded")
        assert fixture_use.file == "tests/test_view.py"
        assert fixture_use.module == "tests.test_view"

    def test_unannotated_fixture_parameter_is_a_consumer(self) -> None:
        assert _found(REAL_FIXTURE, "tests/test_projection.py", "real") == [
            ("parameter", *_position(REAL_FIXTURE, "real):")),
        ]

    def test_property_read_is_a_consumer(self) -> None:
        source, relative = PROPERTIES, "src/snapshot.py"

        assert _found(source, relative, "counts") == [
            ("property", *_position(source, "counts}")),
        ]
        assert _found(source, relative, "lines") == [
            ("property", *_position(source, "lines}")),
        ]

    def test_with_position_is_a_consumer(self) -> None:
        assert ("with", *_position(WITH_POSITION, "seeded:")) in _found(
            WITH_POSITION, "tests/test_context.py", "seeded"
        )

    def test_decorator_position_is_a_consumer(self) -> None:
        source, relative = DECORATOR_POSITION, "src/plugin.py"

        assert ("decorator", *_position(source, "pytest.fixture")) in _found(
            source, relative, "pytest"
        )
        assert ("decorator", *_position(source, "property\n")) in _found(
            source, relative, "property"
        )

    def test_value_position_is_a_consumer(self) -> None:
        assert _found(VALUE_POSITION, "src/render.py", "UNTITLED") == [
            ("value", *_position(VALUE_POSITION, "UNTITLED", 1)),
        ]


class TestNegativeCases:
    def test_declaration_alone_is_not_evidence(self) -> None:
        records = extract.consumer_evidence(DECLARATION_ONLY, "src/ir.py")

        assert [r for r in records if r.symbol == "as_query_dict"] == []

    def test_binding_targets_are_not_evidence(self) -> None:
        source, relative = BINDING_ONLY, "src/counters.py"

        assert _found(source, relative, "COUNT") == [
            ("value", *_position(source, "COUNT", 2))
        ], "the definition and the global statement are not use sites"
        assert _found(source, relative, "total") == [
            ("value", *_position(source, "total", 1))
        ], "the assignment target is a declaration, not a use"

    def test_languages_without_a_grammar_contribute_nothing(self) -> None:
        assert extract.consumer_evidence(b"export function x() { return 1; }\n", "web/x.ts") == ()
        assert extract.consumer_evidence(b"# nothing\n", "notes.md") == ()


class TestDeterminismAndCompatibility:
    def test_repeated_extraction_is_stable(self) -> None:
        first = extract.consumer_evidence(SEEDED_FIXTURE, "tests/test_view.py")
        second = extract.consumer_evidence(SEEDED_FIXTURE, "tests/test_view.py")

        assert first == second
        assert [(r.line, r.column) for r in first] == sorted(
            (r.line, r.column) for r in first
        )

    def test_existing_calls_edges_are_unchanged(
        self, tmp_path: Path
    ) -> None:
        repo = tmp_path / "svc"
        (repo / "pkg").mkdir(parents=True)
        (repo / "pkg" / "app.py").write_bytes(CALLS_SOURCE)

        facts = extract.extract_file(repo, "pkg/app.py", "svc")
        calls = [(e.type, e.dst, e.resolved, e.pass_name, e.span) for e in facts.edges]

        assert calls == [
            ("DEPENDS_ON", ".helpers", "declared", "parser-import", [1, 1]),
            ("CALLS", "helper_func", "syntactic", "parser-call", [5, 5]),
        ]

        # The new pass is additive: extracting with it in between changes nothing.
        extract.consumer_evidence(CALLS_SOURCE, "pkg/app.py")
        again = extract.extract_file(repo, "pkg/app.py", "svc")
        assert again.nodes == facts.nodes
        assert again.edges == facts.edges
