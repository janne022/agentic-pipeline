"""Scope narrows the graph, and says so.

A whole-repository projection is bigger than an agent should read to answer a
question about one symbol, but a cap alone cannot help: it cuts the edges first
and the neighbourhood the reader asked for may be among the rows removed. Scope
asks for a neighbourhood; the cap then bounds what comes back, and ``scope`` in
the payload records which of the two happened.

An unmatched seed raises. A scope that silently matches nothing is
indistinguishable from a service with no edges.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from hermes_pipeline.graph_view import GraphViewError, project_graph

REPO = Path(__file__).resolve().parents[1]
A_FILE = "src/hermes_pipeline/graph_view.py"


@pytest.fixture(scope="module")
def whole() -> dict:
    return project_graph(REPO, build=True)


class TestScopeNarrows:
    def test_a_whole_repository_projection_declares_itself_as_one(
        self, whole: dict
    ) -> None:
        assert whole["scope"] == {
            "service": None,
            "file": None,
            "symbol": None,
            "depth": None,
            # The depth that would be applied. ``depth`` alone is None for a
            # whole-repository projection, which says nothing about the reach.
            "effective_depth": 1,
            "whole_repository": True,
        }

    def test_scoping_to_a_file_returns_fewer_nodes(self, whole: dict) -> None:
        scoped = project_graph(REPO, build=False, file=A_FILE)
        assert len(scoped["nodes"]) < len(whole["nodes"])
        assert scoped["scope"]["whole_repository"] is False
        assert scoped["scope"]["file"] == A_FILE

    def test_scoping_to_a_symbol_returns_a_small_neighbourhood(
        self, whole: dict
    ) -> None:
        scoped = project_graph(REPO, build=False, symbol="project_graph")
        assert 0 < len(scoped["nodes"]) <= 10
        assert len(json.dumps(scoped)) < len(json.dumps(whole)) / 10

    def test_depth_reaches_further_than_the_default(self, whole: dict) -> None:
        near = project_graph(REPO, build=False, file=A_FILE)
        far = project_graph(REPO, build=False, file=A_FILE, depth=2)
        assert len(far["nodes"]) > len(near["nodes"])

    def test_every_scoped_node_and_edge_survives_the_filter(self) -> None:
        scoped = project_graph(REPO, build=False, file=A_FILE)
        ids = {node["id"] for node in scoped["nodes"]}
        for edge in scoped["edges"]:
            assert edge["src"] in ids
            assert edge["dst"] in ids, (
                "an edge in a scoped payload points at a node the payload "
                "does not contain"
            )

    def test_a_scoped_payload_holds_no_dangling_contract_reference(
        self,
    ) -> None:
        scoped = project_graph(REPO, build=False, file=A_FILE)
        shipped = {row["name"] for row in scoped["contracts"]}
        for entry in scoped["service_interior"]["contracts"]:
            assert entry["name"] in shipped


class TestUnmatchedScopeIsAnError:
    @pytest.mark.parametrize(
        "kwargs",
        [
            {"service": "no-such-service"},
            {"file": "no/such/file.py"},
            {"symbol": "no_such_symbol"},
        ],
    )
    def test_a_seed_that_matches_nothing_raises(self, kwargs: dict) -> None:
        with pytest.raises(GraphViewError, match="no recorded match"):
            project_graph(REPO, build=False, **kwargs)

    def test_the_error_names_the_flag_and_the_value(self) -> None:
        with pytest.raises(GraphViewError) as excinfo:
            project_graph(REPO, build=False, symbol="no_such_symbol")
        message = str(excinfo.value)
        assert "--symbol" in message
        assert "no_such_symbol" in message

    def test_the_error_distinguishes_no_recorded_match_from_absent(self) -> None:
        # The raise is what an agent actually sees, so the card's distinction
        # has to survive into it. "matched no node" reads as "this does not
        # exist" and tells the reader to stop looking.
        with pytest.raises(GraphViewError) as excinfo:
            project_graph(REPO, build=False, symbol="no_such_symbol")
        message = str(excinfo.value)
        assert "no recorded match" in message
        assert "absent from source" in message

    def test_a_negative_depth_raises(self) -> None:
        with pytest.raises(GraphViewError, match="depth"):
            project_graph(REPO, build=False, file=A_FILE, depth=-1)

    def test_depth_zero_still_returns_the_seed(self) -> None:
        scoped = project_graph(REPO, build=False, file=A_FILE, depth=0)
        assert scoped["nodes"], "depth 0 must still return the seed itself"
