"""Reference evidence should be indexed once per graph projection."""

from dataclasses import replace

from hermes_pipeline import graph_view


def test_reference_evidence_is_scanned_once_per_projection(tmp_path, monkeypatch):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "app.py").write_text(
        "def alpha():\n    return 1\n\ndef beta():\n    return alpha\n\ndef gamma():\n    return beta\n"
    )

    class CountedReferences(frozenset):
        scans = 0

        def __iter__(self):
            self.scans += 1
            return super().__iter__()

    original = graph_view._source_evidence
    references = []

    def measured(*args):
        evidence = original(*args)
        for path, file_evidence in evidence.items():
            tracked = CountedReferences(file_evidence.references)
            references.append(tracked)
            evidence[path] = replace(file_evidence, references=tracked)
        return evidence

    monkeypatch.setattr(graph_view, "_source_evidence", measured)
    graph_view.project_graph(root, build=True)
    assert references
    assert sum(item.scans for item in references) <= len(references)
