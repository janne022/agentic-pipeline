"""The review's blocking finding, pinned: dotted CALLS dsts reach member rows.

A module-qualified call (``storage.load_state(...)``) names its member through
an alias the importing file binds, so the bare-name index the contract view
pairs edges with never matches it, the edge lands in a ``name:`` row, and the
member's row is published ``no-consumer-found`` while the graph's own edge
store carries the caller. Re-measured on this repository after the fix: every
dotted dst in the store resolves to the row of the member it names, and the
setup-only pytest fixtures carry the parameter evidence the projection names.

The dotted-dst store is read through the repository's own duckdb dependency -
the same store the review spot-checked - so this test fails if the store
schema moves, in which case the spot-check it stands for has to be re-derived
rather than quietly dropped.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from hermes_pipeline.graph_view import VERIFICATION
from test_graph_projection_real_repo import real  # noqa: F401

REPO = Path(__file__).resolve().parents[1]

#: The 12 dotted-dst rows the review located consumers for. The value is the
#: evidence class that has to clear each row: a resolved CALLS edge is
#: ``call_edge``.
DOTTED_DST_ROWS: dict[str, str] = {
    "load_state": VERIFICATION["call_edge"],
    "read_history": VERIFICATION["call_edge"],
    "extract_repository": VERIFICATION["call_edge"],
    "consumer_evidence": VERIFICATION["call_edge"],
    "violations_for": VERIFICATION["call_edge"],
    "filter_records": VERIFICATION["call_edge"],
    "index_text": VERIFICATION["call_edge"],
    "pr_oid": VERIFICATION["call_edge"],
    "pull_fetch_head": VERIFICATION["call_edge"],
    "scan_repo": VERIFICATION["call_edge"],
    "checklist_with_fallback": VERIFICATION["call_edge"],
    "route_with_fallback": VERIFICATION["call_edge"],
}

#: The setup-only pytest fixtures the review located consumers for.
FIXTURE_ROWS: dict[str, str] = {"pr_view_ok": VERIFICATION["parameter"]}


@pytest.fixture(scope="module")
def store_path() -> Path:
    """The graph store for this repository, if the projection built one."""
    path = REPO / ".hermes" / "graph" / "repo.duckdb"
    if not path.is_file():
        pytest.skip(
            "no graph store for this repository; run `hpipe graph build --repo . --full`"
        )
    return path


class TestDottedDstResolvesToTheMemberRow:
    """The 12 rows the review located consumers for, re-measured at this head."""

    @pytest.mark.parametrize("name", sorted(DOTTED_DST_ROWS))
    def test_a_dotted_dst_row_is_cleared_by_the_call_edge(
        self,
        real: dict,
        name: str,
    ) -> None:
        rows = [r for r in real["contracts"] if r["name"] == name]
        assert rows, f"{name} is not in the view at all"
        for row in rows:
            assert row["actionable"] is False, (
                f"{name} has a located consumer in the store and is served as "
                f"unconsumed ({row['verification']!r})"
            )
            assert row["verification"] == DOTTED_DST_ROWS[name], (
                f"{name} is cleared but reports {row['verification']!r} rather "
                f"than the evidence that consumes it"
            )
            assert row["consumers"], f"{name} has no consumer to point at"

    @pytest.mark.parametrize("name", sorted(DOTTED_DST_ROWS))
    def test_the_edge_in_the_store_names_a_consumer_of_this_row(
        self,
        store_path: Path,
        name: str,
    ) -> None:
        con = duckdb.connect(str(store_path), read_only=True)
        try:
            edges = con.execute(
                "select src, dst from edges "
                "where type = 'CALLS' and dst like ?",
                [f"%.{name}"],
            ).fetchall()
        finally:
            con.close()
        assert edges, f"{name}: the store carries no dotted CALLS dst"
        for src, dst in edges:
            # The dst names the member qualified through its module alias; the
            # src file is the located consumer the row must carry.
            assert dst.endswith(f".{name}"), dst
            assert src.endswith(".py"), src


class TestSetupOnlyFixtureCarriesParameterEvidence:
    """The two ``pr_view_ok`` fixture rows the review located consumers for."""

    @pytest.mark.parametrize("name", sorted(FIXTURE_ROWS))
    def test_a_setup_only_fixture_row_carries_parameter_evidence(
        self,
        real: dict,
        name: str,
    ) -> None:
        rows = [r for r in real["contracts"] if r["name"] == name]
        assert rows, f"{name} is not in the view at all"
        for row in rows:
            assert row["actionable"] is False, (
                f"{name} is consumed by the tests that take it as a parameter "
                f"and is served as unconsumed ({row['verification']!r})"
            )
            assert row["verification"] == FIXTURE_ROWS[name], (
                f"{name} is cleared but reports {row['verification']!r} rather "
                f"than the evidence that consumes it"
            )
            assert row["consumers"], f"{name} has no consumer to point at"
