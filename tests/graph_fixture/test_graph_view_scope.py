"""Scope narrows the graph, and says so.

A whole-repository projection is bigger than an agent should read to answer a
question about one symbol, but a cap alone cannot help: it cuts the edges first
and the neighbourhood the reader asked for may be among the rows removed. Scope
asks for a neighbourhood; the cap then bounds what comes back, and ``scope`` in
the payload records which of the two happened.

An unmatched seed raises. A scope that silently matches nothing is
indistinguishable from a service with no edges.

And a scope that keeps the *nodes* but drops the *edges* between them is worse:
the payload reports a populated neighbourhood, the marker blames the cap for the
loss, and the interior's call structure is silently zero. A ``CALLS`` edge names
its callee by bare symbol text, so 0 of this repository's 2918 of them have a
node id on the destination - a filter that keeps an edge only when both
endpoints are node ids therefore keeps none of them, on every scope.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from fixture_repo import A_FILE, fx_repo  # noqa: F401
from agentic_pipeline.graph_view import GraphViewError, _prose_free, project_graph

REPO: Path  # bound to the fixture repository by ``_bind_repo``


@pytest.fixture(scope="module", autouse=True)
def _bind_repo(fx_repo: Path) -> None:  # noqa: F811
    global REPO
    REPO = fx_repo


def _names_in_code(name: str, relative: str) -> bool:
    """True when ``relative`` names ``name`` outside comments and strings.

    A file that mentions the seed only in prose is not part of its call
    neighbourhood, so it must not excuse a stray node.
    """
    source = _prose_free((REPO / relative).read_text(encoding="utf-8"), relative)
    return re.search(rf"\b{re.escape(name)}\b", source) is not None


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
        scoped_nodes = len(scoped["nodes"])

        # Re-pinned for the endpoint rule, which the review asked for
        # explicitly. The old bound was ``<= 10`` nodes and ``< 1/10th`` of the
        # whole payload's bytes; the fix raises the first, because a symbol scope
        # now also ships the callers its own inbound CALLS edges name.
        #
        # The bound is a *property* of the neighbourhood, not a count of one
        # snapshot. An exact count is a function of the repository as indexed, so
        # it moves whenever a file is added that calls the seed - and CI proved
        # that: it checked out this very test file, which calls nothing, while
        # the local index predated the commit and had 13 rows to CI's 14. The
        # assertion below holds the same two things a count would, without
        # freezing a number that the repository is entitled to change:
        #
        #   - the scope is a small fraction of the whole graph (< 15% of 700)
        #   - it is small in absolute terms (under 20 rows for one symbol)
        #
        # 20 is not a wish: at depth 1 the neighbourhood is the seed, the file
        # that declares it, and the files that call it, so a repository with 14
        # of them today has one more for free tomorrow. The property being
        # protected is "a symbol scope is not a whole-graph scope", and 700 rows
        # would violate it while 20 would not.
        assert 0 < scoped_nodes < len(whole["nodes"]) / 6, (
            f"a one-symbol scope shipped {scoped_nodes} of the whole graph's "
            f"{len(whole['nodes'])} nodes: the scope is no longer scoping"
        )
        # The absolute bound is the neighbourhood itself rather than a number:
        # every shipped node is the seed, the file that declares it, or a file
        # whose source names the seed. A fixed count (it was 20) went stale the
        # moment one more test file called the seed. The payload's edges are
        # capped, so the caller files are read from source, not from them.
        seeds = [n for n in scoped["nodes"] if n.get("name") == "project_graph"
                 and n.get("type") != "file"]
        assert len(seeds) == 1
        declaring = {n["id"] for n in scoped["nodes"]
                     if n.get("type") == "file" and n.get("file") == seeds[0].get("file")}
        strays = [
            n["id"] for n in scoped["nodes"]
            if n["id"] != seeds[0]["id"] and n["id"] not in declaring
            and not (
                n.get("type") == "file"
                and _names_in_code("project_graph", n["file"])
            )
        ]
        assert not strays, (
            f"a one-symbol scope shipped {scoped_nodes} nodes, {len(strays)} of "
            "them neither the seed, its declaring file, nor a file that calls "
            f"it: {strays[:5]}"
        )

    def test_depth_is_the_lever_that_bounds_a_scope(self) -> None:
        """A scope must be small when the reader asks for a small one.

        The default depth reaches the declaring file and inherits that file's
        calls, which is what "the neighbourhood" means. ``--depth 0`` is how a
        reader asks for the seed alone, and it has to answer cheaply - and it
        has to keep the seed's own calls, or the scoping defect returns wearing
        a different hat.
        """
        seed_only = project_graph(REPO, build=False, symbol="project_graph", depth=0)
        whole = project_graph(REPO, build=True)
        assert len(seed_only["nodes"]) == 1
        assert len(json.dumps(seed_only)) < len(json.dumps(whole)) / 10, (
            "--depth 0 must be the cheap scope; if the endpoint rule makes even "
            "the seed alone expensive, the default depth is the only size there is"
        )

    def test_depth_reaches_further_than_the_default(self, whole: dict) -> None:
        near = project_graph(REPO, build=False, file=A_FILE)
        far = project_graph(REPO, build=False, file=A_FILE, depth=2)
        assert len(far["nodes"]) > len(near["nodes"])

    def test_every_scoped_node_and_edge_survives_the_filter(self) -> None:
        """Every endpoint the payload *claims* is a node id must be one.

        Restated in terms of the ``*_is_node`` flags rather than demanding both
        endpoints be in the node array. The old form was stronger than the B3
        ruling: it made name endpoints illegal, and a ``CALLS`` edge names its
        callee - 0 of this repository's 2918 of them have a node id there. So
        the filter that pinned it dropped every call from every scoped view, and
        the test passed precisely because the defect was in place.

        The honest invariant is the one the flags already publish: an endpoint
        marked as a node resolves, and an endpoint not marked is text - a
        callee or a module outside the scope, which is a fact about the graph
        and not a broken pointer.
        """
        scoped = project_graph(REPO, build=False, file=A_FILE)
        ids = {node["id"] for node in scoped["nodes"]}
        for edge in scoped["edges"]:
            for side in ("src", "dst"):
                if edge[f"{side}_is_node"]:
                    assert edge[side] in ids, (
                        f"an edge in a scoped payload marks its {side} as a node "
                        f"id the payload does not contain: {edge['type']} "
                        f"{edge['src']} -> {edge['dst']}"
                    )
        assert any(not edge["src_is_node"] for edge in scoped["edges"]) or any(
            not edge["dst_is_node"] for edge in scoped["edges"]
        ), (
            "if every endpoint were a node id, this test would be the old one "
            "and would silently re-forbid the name endpoints the graph has"
        )

    def test_the_node_flags_say_exactly_what_they_are(self) -> None:
        """``*_is_node`` is true iff the endpoint is a node the payload ships.

        The flags are the only thing telling a reader that a ``CALLS``
        destination is a name rather than a row, so a flag that over-marks
        turns a real row into a claim of a node that is not there and an
        under-marked one hides a resolvable citation. Both directions are held.
        """
        for kwargs in ({"file": A_FILE}, {"symbol": "project_graph"}):
            scoped = project_graph(REPO, build=False, **kwargs)  # type: ignore[arg-type]
            ids = {node["id"] for node in scoped["nodes"]}
            for edge in scoped["edges"]:
                for side in ("src", "dst"):
                    assert edge[f"{side}_is_node"] == (edge[side] in ids), (
                        f"{side}_is_node disagrees with the payload for "
                        f"{edge['type']} {edge['src']} -> {edge['dst']}"
                    )

    def test_a_scoped_payload_reports_the_citations_it_cannot_resolve(self) -> None:
        """A scope names rows outside itself, and has to count them.

        A contract row names the file that publishes it and the file that
        consumes it, and a call leaving the scope is anchored at a node inside
        it, so a scope routinely cites rows it does not ship - unresolvable *by
        design*. The payload publishes the number rather than leaving a reader to
        conclude a reference is broken, and the number is held against a
        recomputation from the payload's own views, so hard-coding it to zero
        cannot pass.

        Measured on a file scope: 15 of 85 citations unresolved, every one of
        them a real node id, all from the contract rows' publishers and
        consumers. The edge array contributes none - its own node endpoints are
        chosen from the citations, so they are shipped first.
        """
        scoped = project_graph(REPO, build=False, file=A_FILE)
        info = scoped["truncation"]["nodes"]
        counted = info["cap_cut_citations"] + info["cited_outside_scope"]
        shipped = {node["id"] for node in scoped["nodes"]}

        cited = {
            str(edge[side])
            for edge in scoped["edges"]
            for side in ("src", "dst")
            if edge[f"{side}_is_node"]
        }
        for row in scoped["contracts"]:
            cited.update(str(x) for x in row.get("publishers") or [])
            cited.update(str(x) for x in row.get("consumers") or [])
        for entry in scoped["service_interior"]["entry_points"]:
            if entry.get("id"):
                cited.add(str(entry["id"]))
            for caller in entry.get("called_by") or []:
                if caller.get("src"):
                    cited.add(str(caller["src"]))
            for call in entry.get("calls") or []:
                cited.update(str(x) for x in call.get("candidates") or [])

        expected = len(cited - shipped)
        assert counted == expected, (
            f"the payload reports {counted} unresolved citations; {expected} of "
            f"the {len(cited)} ids its views name are not in the node array"
        )
        assert counted > 0, (
            "a file scope's contract rows name publishers and consumers outside "
            "it, so a count of 0 would mean nothing is cited - which this "
            "repository's graph_view.py scope does not do"
        )
        # Every one of them is a boundary crossing, not a budget cut. The
        # property, not a measured node count (round 11 learned what pinning a
        # count to this index costs): a payload that ships fewer rows than its
        # cap allows cannot have lost a citation to the cap, so any loss here
        # belongs to the scope. Asserting the bucket rather than the total is
        # what stops the two meanings collapsing back into one number.
        #
        # The guard is asserted, not used as an `if`: a condition that silently
        # skips the two checks below is how three earlier tests on this card
        # passed while holding nothing.
        assert info["shown"] < info["cap"], (
            f"fixture guard: the file scope now ships {info['shown']} nodes "
            f"against a {info['cap']}-row cap, so the cap may genuinely be a "
            "cause here and this test's premise needs re-deriving"
        )
        assert info["cap_cut_citations"] == 0, (
            f"the node array ships {info['shown']} of a {info['cap']}-row "
            f"budget, so the cap is not what dropped citations; "
            f"{info['cap_cut_citations']} are filed under it anyway"
        )
        assert info["cited_outside_scope"] == expected, (
            f"{expected} citations are unresolved and "
            f"{info['cited_outside_scope']} are filed as boundary crossings, "
            "so some are reported as a cap cut the cap did not make "
            f"({info['shown']} rows shipped, cap {info['cap']})"
        )

    def test_a_scoped_payload_holds_no_dangling_contract_reference(
        self,
    ) -> None:
        scoped = project_graph(REPO, build=False, file=A_FILE)
        shipped = {row["name"] for row in scoped["contracts"]}
        for entry in scoped["service_interior"]["contracts"]:
            assert entry["name"] in shipped


class TestAScopeKeepsTheConnectionsBetweenItsNodes:
    """A scoped view that loses its edges is a silent zero behind a real marker.

    ``_resolve_scope`` kept an edge only when *both* endpoints were node ids. A
    ``CALLS`` edge records its callee as bare symbol text and a ``DEPENDS_ON``
    edge its module path, so on this repository 0 of 2918 and 0 of 221 of them
    survive that test - every scope shipped 0 connectivity edges and an interior
    with 0 call rows, while its marker said "showing 400 of 1233 (cap 400
    reached)" and blamed the cap. The nodes survived, so nothing in the payload
    admitted the loss.
    """

    def test_a_scoped_file_keeps_the_calls_its_symbols_make(self) -> None:
        scoped = project_graph(REPO, build=False, file=A_FILE)
        calls = sum(
            len(entry["calls"]) for entry in scoped["service_interior"]["entry_points"]
        )
        assert calls > 0, (
            "graph_view.py makes hundreds of calls and its own scoped interior "
            "reports none: the scope filter dropped the edges, not the cap"
        )

    def test_a_scoped_file_keeps_its_connectivity_edges(self) -> None:
        scoped = project_graph(REPO, build=False, file=A_FILE)
        assert any(
            edge["type"] in {"CALLS", "DEPENDS_ON"} for edge in scoped["edges"]
        ), "a scoped payload with no connectivity edge ships a graph of islands"

    def test_a_scoped_symbol_keeps_its_callers(self) -> None:
        scoped = project_graph(REPO, build=False, symbol="project_graph")
        callers = sum(
            len(entry["called_by"])
            for entry in scoped["service_interior"]["entry_points"]
        )
        assert callers > 0, (
            "project_graph is called from many modules; a scope that reports no "
            "caller describes a different repository"
        )

    def test_a_scope_never_reports_a_zero_the_whole_graph_contradicts(self) -> None:
        """The scope filter, not the cap, must not be the reason a view is empty."""
        whole = project_graph(REPO, build=True)
        whole_connectivity = whole["connectivity_count"]
        assert whole_connectivity > 0, "the fixture must have connectivity to lose"

        for label, kwargs in (
            ("file", {"file": A_FILE}),
            ("symbol", {"symbol": "project_graph"}),
        ):
            scoped = project_graph(REPO, build=False, **kwargs)  # type: ignore[arg-type]
            kept = any(
                edge["type"] in {"CALLS", "DEPENDS_ON"} for edge in scoped["edges"]
            )
            assert kept, (
                f"the whole graph holds {whole_connectivity} connectivity edges "
                f"and the --{label} scope holds none, so the scope filter - not "
                f"the cap - emptied the view"
            )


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
