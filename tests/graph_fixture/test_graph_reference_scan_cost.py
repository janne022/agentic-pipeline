"""Reference evidence should be indexed once per graph projection."""

from dataclasses import replace

from agentic_pipeline import graph_view


def test_reference_evidence_is_scanned_once_per_path_not_once_per_row(
    tmp_path, monkeypatch
):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "app.py").write_text(
        "def alpha():\n    return 1\n\n"
        "def beta():\n    return alpha\n\n"
        "def gamma():\n    return beta\n\n"
        "def delta():\n    return 4\n"
    )
    # Mentions only a name no definition row carries: it must cost the index
    # scan and nothing more, however many rows are classified.
    (root / "other.py").write_text("def other():\n    return unrelated_name\n")

    class CountedReferences(frozenset):
        scans = 0

        def __iter__(self):
            self.scans += 1
            return super().__iter__()

    original = graph_view._source_evidence
    tracked_by_path = {}

    def measured(*args):
        evidence = original(*args)
        for path, file_evidence in evidence.items():
            tracked = CountedReferences(file_evidence.references)
            tracked_by_path[path] = tracked
            evidence[path] = replace(file_evidence, references=tracked)
        return evidence

    monkeypatch.setattr(graph_view, "_source_evidence", measured)
    graph_view.project_graph(root, build=True)

    assert {"app.py", "other.py"} <= set(tracked_by_path)
    # The file no row's name appears in is scanned exactly once (the index),
    # not once per row.
    assert tracked_by_path["other.py"].scans == 1
    # A file is scanned at most once for the index plus once per distinct name
    # it actually references, never once per row in the projection.
    app = tracked_by_path["app.py"]
    scans = app.scans
    referenced_names = {symbol for symbol, _ in frozenset(app)}
    assert scans <= 1 + len(referenced_names)
