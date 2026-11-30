"""The tree's ``boundary`` flag must distinguish something.

The card asks each tree node to say whether it is a contract boundary. The flag
was set to ``False`` on every node during enrichment and copied onto file and
symbol rows, so 476 of 476 rows carried it and every one said the same thing -
a constant presented as a property. D5.2 is explicit that a decoration shaped
like provenance is worse than no flag at all.

The flag is now derived from the contract view's own rows, so these tests check
it against those rows rather than against itself. Two things make that
comparison non-trivial and both are load-bearing here:

* a contract consumer is a node id, and a tree row's ``file`` is a relative
  path, so both sides are resolved through the node array before being
  compared. Comparing them directly finds every consumer "inside" the file
  and the whole class of tests below passes vacuously.
* the contract array is capped and the boundary set is not, so the
  corroboration runs against the **uncapped** population. Checking it against
  the shipped rows would only ever confirm the rows the tree already used.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fixture_repo import fx_repo, project_low  # noqa: F401
from agentic_pipeline import graph_view
from agentic_pipeline.graph_view import project_graph

REPO: Path  # bound to the fixture repository by ``_bind_repo``


@pytest.fixture(scope="module", autouse=True)
def _bind_repo(fx_repo: Path) -> None:  # noqa: F811
    global REPO
    REPO = fx_repo


@pytest.fixture(scope="module")
def real() -> dict:
    return project_low(REPO, build=True)


@pytest.fixture(scope="module")
def uncapped(real: dict) -> dict:
    """One projection with the contract and node caps lifted."""
    original = dict(graph_view.NODE_CAPS)
    try:
        graph_view.NODE_CAPS["contracts"] = 10_000_000
        graph_view.NODE_CAPS["nodes"] = 10_000_000
        return project_graph(REPO, build=False)
    finally:
        graph_view.NODE_CAPS.clear()
        graph_view.NODE_CAPS.update(original)


@pytest.fixture(scope="module")
def population(uncapped: dict) -> list[dict]:
    """The whole contract population, uncapped - what the flag is derived from."""
    return uncapped["contracts"]


@pytest.fixture(scope="module")
def file_of(uncapped: dict) -> dict[str, str | None]:
    """Node id -> file over every node.

    A consumer is resolved to its file through this map. Built from the capped
    node array, a consumer that fell past the node cap would resolve to None and
    a genuine cross-file call would look like none at all.
    """
    return {n["id"]: n.get("file") for n in uncapped["nodes"]}


def _tree_rows(node: dict) -> list[dict]:
    rows = [node]
    for child in node.get("children") or []:
        rows.extend(_tree_rows(child))
    return rows


def _expected_boundaries(file_of: dict[str, str | None], population: list[dict]) -> set[str]:
    """Symbol ids the contract population says are called from another file."""
    return {
        row["id"]
        for row in population
        if any(
            file_of.get(c) not in (None, file_of.get(row["id"]))
            for c in row["consumers"]
        )
    }


def _crosses_file(
    row: dict, contracts: dict[str, dict], file_of: dict[str, str | None]
) -> bool:
    contract = contracts.get(row["id"])
    if contract is None:
        return False
    own = file_of.get(row["id"])
    return any(file_of.get(c) not in (None, own) for c in contract["consumers"])


class TestTheBoundaryFlagIsNotDecoration:
    def test_the_flag_takes_both_values_across_the_tree(self, real: dict) -> None:
        rows = _tree_rows(real["system_tree"])
        flagged = [r for r in rows if "boundary" in r]
        assert flagged, "no tree row carries a boundary flag at all"
        values = {r["boundary"] for r in flagged}
        assert values == {True, False}, (
            f"the {len(flagged)} tree rows carrying a boundary flag take the "
            f"values {sorted(values, key=str)}; a flag that is constant across "
            "the whole tree distinguishes nothing while reading as a property "
            "of each node"
        )

    def test_every_flagged_row_is_corroborated_by_the_contract_population(
        self, real: dict, population: list[dict], file_of: dict[str, str | None]
    ) -> None:
        """The claim the flag makes, checked against the contract view.

        Asserted both ways, so a flag that marks nothing and a flag that marks
        everything both fail: every flagged symbol is one the population says
        is reached from another file, and every such symbol the tree ships is
        flagged.
        """
        contracts = {r["id"]: r for r in population}
        expected = _expected_boundaries(file_of, population)
        assert expected, "the repository holds no cross-file call at all"

        symbols = [r for r in _tree_rows(real["system_tree"]) if r["kind"] == "symbol"]
        flagged = {r["id"] for r in symbols if r.get("boundary")}
        assert flagged, "no symbol row is flagged as a boundary"
        assert flagged <= expected, (
            f"{len(flagged - expected)} symbol rows are flagged that the "
            f"contract population does not support, e.g. "
            f"{sorted(flagged - expected)[:3]}"
        )

        shipped_crossings = {r["id"] for r in symbols if _crosses_file(r, contracts, file_of)}
        missing = shipped_crossings - flagged
        assert not missing, (
            f"{len(missing)} symbols the population says are called from "
            f"another file are not flagged, e.g. {sorted(missing)[:3]}"
        )

    def test_a_flagged_file_holds_a_symbol_that_crosses(
        self, real: dict, population: list[dict], file_of: dict[str, str | None]
    ) -> None:
        """A file row's flag is about the symbols it holds, not its own id."""
        contracts = {r["id"]: r for r in population}
        expected = _expected_boundaries(file_of, population)

        files = [r for r in _tree_rows(real["system_tree"]) if r["kind"] == "file"]
        flagged = [f for f in files if f.get("boundary")]
        assert flagged, "no file row is flagged as a boundary"
        for row in flagged:
            children = [c for c in (row.get("children") or []) if c["kind"] == "symbol"]
            assert any(
                c["id"] in expected and _crosses_file(c, contracts, file_of)
                for c in children
            ), (
                f"the tree flags file {row['id']!r} but no symbol it holds is "
                "called from another file; the flag is a property of the row, "
                "not of the file"
            )

    def test_the_flag_survives_a_cap_that_hides_the_underlying_rows(
        self, real: dict
    ) -> None:
        """A cap that cut the crossing rows must not make files look closed.

        The tree's rows are capped; the boundary marks are not. Taken from the
        shipped contract rows instead of the population, a repository whose
        crossings all fell past the cap would render every file as internally
        self-contained - the same falsehood as a hidden finding, in the
        opposite direction.
        """
        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["contracts"] = 3
            tiny = project_graph(REPO, build=False)
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        assert len(tiny["contracts"]) == 3
        assert tiny["truncation"]["contracts"]["total"] > 3, (
            "the fixture must have more contracts than the cap, or the "
            "assertion below is vacuous"
        )
        flagged = [
            r for r in _tree_rows(tiny["system_tree"]) if r.get("boundary")
        ]
        assert flagged, (
            "with a contract cap of 3 the tree flags no boundary at all, so "
            "the marks are being taken from the capped slice rather than from "
            "the population"
        )
