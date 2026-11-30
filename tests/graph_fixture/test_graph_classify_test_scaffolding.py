"""Scaffolding inside a test module is not a dead contract.

Measured on this repository after rebasing onto main (2026-09-28): of 94
actionable rows, 77 were definitions living in a test module - ``fake_git``,
``boom``, ``spy``, ``BodyHandler``, ``feature_repo``. Every one is used: passed
as an argument, bound to a name, or referenced by the assertion that follows.
None is called, because a test helper is *supplied* to the code under test
rather than invoked by it, and the call extractor correctly records no
``CALLS`` edge for that.

Listing 77 of them as "published without consumer" trains a reader to skip the
whole contract view, which is the failure the classification exists to prevent.
The signal is the file, not the name: ``_is_test_name`` only catches
``test_*``, so these never reached it.

Deliberately NOT done here: a name-matcher in a test file is not a finding, but
neither is it a definition the production graph can vouch for, so the row is
reclassified as runner-invoked rather than deleted.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from agentic_pipeline.graph_view import _classify  # noqa: E402


def _row(name: str, file: str, *, in_graph: bool = True) -> dict:
    return {"name": name, "in_graph": in_graph, "file": file}


def test_a_monkeypatch_fake_in_a_test_module_is_not_a_dead_contract() -> None:
    row = _row("fake_git", "tests/test_ladder_base.py")
    assert _classify(row, frozenset()) == "runner-invoked"


def test_a_nested_helper_in_a_test_module_is_not_a_dead_contract() -> None:
    row = _row("boom", "tests/test_mergedecide.py")
    assert _classify(row, frozenset()) == "runner-invoked"


def test_the_same_name_in_production_is_still_a_finding() -> None:
    """The filter is scoped to test modules; a src/ definition is unchanged."""
    assert _classify(_row("fake_git", "src/agentic_pipeline/x.py"),
                     frozenset()) == "local-contract"


def test_a_test_module_class_is_not_a_dead_contract() -> None:
    assert _classify(_row("BodyHandler", "tests/test_jev_decide.py"),
                     frozenset()) == "runner-invoked"


def test_a_bare_unresolved_name_in_a_test_module_is_still_unresolved() -> None:
    """Scoping to runner-invoked must not silence local-unresolved there."""
    row = _row("definitely_missing", "tests/test_x.py", in_graph=False)
    assert _classify(row, frozenset()) == "local-unresolved"
