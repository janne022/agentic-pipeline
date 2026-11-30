"""A contract row must not report a call expression as a missing definition.

Measured on this repository after rebasing onto main (2026-09-28): the
classifier reported three ``local-unresolved`` rows whose "name" was a whole
``type("P", (), {...})`` call expression, produced by a mock helper that calls
the builtin ``type``. A call expression is not a symbol, so it can never have a
definition to find - reporting it as a missing contract is a finding about the
report, not about the code.

Both cases here were found by the projection's own real-repository test, which
is the check that can fail; the synthetic fixture in
``test_graph_projection.py`` contains neither shape and passed the whole time.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from agentic_pipeline.graph_view import _classify  # noqa: E402


def _row(name: str, *, in_graph: bool) -> dict:
    return {"name": name, "in_graph": in_graph}


def test_a_call_expression_is_not_an_unresolved_contract() -> None:
    """``type("P", (), {...})`` is the builtin being called, not a symbol."""
    expression = (
        'type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})'
    )
    assert _classify(_row(expression, in_graph=False), frozenset()) == (
        "stdlib-or-builtin"
    )


def test_a_dotted_attribute_inside_a_call_expression_is_not_a_symbol() -> None:
    assert _classify(
        _row("types.SimpleNamespace(a=1)()", in_graph=False), frozenset()
    ) == ("attribute-call")


def test_a_genuinely_missing_bare_name_is_still_local_unresolved() -> None:
    """The filter must not swallow the finding it exists to keep."""
    assert _classify(_row("definitely_not_defined_here", in_graph=False),
                     frozenset()) == "local-unresolved"
