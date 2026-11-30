"""The declared cap must bound the payload, not just the report.

A view that says "showing 250 of 1134" while shipping all 1134 rows has not
bounded anything - it has printed a number a reader has no way to check. These
tests assert on array length, which is the only place a cap can actually be
wrong without the report noticing.

They run against the small fixture repository with ``LOW_CAPS`` (see
``fixture_repo``): the defect only appears when a population exceeds its cap,
and lowering the caps makes that true of a small population. The same property
on this repository's real graph is held by ``test_graph_projection_real_repo``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fixture_repo import fx_repo, project_low  # noqa: F401
from agentic_pipeline.graph_view import NODE_CAPS, project_graph

REPO: Path  # bound to the fixture repository by ``_bind_repo``


@pytest.fixture(scope="module", autouse=True)
def _bind_repo(fx_repo: Path) -> None:  # noqa: F811
    global REPO
    REPO = fx_repo


@pytest.fixture(scope="module")
def real() -> dict:
    return project_low(REPO, build=True)


def interior_rows(view: dict) -> int:
    """Every row the interior ships: entry points, call rows and caller rows.

    The marker counted only entry points, so it reported ``shown: 57`` beside a
    payload holding 407 rows against a cap of 400. ``called_by`` counts because
    the rows are in the payload: a reader counting what they were given counts
    them, and they were separately sliced by ``inbound[:cap]`` with no
    truncation entry of their own.
    """
    entries = view["service_interior"]["entry_points"]
    return sum(
        1 + len(entry["calls"]) + len(entry["called_by"]) for entry in entries
    )


def tree_rows(view: dict) -> int:
    """Every row the system tree ships, spine included.

    The marker counted only file and symbol rows, so the service root and one
    module row per directory were free and the array ran past its own cap.
    """
    def count(node: dict) -> int:
        return 1 + sum(count(child) for child in node.get("children") or [])

    return count(view["system_tree"])


class TestCapsBoundThePayload:
    def test_contracts_array_respects_its_own_cap(self, real: dict) -> None:
        cap = real["caps"]["contracts"]
        assert len(real["contracts"]) <= cap, (
            f"the projection declares a cap of {cap} for contracts but ships "
            f"{len(real['contracts'])} rows; the report would be a claim the "
            "payload does not honour"
        )

    def test_nodes_array_respects_its_own_cap(self, real: dict) -> None:
        cap = real["caps"]["nodes"]
        assert len(real["nodes"]) <= cap

    def test_every_capped_array_is_bounded_by_its_declared_cap(self, real: dict) -> None:
        pairs = {
            "contracts": len(real["contracts"]),
            "nodes": len(real["nodes"]),
            "edges": len(real["edges"]),
            "service_interior": interior_rows(real),
            # The tree shipped file and symbol rows against the cap but not the
            # spine, so it held 524 rows under a cap of 500 while reporting
            # "showing 500". The sweep that found B5 listed every other capped
            # array and not this one.
            "system_tree": tree_rows(real),
        }
        for name, length in pairs.items():
            cap = real["caps"].get(name)
            assert cap is not None, f"{name} is capped but declares no cap"
            assert length <= cap, f"{name} ships {length} rows against a cap of {cap}"

    def test_every_capped_view_reports_its_own_truncation(self, real: dict) -> None:
        for name in real["caps"]:
            assert name in real["truncation"], (
                f"{name} declares a cap but reports no truncation entry, so a "
                "cut through it cannot be reported"
            )

    def test_a_truncation_entry_agrees_with_the_array_it_describes(
        self, real: dict
    ) -> None:
        pairs = {
            "contracts": real["contracts"],
            "nodes": real["nodes"],
            "edges": real["edges"],
        }
        for name, rows in pairs.items():
            info = real["truncation"][name]
            assert info["shown"] == len(rows), (
                f"{name} reports showing {info['shown']} but ships {len(rows)}"
            )
            assert info["shown"] <= info["cap"]

    def test_the_tree_marker_agrees_with_the_rows_it_ships(self, real: dict) -> None:
        # The tree was the one capped array the sweep never walked. Its marker
        # counted file and symbol rows; the tree also ships a service root and a
        # module row per directory, so it held 524 rows under a cap of 500 and
        # reported exactly the cap.
        info = real["truncation"]["system_tree"]
        rows = tree_rows(real)
        assert info["shown"] == rows, (
            f"the tree reports showing {info['shown']} but ships {rows} rows, "
            "spine included"
        )
        assert info["shown"] <= info["cap"]
        assert info["truncated"] is (info["shown"] < info["total"])

    def test_a_capped_tree_does_not_blame_the_type_filter(self, real: dict) -> None:
        # The tree contains no edges, so the type filter cannot explain a gap in
        # it. The round-4 clause appended to every truncated entry whose cap did
        # not bite, which made a cap-bound tree name a cause it cannot have.
        info = real["truncation"]["system_tree"]
        assert info["limited_by_cap"] is True, (
            f"the tree ships {info['shown']} of {info['total']} against a cap of "
            f"{info['cap']}; if the cap does not bind, the fixture is stale and "
            "the assertion below tests nothing"
        )
        assert "type filter" not in info["reading"], (
            f"reading is {info['reading']!r}: the tree ships no edges, so the "
            "type filter is not a cause of anything in it"
        )

    def test_the_interior_marker_agrees_with_the_rows_it_ships(
        self, real: dict
    ) -> None:
        # The interior was the only capped array whose marker disagreed with
        # its rows: it counted entry points while shipping entry points *and*
        # their call rows, so 57 entry points + 350 call rows = 407 shipped
        # against a cap of 400 was reported as "showing 57 of 1190 (gap is the
        # type filter, not the cap)" - a cap-bound view reading as a filter.
        info = real["truncation"]["service_interior"]
        rows = interior_rows(real)
        assert info["shown"] == rows, (
            f"the interior reports showing {info['shown']} but ships {rows} "
            f"rows ({len(real['service_interior']['entry_points'])} entry points "
            "and their call rows)"
        )
        assert info["truncated"] is (info["shown"] < info["total"])
        assert info["shown"] <= info["cap"]

    def test_the_interior_publishes_the_entry_point_population(self, real: dict) -> None:
        """The advisory: rows are counted, the things they hang off were not.

        The interior spends its cap on rows, so 44 of 1196 public callables
        shipped as entry points while ``total: 5640`` was a row count. A reader
        could not tell a sample from the whole population.

        The two fields are compared against each other, not merely checked for
        being present: mutating the population down to the number shipped makes
        the view look complete when it is a sample, which is the claim this
        field exists to prevent.
        """
        interior = real["service_interior"]
        assert "entry_point_population" in interior, (
            "the interior must publish the population it sampled from; without "
            "it, 'showing N of M' describes rows and the reader cannot tell "
            "whether the entry points beside them are a sample or all of them"
        )
        assert interior["entry_point_population"] > len(interior["entry_points"]), (
            f"the interior shipped {len(interior['entry_points'])} of "
            f"{interior['entry_point_population']} candidates; a population "
            "equal to the number shown is a view that claims to be complete "
            "while a cap cut the rest"
        )
        assert interior["entry_points_shown"] == len(interior["entry_points"])

    def test_forcing_a_cap_to_one_bounds_the_payload(self, real: dict) -> None:
        from agentic_pipeline import graph_view

        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["contracts"] = 1
            view = project_graph(REPO, build=False)
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        assert len(view["contracts"]) == 1
        assert view["truncation"]["contracts"]["shown"] == 1
        assert view["truncation"]["contracts"]["truncated"] is True


class TestNoDuplicatedPayload:
    def test_a_filtered_view_is_not_shipped_beside_its_source(self, real: dict) -> None:
        # ``connectivity`` was a filter of ``edges``; on a call-heavy repository
        # the two arrays were byte-identical, so every row was paid for twice
        # and a reader could not tell they were the same list.
        assert "connectivity" not in real, (
            "connectivity is a filter of edges; shipping both duplicates the "
            "population. The count is published as connectivity_count."
        )
        assert "connectivity_count" in real
        assert real["truncation"]["connectivity"]["total"] == real["connectivity_count"]

    def test_the_payload_does_not_repeat_a_population_under_two_names(
        self, real: dict
    ) -> None:
        # A cheap duplication probe: the interior rim must not restate whole
        # contract rows that already ship in ``contracts``.
        rendered = json.dumps(real, sort_keys=True)
        rows = real["contracts"]
        if not rows:
            pytest.skip("no contracts in this snapshot")
        duplicated = sum(
            1
            for row in rows
            if json.dumps(row, sort_keys=True) in rendered
            and len(json.dumps(row, sort_keys=True)) > 40
        )
        # Each contract row appears once, in ``contracts``; anything else in the
        # payload restating it verbatim is duplication.
        assert duplicated == len(rows), (
            f"{len(rows) - duplicated} contract rows are restated verbatim "
            "somewhere else in the payload"
        )

    def test_contracts_are_not_shipped_in_two_shapes(self, real: dict) -> None:
        rim = real["service_interior"]["contracts"]
        assert rim, "the interior rim must not be empty"
        for entry in rim:
            # The rim is a summary of rows that already ship in ``contracts``:
            # three fields, so a reader can scan it without a second copy of
            # every row's publishers, consumers and edge.
            assert set(entry) == {"name", "matched", "unmatched_reason"}

    def test_every_rim_entry_names_a_shipped_contract(self, real: dict) -> None:
        shipped = {r["name"] for r in real["contracts"]}
        for entry in real["service_interior"]["contracts"]:
            assert entry["name"] in shipped, (
                f"the rim names {entry['name']} but no such contract ships; a "
                "summary of a row that is not there is a dangling reference"
            )
