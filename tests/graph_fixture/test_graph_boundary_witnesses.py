"""Boundary claims retain a resolvable cross-file witness under node caps."""
import pytest

from agentic_pipeline import graph_view


def test_boundary_witness_is_reserved_and_cited_rows_are_kept(monkeypatch):
    nodes = [
        {"id": "a-symbol", "file": "a.py"},
        {"id": "z-caller", "file": "z.py"},
        {"id": "b-other", "file": "b.py"},
    ]
    tree = {"tree": {"kind": "service", "children": [
        {"kind": "symbol", "id": "a-symbol", "boundary": True, "children": []},
    ]}}
    contracts = [{"id": "a-symbol", "consumers": ["z-caller"]}]
    tree_ids = {"a-symbol"}
    witnesses = graph_view._boundary_witnesses(tree, nodes, contracts, tree_ids)
    assert witnesses == {"z-caller"}
    monkeypatch.setitem(graph_view.NODE_CAPS, "nodes", 2)
    rows, cut = graph_view._nodes_for_citations(
        nodes, {"a-symbol", "b-other"}, preferred=tree_ids | witnesses,
    )
    # #259: cited rows are never dropped by the cap, so b-other stays and no
    # citation is lost; the boundary witness is still reserved.
    assert {row["id"] for row in rows} == {"a-symbol", "z-caller", "b-other"}
    assert cut == 0


def test_boundary_witness_reuses_a_consumer_already_in_tree():
    nodes = [{"id": "a", "file": "a.py"}, {"id": "b", "file": "b.py"},
             {"id": "c", "file": "c.py"}]
    tree = {"tree": {"kind": "symbol", "id": "a", "boundary": True}}
    rows = [{"id": "a", "consumers": ["b", "c"]}]
    assert graph_view._boundary_witnesses(tree, nodes, rows, {"a", "c"}) == {"c"}


def test_tree_shrinks_when_boundary_witnesses_cannot_fit(monkeypatch):
    nodes = [{"id": "file-a", "kind": "file", "type": "file", "file": "a.py",
              "lang": "python", "doc": "", "service": "repo"}]
    rows = []
    for index in range(8):
        symbol, caller = f"symbol-{index}", f"caller-{index}"
        nodes.append({"id": symbol, "kind": "symbol", "type": "function", "name": symbol,
                      "file": "a.py", "span": {}, "service": "repo"})
        nodes.append({"id": caller, "kind": "symbol", "type": "function", "name": caller,
                      "file": f"other-{index}.py", "span": {}, "service": "repo"})
        rows.append({"id": symbol, "consumers": [caller]})
    monkeypatch.setitem(graph_view.NODE_CAPS, "nodes", 10)
    monkeypatch.setitem(graph_view.NODE_CAPS, "system_tree", 10)
    tree, tree_ids, witnesses = graph_view._witnessed_system_tree(nodes, rows)
    assert witnesses
    assert len(tree_ids | witnesses) <= 10
    assert tree["truncation"]["cap"] < 10
    assert "retain boundary evidence" in tree["truncation"]["reading"]
    kept, _ = graph_view._nodes_for_citations(nodes, tree_ids, preferred=tree_ids | witnesses)
    assert tree_ids | witnesses <= {node["id"] for node in kept}
    visible = graph_view._boundary_ids(kept, rows)
    def marked(node):
        return ({node["id"]} if node.get("kind") == "symbol" and node.get("boundary") else set()) | set().union(
            *(marked(child) for child in node.get("children", []))
        )
    assert marked(tree["tree"]) <= visible


@pytest.mark.parametrize("key", ["nodes", "system_tree"])
def test_zero_capacity_fails_instead_of_emitting_an_unresolvable_tree(monkeypatch, key):
    monkeypatch.setitem(graph_view.NODE_CAPS, key, 0)
    with pytest.raises(graph_view.GraphViewError, match="caps must be positive"):
        graph_view._witnessed_system_tree([], [])


@pytest.mark.parametrize("cap", [1, 2, 3])
def test_tiny_positive_caps_never_export_a_boundary_without_its_witness(monkeypatch, cap):
    nodes = [
        {"id": "file", "kind": "file", "type": "file", "file": "a.py",
         "lang": "python", "doc": "", "service": "repo"},
        {"id": "symbol", "kind": "symbol", "type": "function", "name": "f",
         "file": "a.py", "span": {}, "service": "repo"},
        {"id": "caller", "kind": "symbol", "type": "function", "name": "g",
         "file": "b.py", "span": {}, "service": "repo"},
    ]
    monkeypatch.setitem(graph_view.NODE_CAPS, "nodes", cap)
    monkeypatch.setitem(graph_view.NODE_CAPS, "system_tree", cap)
    tree, ids, witnesses = graph_view._witnessed_system_tree(nodes, [{"id": "symbol", "consumers": ["caller"]}])
    assert len(ids | witnesses) <= cap
    kept, _ = graph_view._nodes_for_citations(nodes, ids, preferred=ids | witnesses)
    assert ids | witnesses <= {node["id"] for node in kept}
    assert tree["truncation"]["shown"] <= cap
