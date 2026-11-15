"""The payload must not claim more than it ships.

Every defect here is the same class: a number, a marker, or an instruction in
the projection that the payload cannot honour. A reader - human or agent - that
trusts one of these is misled about the repository, and a misleading graph is
worse than no graph.

They run against this repository rather than a fixture, because every one of
these defects needs a population larger than its cap to appear, and a small
fixture never has one.
"""

from __future__ import annotations

import json
from pathlib import Path
import subprocess

import pytest

from hermes_pipeline.graph_view import CONNECTIVITY_EDGES, project_graph

REPO = Path(__file__).resolve().parents[1]

#: A symbol whose depth-1 neighbourhood is genuinely larger than the seed, so
#: "depth 0 is not depth 1" is a statement about the traversal and not about
#: this repository happening to have an isolated seed.
SEED_SYMBOL = "_budget"

#: A name no extractor turns into a node, so a lookup for it is the "no
#: recorded match" case. It is a constant rather than a literal at each call
#: site because the entropy rule flags the hyphenated string, and a pragma on
#: one of two call sites is a pragma that gets forgotten when a third arrives.
MISSING_SYMBOL = "no_such_symbol_anywhere"  # g0:allow:secrets t_7a617981 - a test fixture name


@pytest.fixture(scope="module")
def real() -> dict:
    return project_graph(REPO, build=True)


def _commit(repo: Path) -> Path:
    """A graph is built from a git checkout, so a fixture needs a commit."""
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True)
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=Graph Test",
            "-c",
            "user.email=graph@example.invalid",
            "commit",
            "-q",
            "-m",
            "seed",
        ],
        cwd=repo,
        check=True,
    )
    return repo


def _tree_rows(rows) -> list[dict]:
    out = []
    for row in rows:
        out.append(row)
        out.extend(_tree_rows(row.get("children", [])))
    return out


class TestTheEdgeCapKeepsEveryEdgeType:
    def test_no_edge_type_is_deleted_by_the_cap(self, real: dict) -> None:
        # A prefix of a type-sorted list is all CALLS, so DEPENDS_ON - the only
        # edge kind that says "this module imports that module" - was absent
        # from every payload, while the prose told the reader to go and filter
        # for it.
        shipped = {edge["type"] for edge in real["edges"]}
        assert shipped, "the payload ships edges"

        by_type = real["truncation"]["edges"]["by_type"]
        for edge_type, count in by_type.items():
            assert edge_type in shipped or count == 0, (
                f"the graph holds {count} {edge_type} edges and the payload "
                "ships none of them; a cap that removes a whole edge type "
                "makes the type invisible rather than bounded"
            )

    def test_both_connectivity_edge_types_survive_a_tiny_cap(self) -> None:
        from hermes_pipeline import graph_view

        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["edges"] = 2
            view = project_graph(REPO, build=False)
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        shipped = {edge["type"] for edge in view["edges"]}
        assert len(view["edges"]) <= 2
        assert shipped == CONNECTIVITY_EDGES, (
            f"with a cap of 2 the payload ships {shipped}; a reader filtering "
            f"for {sorted(CONNECTIVITY_EDGES)} finds one of the two types "
            "missing with nothing in the payload saying so"
        )

    def test_per_type_counts_are_published_for_the_whole_population(
        self, real: dict
    ) -> None:
        by_type = real["truncation"]["edges"]["by_type"]
        assert by_type, "a cap on edges must publish what it cut"
        assert sum(by_type.values()) == real["truncation"]["edges"]["total"], (
            "the per-type counts must add up to the population the cap cut from"
        )

    def test_a_capped_edge_type_says_what_it_had_and_shipped_some(self, real: dict) -> None:
        by_type = real["truncation"]["edges"]["by_type"]
        shipped: dict[str, int] = {}
        for edge in real["edges"]:
            shipped[edge["type"]] = shipped.get(edge["type"], 0) + 1
        for edge_type, population in by_type.items():
            # The cap is shared across types, so no type ships up to the whole
            # cap on its own. What must hold is that it ships no more than it
            # has, and that a type present in the graph is not entirely gone.
            assert shipped.get(edge_type, 0) <= population, (
                f"{edge_type} ships {shipped.get(edge_type)} of a population of "
                f"{population}"
            )
            if population and edge_type in CONNECTIVITY_EDGES:
                assert shipped.get(edge_type, 0) > 0, (
                    f"{edge_type} has {population} edges in the graph and the "
                    "payload ships none of them"
                )


class TestInteriorCallsResolveAgainstTheGraph:
    def test_a_call_to_a_known_symbol_reports_the_symbol_it_resolved_to(
        self, real: dict
    ) -> None:
        rows = [
            call
            for entry in real["service_interior"]["entry_points"]
            for call in entry["calls"]
        ]
        assert rows, "this repository's entry points make calls"

        by_name: dict[str, list[str]] = {}
        for node in real["nodes"]:
            by_name.setdefault(node["name"], []).append(node["id"])
        ids = {node["id"] for node in real["nodes"]}

        resolvable = [
            call for call in rows if len(by_name.get(call["dst"], [])) == 1
        ]
        assert resolvable, (
            "at least one interior call names a symbol this repository "
            "defines; without one the resolution path is untested"
        )
        for call in resolvable:
            assert call["in_graph"] is True, (
                f"{call['dst']} is defined in this payload as "
                f"{by_name[call['dst']]} but the interior reports "
                "in_graph=false; that is the same graph answered twice with two "
                "different answers"
            )
            assert call["resolved_to"] in ids

    def test_an_unresolvable_call_still_says_it_is_unresolved(self, real: dict) -> None:
        rows = [
            call
            for entry in real["service_interior"]["entry_points"]
            for call in entry["calls"]
        ]
        names = {node["name"] for node in real["nodes"]}
        missing = [c for c in rows if c["dst"] not in names]
        for call in missing:
            assert call["in_graph"] is False
            assert call["resolved_to"] is None

    def test_an_ambiguous_name_is_not_resolved_to_one_arbitrary_symbol(
        self,
    ) -> None:
        from hermes_pipeline import graph_view

        nodes = [
            {"id": "python:a#dup", "name": "dup", "type": "function", "kind": "symbol"},
            {"id": "python:b#dup", "name": "dup", "type": "function", "kind": "symbol"},
        ]
        edge = {
            "src": "file:a",
            "dst": "dup",
            "type": "CALLS",
            "resolved": "syntactic",
            "confidence": 0.6,
            "verified": False,
        }
        by_name: dict[str, list[str]] = {}
        for node in nodes:
            by_name.setdefault(node["name"], []).append(node["id"])
        row = graph_view._call_row(edge, {}, by_name)

        assert row["in_graph"] is False, (
            "two definitions share the name; picking one would be a claim the "
            "graph cannot make"
        )
        assert row["candidates"] == ["python:a#dup", "python:b#dup"], (
            "the reader must be able to see which symbols the name could mean"
        )

    def test_the_contracts_view_and_the_interior_agree_on_one_name(
        self, real: dict
    ) -> None:
        rows = {row["name"]: row for row in real["contracts"]}
        calls = [
            call
            for entry in real["service_interior"]["entry_points"]
            for call in entry["calls"]
        ]
        for call in calls:
            contract = rows.get(call["dst"])
            if contract is None or not contract.get("in_graph"):
                continue
            if len(call["candidates"]) > 1:
                # A name shared by several definitions is ambiguous by design
                # in the interior; the by-name contract row is one of them.
                continue
            assert call["in_graph"] is True, (
                f"{call['dst']} is in_graph in the contract view and in_graph="
                f"{call['in_graph']} in the interior; one graph cannot be both"
            )

    def test_both_views_answer_the_same_call_the_same_way(
        self, tmp_path: Path
    ) -> None:
        # The real repository does not happen to have a call whose callee is
        # also a contract row, so the loop above can be empty and prove
        # nothing. This fixture is built so it cannot: ``app.main`` calls
        # ``helper``, ``helper`` is defined in the graph, so the interior and
        # the contract view are both answering one fact about one symbol.
        repo = tmp_path / "agree-repo"
        (repo / "src").mkdir(parents=True)
        (repo / "src" / "lib.py").write_text("def helper(n):\n    return n + 1\n")
        (repo / "src" / "app.py").write_text(
            "from .lib import helper\n\ndef main():\n    return helper(1)\n"
        )
        (repo / "src" / "README.md").write_text("# s\n")
        _commit(repo)

        view = project_graph(repo, build=True)
        calls = [
            call
            for entry in view["service_interior"]["entry_points"]
            for call in entry["calls"]
            if call["dst"] == "helper"
        ]
        assert calls, (
            "the fixture exists to produce an interior call row naming a symbol "
            "the graph defines; without one this test checks nothing"
        )
        contract = next(r for r in view["contracts"] if r["name"] == "helper")

        assert contract["in_graph"] is True
        for call in calls:
            assert call["in_graph"] is True
            assert call["resolved_to"] == contract["id"]
            assert call["resolved_to"] in {n["id"] for n in view["nodes"]}
        assert contract["matched"] is True


class TestTheShippedNodeArrayResolvesEveryCitation:
    def test_no_view_cites_a_node_the_payload_does_not_ship(self, real: dict) -> None:
        ids = {node["id"] for node in real["nodes"]}
        for row in _tree_rows(real["system_tree"].get("children", [])):
            if row["kind"] in {"file", "symbol"}:
                assert row["id"] in ids, (
                    f"the system tree names {row['id']}, which the capped node "
                    "array does not contain; the reader is pointed at the "
                    "network for a row that is not in the artifact"
                )

    def test_the_payload_reports_zero_unresolved_citations_of_its_own(
        self, real: dict
    ) -> None:
        # The declared caps are chosen so this is 0 on this repository. If a
        # change pushes the citation count past the node cap, this is the test
        # that says so, and the fix is the cap or the citation set - not a
        # looser assertion.
        info = real["truncation"]["nodes"]
        unresolved = info["cap_cut_citations"] + info["cited_outside_scope"]
        assert unresolved == 0, (
            f"{unresolved} of the "
            "payload's own citations do not resolve against the node array it "
            "ships"
        )

    def test_the_contract_and_interior_citations_also_resolve(self, real: dict) -> None:
        ids = {node["id"] for node in real["nodes"]}
        for entry in real["service_interior"]["entry_points"]:
            assert entry["id"] in ids
            for call in entry["called_by"]:
                assert call["src"] in ids
            for call in entry["calls"]:
                for candidate in call["candidates"]:
                    assert candidate in ids, (
                        "a call row names a candidate the node array omits, so "
                        "following the candidate is another dead end"
                    )

    def test_the_node_array_still_honours_its_cap(self, real: dict) -> None:
        assert len(real["nodes"]) <= real["caps"]["nodes"]

    def test_a_cap_too_small_for_every_citation_reports_the_dangling_count(
        self,
    ) -> None:
        from hermes_pipeline import graph_view

        original = dict(graph_view.NODE_CAPS)
        try:
            graph_view.NODE_CAPS["nodes"] = 3
            view = project_graph(REPO, build=False)
        finally:
            graph_view.NODE_CAPS.clear()
            graph_view.NODE_CAPS.update(original)

        info = view["truncation"]["nodes"]
        # The two counts the split publishes; their sum is what the single
        # ``dangling_citations`` key used to carry. This payload is unscoped,
        # so the loss belongs to the cap and nothing crosses a scope.
        unresolved = info["cap_cut_citations"] + info["cited_outside_scope"]
        assert unresolved > 0, (
            "a node cap smaller than the views' citations cannot resolve them, "
            "and the payload must say so rather than leave a reader guessing"
        )
        ids = {node["id"] for node in view["nodes"]}
        cited: set[str] = set()
        cited.update(
            r["id"]
            for r in _tree_rows(view["system_tree"].get("children", []))
            if r["kind"] in {"file", "symbol"}
        )
        for entry in view["service_interior"]["entry_points"]:
            cited.add(entry["id"])
            cited.update(c["src"] for c in entry["called_by"])
            for call in entry["calls"]:
                cited.update(call["candidates"])
        for row in view["contracts"]:
            cited.update(row["publishers"])
            cited.update(row["consumers"])
        # The edge array's node endpoints are citations too. They were missing
        # from this mirror and from the product at the same time, which is how
        # 66 dangling CONTAINS edges shipped beside a reported count of 0:
        # two copies of the same list agreed with each other and both were
        # wrong. A flag on the edge row is what distinguishes them.
        for edge in view["edges"]:
            for side in ("src", "dst"):
                if edge.get(f"{side}_is_node"):
                    cited.add(edge[side])
        assert unresolved == len(cited - ids), (
            "the reported count must be every citation the payload cannot "
            "resolve, across all views, not a subset"
        )


class TestDepthZeroIsZero:
    def test_depth_zero_returns_fewer_nodes_than_depth_one(self) -> None:
        # A ``--file`` seed matches every node in that file at once, so depth
        # 0 and depth 1 differ only when a neighbour lies outside the file.
        # A ``--symbol`` seed is the case where "0 hops" is a real question.
        zero = project_graph(REPO, build=False, symbol=SEED_SYMBOL, depth=0)
        one = project_graph(REPO, build=False, symbol=SEED_SYMBOL, depth=1)

        assert len(zero["nodes"]) < len(one["nodes"]), (
            f"depth 0 returned {len(zero['nodes'])} nodes and depth 1 returned "
            f"{len(one['nodes'])}; depth 0 must return the seed alone"
        )

    def test_depth_zero_returns_the_seed_and_nothing_reachable(self) -> None:
        view = project_graph(REPO, build=False, symbol=SEED_SYMBOL, depth=0)

        assert [n["name"] for n in view["nodes"]] == [SEED_SYMBOL]
        assert view["scope"]["depth"] == 0
        assert view["scope"]["effective_depth"] == 0

    def test_depth_zero_still_returns_the_seed_it_was_asked_about(self) -> None:
        view = project_graph(
            REPO, build=False, file="src/hermes_pipeline/g0.py", depth=0
        )

        assert [n["file"] for n in view["nodes"]]
        assert all(
            n["file"] == "src/hermes_pipeline/g0.py" for n in view["nodes"]
        ), "depth 0 must not reach past the seed"

    def test_the_default_depth_is_still_reported_when_none_was_asked(self) -> None:
        view = project_graph(REPO, build=False)

        assert view["scope"]["depth"] is None
        assert view["scope"]["effective_depth"] == 1


class TestNoRecordedMatchIsReachable:
    def test_a_scope_miss_says_no_recorded_match_not_absent_from_source(
        self,
    ) -> None:
        from hermes_pipeline.graph_view import GraphViewError

        with pytest.raises(GraphViewError) as excinfo:
            project_graph(REPO, build=False, symbol=MISSING_SYMBOL)

        message = str(excinfo.value)
        assert "no recorded match" in message, (
            "the distinction between 'the graph has no row' and 'the symbol "
            "does not exist' is the card's own rule and it must reach the "
            "agent through the command that asked"
        )
        assert "absent from source" in message
        assert "hpipe graph build" in message

    def test_the_lookup_that_builds_that_message_is_the_one_shipped(
        self,
    ) -> None:
        # The message is composed, not restated, so the shipped command and the
        # payload vocabulary cannot drift apart.
        from hermes_pipeline.graph_view import lookup_result, read_snapshot

        raw = read_snapshot(REPO, build=False)
        result = lookup_result(raw, "definition", MISSING_SYMBOL)

        assert result["match"] == "no-recorded-match"
        assert "absent from source" in result["reading"]

    def test_a_recorded_hit_does_not_claim_no_recorded_match(self) -> None:
        from hermes_pipeline.graph_view import lookup_result, read_snapshot

        raw = read_snapshot(REPO, build=False)
        result = lookup_result(raw, "definition", "project_graph")

        assert result["match"] == "recorded"
        assert "no recorded match" not in result["reading"]


class TestProseMatchesThePayload:
    def test_the_payload_does_not_instruct_a_filter_it_cannot_satisfy(
        self, real: dict
    ) -> None:
        # The projection used to say "an agent filters edges by type in
        # (CALLS, DEPENDS_ON); the count is published in
        # truncation.connectivity" while shipping only CALLS.
        rendered = json.dumps(real, sort_keys=True)
        shipped = {edge["type"] for edge in real["edges"]}
        for edge_type in CONNECTIVITY_EDGES:
            if f"({edge_type}" in rendered or edge_type in rendered:
                if edge_type not in shipped:
                    pytest.fail(
                        f"the payload names {edge_type} for the reader to find "
                        "and ships none of them"
                    )
