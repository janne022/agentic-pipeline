"""A definition named only in a registry is referenced, not dead.

Measured on this repository (2026-09-28): 17 actionable rows remained after the
call-expression and test-scaffolding fixes. Four of them - ``oracle_*`` in
``tools/probe_v0_ui_noise.py`` - are bound as *values* in a dispatch table::

    ORACLES = {"ui-list-no-empty-state": oracle_list_empty_state, ...}

The call extractor correctly records no ``CALLS`` edge for a name used as a
dict value, and the attribute-call path only matches a dotted callee, so the
consumer list is empty and the row reads as a contract nothing uses. It is
invoked through the registry.

``_contract_rows`` already claims the opposite in its own comment: "actionable
only when nothing in the repository names it at all". The code checked the
consumer list, not the repository, so the comment described a check that was
not there. This test is the comment, made executable.

The direction of the error matters: a mention-count suppressor can hide a dead
symbol, never invent one. Under-reporting a dead definition is recoverable -
read the source - while a list of 900 findings is not, so this errs down.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))

from agentic_pipeline.graph_view import _is_unmentioned  # noqa: E402


def test_a_name_appearing_only_at_its_definition_is_unmentioned() -> None:
    counts = {"is_empty": 1}
    assert _is_unmentioned("is_empty", counts) is True


def test_a_name_in_a_dispatch_table_is_mentioned() -> None:
    counts = {"oracle_list_empty_state": 2}  # g0:allow:secrets t_7a617981 — a symbol name
    assert _is_unmentioned("oracle_list_empty_state", counts) is False  # g0:allow:secrets t_7a617981 — a symbol name


def test_an_absent_name_is_unmentioned() -> None:
    """No data at all must not read as "referenced" and silence every row."""
    assert _is_unmentioned("never_seen", {}) is True


def test_a_name_mentioned_only_in_the_comment_block_is_still_a_mention() -> None:
    """Mentions are counted by occurrence, not by meaning; the reader decides."""
    assert _is_unmentioned("counts", {"counts": 2}) is False
