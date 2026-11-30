"""The system tree's marker must count the rows the tree actually ships.

``_system_tree`` charged the file row and its symbols to the budget but not the
spine: not the root ``service`` row, and not the ``module`` row opened for each
directory. On this repository the tree shipped 524 rows while the marker said
``shown: 500`` against ``cap: 500`` - and a 400-module fixture shipped 751 rows
(1.9x) with ``limited_by_cap: true`` reading as a capped view.

The excess is the spine, and the spine multiplies with the number of modules, so
it is not a fixed cosmetic offset. Two readers are affected: one counting rows
finds the array past its published cap, and one trusting the marker believes
the tree shows the cap when it shows more.

The interior had this exact defect in two rounds (B5) and the edge array had the
mirror of it (B3); both are held by tests that read the shipped array. This is
the third array, and the sweep that found B5 did not walk the tree.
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


def _rows(node: dict) -> int:
    """Every row the tree ships, spine included.

    The marker counts what a reader counts: the service root, one row per
    module directory, one per file, one per symbol.
    """
    return 1 + sum(_rows(child) for child in node.get("children") or [])


def _spine_rows(tree: dict) -> int:
    """The rows the tree synthesises: the service root and the module rows.

    These carry ``synthetic: true`` and no resolvable node id, so they are
    invisible to a reader counting ``file`` and ``symbol`` rows - and were
    invisible to the budget for the same reason.
    """
    return 1 + len(tree.get("children") or [])


@pytest.fixture()
def many_modules(tmp_path: Path) -> Path:
    """One file per module: the shape that multiplies the spine."""
    for i in range(400):
        path = tmp_path / f"pkg_mod_{i:04d}" / "mod.py"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("def f():\n    return 1\n")
    return tmp_path


class TestTheTreeMarkerCountsTheRowsItShips:
    def test_the_tree_does_not_ship_more_rows_than_its_declared_cap(
        self, real: dict
    ) -> None:
        cap = real["caps"]["system_tree"]
        rows = _rows(real["system_tree"])
        assert rows <= cap, (
            f"the tree ships {rows} rows against a cap of {cap}; the marker "
            f"says 'showing {real['truncation']['system_tree']['shown']}' and a "
            "reader counting rows finds more than the cap allows"
        )

    def test_the_tree_marker_agrees_with_the_rows_it_ships(self, real: dict) -> None:
        info = real["truncation"]["system_tree"]
        rows = _rows(real["system_tree"])
        assert info["shown"] == rows, (
            f"the tree reports showing {info['shown']} but ships {rows} rows "
            f"({_spine_rows(real['system_tree'])} of them synthesised spine rows "
            "that no node array can resolve)"
        )
        assert info["shown"] <= info["cap"]
        assert info["truncated"] is (info["shown"] < info["total"])

    def test_a_capped_tree_does_not_blame_the_type_filter(self, real: dict) -> None:
        # The tree ships no edges, so the type filter explains nothing about a
        # gap in it. The round-4 clause was appended to every truncated entry
        # whose cap did not bite, which made a cap-bound view name a cause it
        # cannot have.
        info = real["truncation"]["system_tree"]
        assert info["limited_by_cap"] is True, (
            f"the tree ships {info['shown']} of {info['total']} against a cap of "
            f"{info['cap']}; if the cap does not bind, the fixture is stale and "
            "the assertion below tests nothing"
        )
        assert "type filter" not in info["reading"], (
            f"reading is {info['reading']!r}: the tree contains no edges, so the "
            "type filter cannot be the cause of any gap in it"
        )

    def test_the_spine_does_not_multiply_the_excess(self, many_modules: Path) -> None:
        # A 400-module fixture is the shape that made the excess 1.9x rather
        # than 24 rows. Before the fix this shipped 751 rows with the marker
        # reading "showing 500 of 400 (cap 400 reached)".
        view = project_graph(many_modules, build=True)
        info = view["truncation"]["system_tree"]
        rows = _rows(view["system_tree"])
        assert rows <= info["cap"], (
            f"a 400-module tree ships {rows} rows against a cap of "
            f"{info['cap']}: the spine multiplies with the module count, so the "
            "excess is not a fixed offset"
        )
        assert info["shown"] == rows

    def test_a_tree_stopped_short_of_its_cap_still_says_the_cap_cut_it(
        self, many_modules: Path
    ) -> None:
        """The case the arithmetic gets wrong, and the reason for ``cap_bound``.

        A 400-module tree stops at 499 rows with a cap of 500: the next file
        needs a module row the budget cannot afford, so it is skipped. Rows
        were cut, but the budget was not filled to the brim, so the arithmetic
        ``shown == cap`` said the cap never bit - and the report blamed the
        type filter, a cause a tree cannot have because it ships no edges.

        Mutation M5 (the tree answering by arithmetic) passed 98 tests with this
        present: on this repository the cap fills exactly, so the wrong answer
        and the right one are the same number.
        """
        view = project_graph(many_modules, build=True)
        info = view["truncation"]["system_tree"]
        rows = _rows(view["system_tree"])
        assert rows < info["cap"], (
            f"this fixture is meant to stop short of the cap; it shipped {rows} "
            f"of {info['cap']}, so the branch under test was not exercised"
        )
        assert info["truncated"] is True
        assert info["limited_by_cap"] is True, (
            f"{rows} of {info['total']} rows shipped: rows were cut, so the cap "
            "cut them even though the budget was not filled to the brim"
        )
        assert "type filter" not in info["reading"], (
            f"reading is {info['reading']!r}: the tree ships no edges, so the "
            "type filter cannot be the cause of a gap in it"
        )

    def test_an_uncapped_tree_reports_no_truncation(self, real: dict) -> None:
        """The other half of the rule, and the half that was missing.

        Mutation M4 put ``total`` back to ``len(nodes)`` - a different unit,
        counting node kinds the tree never renders - and 50 tests stayed green.
        Every one of them read a tree whose cap binds, where a wrong ``total``
        only changes a number. The lie appears when nothing was cut: a cap that
        ships the whole tree must report ``total == shown`` and
        ``truncated: false``, or the reader is told a complete view is a
        truncated one.

        Both caps are raised because the tree's cap is
        ``min(system_tree, nodes)`` - it may not name more rows than the node
        array ships - so raising one alone leaves the other binding.
        """
        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["system_tree"] = 100_000
            graph_view.NODE_CAPS["nodes"] = 100_000
            view = project_graph(REPO, build=False)
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        info = view["truncation"]["system_tree"]
        rows = _rows(view["system_tree"])
        assert rows <= info["cap"], "the cap must not bind on this repository"
        assert info["total"] == rows, (
            f"nothing was cut, so total must be the {rows} rows the tree ships; "
            f"it says {info['total']}, which is a population in some other unit "
            "(node kinds the tree never renders) and cannot be checked against "
            "the array"
        )
        assert info["shown"] == rows
        assert info["truncated"] is False, (
            "a tree that shipped every row is not truncated; reporting it as "
            "truncated tells the reader something is missing when it is not"
        )
        assert info["limited_by_cap"] is False


class TestTheSpineIsChargedToTheBudget:
    def test_every_spine_row_costs_budget(self, real: dict) -> None:
        """A module row is a row, and a row is what the cap counts.

        The file row and its symbols were charged; the module row opened for
        the file and the service root were not. That is the whole defect.
        """
        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["system_tree"] = 3
            view = project_graph(REPO, build=False)
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        rows = _rows(view["system_tree"])
        assert rows <= 3, (
            f"with a cap of 3 the tree ships {rows} rows: the spine is not "
            "charged to the budget, so the cap only bounds the file and symbol "
            "rows and the tree grows past it with the module count"
        )

    def test_the_tree_keeps_its_shape_when_the_budget_is_tiny(self, real: dict) -> None:
        """Cutting the budget must cut rows, not turn the tree into a stump.

        The fix skips a row that does not fit rather than half-shipping it, so a
        later, smaller file can still spend the budget. A tree of one file with
        no symbols still shows its module and its service.
        """
        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["system_tree"] = 2
            view = project_graph(REPO, build=False)
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        tree = view["system_tree"]
        rows = _rows(tree)
        assert rows <= 2
        assert tree["kind"] == "service"
        if rows > 1:
            # Whatever shipped has to be a complete module -> file -> symbol
            # chain, not a file row floating under the root.
            module = tree["children"][0]
            assert module["kind"] == "module"
            assert module["synthetic"] is True
            assert module["children"], "a module row with no file is a dead end"
