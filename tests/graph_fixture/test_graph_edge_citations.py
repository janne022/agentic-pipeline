"""The edge array's node citations are citations, and the count must say so.

``_cited_node_ids`` walked the three views and never the edge array, so the
payload shipped ``"dangling_citations": 0`` beside 66 ``CONTAINS`` edges whose
``dst`` was a node id the node array did not contain. A reader following an edge
to a symbol got a dead end and the count said there were none.

The discriminator is *membership in the pre-cap node id set*, not id shape. A
reader cannot run that test against a shipped artifact - it has no store - so
the payload has to say which endpoints are node citations, and then honour
every one it names.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from fixture_repo import fx_repo, project_low  # noqa: F401
from agentic_pipeline.graph_view import project_graph

REPO: Path  # bound to the fixture repository by ``_bind_repo``


@pytest.fixture(scope="module", autouse=True)
def _bind_repo(fx_repo: Path) -> None:  # noqa: F811
    global REPO
    REPO = fx_repo

SIDES = ("src", "dst")


def _unresolved(info: dict) -> int:
    """Every citation the payload cannot resolve, across both reasons.

    The count was one key, ``dangling_citations``, which meant "the cap could
    not fit them" on a whole payload and "the views cite rows beyond the scope"
    on a scoped one. It is now two keys with one meaning each; these tests ask
    the question the single key used to answer, so they sum them.
    """
    return info["cap_cut_citations"] + info["cited_outside_scope"]


@pytest.fixture(scope="module")
def real() -> dict:
    # LOW_CAPS make the caps bind on the fixture as the shipped ones do on the
    # real repository.
    return project_low(REPO, build=True)


def _require_flags(view: dict) -> None:
    """Every citation test below is vacuous if no endpoint is marked.

    ``edge.get("src_is_node")`` is ``None`` on a payload that does not mark
    them, so "no marked endpoint is unresolved" passes on a payload that
    publishes no marker at all. These tests exist to stop exactly that, so
    they refuse to run on an unmarked payload.
    """
    assert "src_is_node" in json.dumps(view["edges"][0]) if view["edges"] else False, (
        "the edge array does not mark which endpoints are node citations, so a "
        "reader has only the string to go on and these checks would pass "
        "without testing anything"
    )


class TestTheEdgeArrayIsACitationSource:
    def test_the_edge_array_marks_which_endpoints_are_node_citations(
        self, real: dict
    ) -> None:
        marked = [
            (edge["type"], side)
            for edge in real["edges"]
            for side in SIDES
            if edge.get(f"{side}_is_node") is not None
        ]
        assert marked, (
            "no edge endpoint carries a src_is_node/dst_is_node flag; a reader "
            "cannot tell an id citation from an import name without one"
        )

    def test_every_flag_agrees_with_the_node_array(self, real: dict) -> None:
        _require_flags(real)
        ids = {node["id"] for node in real["nodes"]}
        wrong = [
            f"{edge['type']} {side}={edge[side]!r}"
            for edge in real["edges"]
            for side in SIDES
            if bool(edge.get(f"{side}_is_node")) != (edge[side] in ids)
        ]
        assert not wrong, (
            f"{len(wrong)} endpoints are flagged against the shipped node "
            f"array, e.g. {wrong[:3]}"
        )

    def test_every_edge_endpoint_marked_as_a_node_citation_resolves(
        self, real: dict
    ) -> None:
        _require_flags(real)
        ids = {node["id"] for node in real["nodes"]}
        unresolved = [
            f"{edge['type']} {side} {edge[side]}"
            for edge in real["edges"]
            for side in SIDES
            if edge.get(f"{side}_is_node") and edge[side] not in ids
        ]
        assert not unresolved, (
            f"{len(unresolved)} shipped edges name a node citation the node "
            f"array omits, e.g. {unresolved[:3]}; the reader follows the edge "
            "and finds nothing"
        )

    def test_the_flag_distinguishes_an_id_from_an_import_name(self, real: dict) -> None:
        # Without the flag the reader has only the string, and the string is
        # genuinely ambiguous: 'agentic_pipeline.g0' is an import name here and
        # 'python:wt/...#g0' is a node id. Both satisfy "contains a colon".
        _require_flags(real)
        ids = {node["id"] for node in real["nodes"]}
        import_names = {
            edge[side]
            for edge in real["edges"]
            for side in ("dst",)
            if edge.get(f"{side}_is_node") is False and ":" in edge[side]
        }
        assert import_names, (
            "this repository imports dotted module names, so the unmarked "
            "branch must be reachable or the test is not testing the flag"
        )
        for name in import_names:
            assert name not in ids, (
                f"{name!r} is flagged as an import name but is also a node id; "
                "the two facts are not exclusive and the flag is a lie"
            )


class TestDanglingCitationsCoversTheEdgeArray:
    def test_dangling_citations_counts_the_edge_array_too(self, real: dict) -> None:
        _require_flags(real)
        ids = {node["id"] for node in real["nodes"]}
        reported = _unresolved(real["truncation"]["nodes"])
        from_edges = sum(
            1
            for edge in real["edges"]
            for side in SIDES
            if edge.get(f"{side}_is_node") and edge[side] not in ids
        )
        assert reported == from_edges, (
            f"truncation.nodes.dangling_citations is {reported} but the edge "
            f"array alone leaves {from_edges} node citations unresolved; a "
            "count that ignores a citation source is a count the reader "
            "cannot rely on"
        )

    def test_the_shipped_cap_resolves_every_citation_the_payload_makes(
        self, real: dict
    ) -> None:
        assert _unresolved(real["truncation"]["nodes"]) == 0, (
            f"{_unresolved(real['truncation']['nodes'])} of the "
            "payload's own citations do not resolve against the node array it "
            "ships"
        )

    def test_a_cap_too_small_for_every_citation_counts_the_edges_too(self) -> None:
        from agentic_pipeline import graph_view

        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["nodes"] = 3
            view = project_graph(REPO, build=False)
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        # Cited rows are always kept (#259): a tiny cap bounds only uncited
        # filler, so the edge array's node endpoints still resolve.
        assert _unresolved(view["truncation"]["nodes"]) == 0
        assert len(view["nodes"]) > 3


class TestATruncatedMarkerExplainsItself:
    def test_a_gap_the_cap_did_not_cause_says_so(self, real: dict) -> None:
        # ``truncation.connectivity`` reported "showing 667 of 3034" with
        # ``limited_by_cap: false`` and no explanation, while the edge array
        # beside it said "showing 1000 of 4827 (cap 1000 reached)". Neither
        # number said the 667-vs-1000 gap was the type filter, so a reader
        # could not reconcile the two reports.
        info = real["truncation"]["connectivity"]
        assert info["truncated"] is True
        assert info["limited_by_cap"] is False, (
            "this repository's connectivity gap is the type filter; if the cap "
            "now bites, the fixture is stale and the assertion below is not "
            "testing what it claims"
        )
        assert "type filter" in info["reading"], (
            f"reading is {info['reading']!r}: truncated with the cap "
            "untroubled must name the other cause, or 'truncated' is a claim "
            "the reader cannot check"
        )

    def test_a_gap_the_cap_did_cause_says_that_instead(self, real: dict) -> None:
        info = real["truncation"]["edges"]
        assert info["limited_by_cap"] is True
        assert "cap" in info["reading"]
        assert "type filter" not in info["reading"], (
            "the edge array is capped, not type-filtered; naming the wrong "
            "cause is worse than naming none"
        )

    def test_a_capped_interior_does_not_blame_the_type_filter(self, real: dict) -> None:
        # The interior's rows are entry points and their call rows, so raising
        # only this cap moves the number: 100->15, 200->24, 400->57, 4000->929.
        # The cap IS the binding constraint, yet the round-4 type-filter clause
        # was appended to every truncated entry whose cap did not bite, and the
        # interior shipped 407 rows against a cap of 400. M2 - making the
        # reading name the cap when the cap binds - passed 106 tests with this
        # defect present, because the clause was pinned only for connectivity
        # and edges.
        info = real["truncation"]["service_interior"]
        assert info["limited_by_cap"] is True, (
            f"the interior ships {info['shown']} of {info['total']} rows "
            f"against a cap of {info['cap']}; if the cap does not bind, the "
            "fixture is stale and the assertion below tests nothing"
        )
        assert "type filter" not in info["reading"], (
            f"reading is {info['reading']!r}: the interior is bounded by its "
            "cap, so naming the type filter is naming the wrong cause"
        )


class TestTheSpineIsNotAClaimedNodeId:
    def test_a_module_row_says_it_is_a_spine_label(self, real: dict) -> None:
        # 23 module rows shipped ids like 'module:scripts' that exist in no
        # store row. A reader resolving one against ``nodes`` finds nothing
        # and concludes the module is not in the graph.
        ids = {node["id"] for node in real["nodes"]}
        spine: list[dict] = []

        def walk(rows: list[dict]) -> None:
            for row in rows:
                if row.get("id") and row.get("id") not in ids:
                    spine.append(row)
                walk(row.get("children") or [])

        walk(real["system_tree"].get("children", []))
        assert spine, (
            "this repository has modules, so a vacuously empty spine is not a "
            "pass and the flag below would prove nothing"
        )
        unmarked = [row["id"] for row in spine if not row.get("synthetic")]
        assert not unmarked, (
            f"{len(unmarked)} spine ids are not node ids and are not marked as "
            f"synthesised, e.g. {unmarked[:3]}"
        )
