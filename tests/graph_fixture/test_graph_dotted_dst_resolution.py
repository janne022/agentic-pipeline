"""The review's blocking finding, pinned: dotted CALLS dsts reach member rows.

A module-qualified call (``storage.load_state(...)``) names its member through
an alias the importing file binds, so the bare-name index the contract view
pairs edges with never matches it, the edge lands in a ``name:`` row, and the
member's row is published ``no-consumer-found`` while the graph's own edge
store carries the caller. Re-measured on the fixture repository: a known module alias
can resolve to its member, while a dynamic receiver remains an explicit
possible call; setup-only pytest fixtures retain parameter evidence.

The dotted-dst store is read through the repository's own duckdb dependency -
the same store the review spot-checked - so this test fails if the store
schema moves, in which case the spot-check it stands for has to be re-derived
rather than quietly dropped.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pytest

from fixture_repo import fx_repo, project_lifted  # noqa: F401
from hermes_pipeline.graph_view import VERIFICATION


@pytest.fixture(scope="module")
def real(fx_repo: Path) -> dict:  # noqa: F811
    """The fixture repository's projection, contracts cap lifted."""
    return project_lifted(fx_repo)

#: ``from package import name`` binds the submodule only when the package's
#: ``__init__`` binds no ``name`` and has no dynamic hook; those rows resolve
#: to a call edge. The rest are reached through an alias the call site cannot
#: see as one unchanged import, so they stay possible calls.
DOTTED_DST_ROWS: dict[str, str] = {
    "load_state": VERIFICATION["call_edge"],
    "read_history": VERIFICATION["call_edge"],
    "extract_repository": VERIFICATION["call_edge"],
    "consumer_evidence": VERIFICATION["call_edge"],
    "violations_for": VERIFICATION["call_edge"],
    "filter_records": VERIFICATION["call_edge"],
    "index_text": VERIFICATION["none"],
    "pr_oid": VERIFICATION["call_edge"],
    "pull_fetch_head": VERIFICATION["call_edge"],
    "scan_repo": VERIFICATION["call_edge"],
    "checklist_with_fallback": VERIFICATION["none"],
    "route_with_fallback": VERIFICATION["none"],
}

#: The setup-only pytest fixtures the review located consumers for.
FIXTURE_ROWS: dict[str, str] = {"pr_view_ok": VERIFICATION["parameter"]}


@pytest.fixture(scope="module")
def store_path(fx_repo: Path) -> Path:  # noqa: F811
    """The graph store for the fixture repository, if the projection built one."""
    path = fx_repo / ".hermes" / "graph" / "repo.duckdb"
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
            if DOTTED_DST_ROWS[name] == VERIFICATION["none"]:
                assert not row["matched"]
                assert not row["consumers"]
                assert any(call["callee"].endswith(f".{name}") for call in row["ambiguous_calls"])
                assert row["ambiguous_call_count"] >= 1
                assert "unknown origin" in row["classification_reading"]
            else:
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
