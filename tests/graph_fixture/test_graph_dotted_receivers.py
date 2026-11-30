from agentic_pipeline.graph_view import _attribute_consumers


def test_local_name_shadows_only_the_leading_dotted_receiver():
    nodes = [
        {"id": "worker-definition", "kind": "symbol", "type": "function", "name": "worker"},
        {"id": "library-definition", "kind": "symbol", "type": "function", "name": "library"},
    ]
    edges = [
        {"type": "CALLS", "src": "consumer", "dst": "worker.split", "span": [1, 1]},
        {"type": "CALLS", "src": "consumer", "dst": "library.worker.split", "span": [2, 2]},
    ]
    consumers = {}
    _attribute_consumers(nodes, edges, {}, consumers, {
        ("consumer", 1): {"worker"},
        ("consumer", 2): {"worker"},
    }, {}, lambda target, edge: None)
    assert consumers["worker-definition"] == ["consumer"]
    assert consumers["library-definition"] == ["consumer"]
