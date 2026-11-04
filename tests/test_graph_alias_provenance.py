from pathlib import Path
import subprocess

import pytest

from hermes_pipeline.graph_view import _call_shadowed_names, _enrich_edges, actionable_unmatched_contracts, project_graph


@pytest.mark.parametrize("source", [
    "def f(original):\n    _, worker = (None, original)\n    worker()\n",
    "def f(worker):\n    worker()\n",
    "def f(worker):\n    worker()\n    worker = 1\n",
    "def f(original):\n    worker = 1\n    worker = original\n    worker()\n",
    "def f(original):\n    worker = 1\n    worker += original\n    worker()\n",
    "def f(original):\n    worker = 1\n    [worker := original for _ in range(1)]\n    worker()\n",
    "worker()\nworker = 1\n",
    "class Example:\n    worker()\n    worker = 1\n",
    "def outer(original):\n    worker = 1\n    def replace():\n        nonlocal worker\n        worker = original\n    replace()\n    worker()\n",
    "def outer(original):\n    worker = 1\n    def replace():\n        nonlocal worker\n        worker = original\n    def invoke():\n        worker()\n    replace()\n    invoke()\n",
])
def test_python_uncertain_bindings_remain_candidates(tmp_path, source):
    (tmp_path / "consumer.py").write_text(source, encoding="utf-8")
    line = next(i for i, text in enumerate(source.splitlines(), 1) if "worker()" in text)
    sites = _call_shadowed_names(tmp_path, [{"id": "consumer", "type": "file", "file": "consumer.py"}],
                                 [{"src": "consumer", "type": "CALLS", "span": [line, line]}])
    assert "worker" not in sites.get(("consumer", line), set())


@pytest.mark.parametrize("source", [
    "function f(original) {\n  const [worker] = [original];\n  worker();\n}\n",
    "function f(original) {\n  let [worker] = [1];\n  worker = original;\n  worker();\n}\n",
    "function f(original) {\n  const [worker = original] = [];\n  worker();\n}\n",
    "function f(original) {\n  const {worker} = {};\n  worker();\n}\n",
])
def test_typescript_uncertain_bindings_remain_candidates(tmp_path, source):
    (tmp_path / "consumer.ts").write_text(source, encoding="utf-8")
    line = next(i for i, text in enumerate(source.splitlines(), 1) if "worker();" in text)
    sites = _call_shadowed_names(tmp_path, [{"id": "consumer", "type": "file", "file": "consumer.ts"}],
                                 [{"src": "consumer", "type": "CALLS", "span": [line, line]}])
    assert "worker" not in sites.get(("consumer", line), set())


@pytest.mark.parametrize("extension,library,consumer", [
    ("py", "def worker():\n    pass\n",
     "from library import worker as original\ndef f():\n    _, worker = (None, original)\n    worker()\n"),
    ("py", "def worker():\n    pass\n",
     "from library import worker as original\ndef f():\n    worker = 1\n    def replace():\n        nonlocal worker\n        worker = original\n    replace()\n    worker()\n"),
    ("ts", "export function worker() {}\n",
     "import { worker as original } from './library';\nfunction f() {\n  const [worker] = [original];\n  worker();\n}\n"),
])
def test_projection_keeps_destructured_import_alias_candidate(tmp_path: Path, extension, library, consumer):
    (tmp_path / f"library.{extension}").write_text(library, encoding="utf-8")
    (tmp_path / f"consumer.{extension}").write_text(consumer, encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    view = project_graph(tmp_path, build=True)
    row = next(row for row in view["contracts"] if row["id"].endswith(f"/library.{extension}#worker"))
    assert any(f"consumer.{extension}" in consumer_id for consumer_id in row["consumers"])
    assert row["edge"]["resolved"] == "syntactic"
    assert row["edge"]["verified"] is False


@pytest.mark.parametrize("local_first", [True, False])
def test_projection_keeps_same_callee_from_a_different_scope(tmp_path: Path, local_first):
    (tmp_path / "library.py").write_text("def worker():\n    pass\n", encoding="utf-8")
    local = "def local():\n    _, worker = (1, 'local')\n    worker()\n"
    external = "def external():\n    worker()\n"
    (tmp_path / "consumer.py").write_text((local + external) if local_first else (external + local), encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    view = project_graph(tmp_path, build=True)
    row = next(row for row in view["contracts"] if row["id"].endswith("/library.py#worker"))
    assert any("consumer.py" in consumer_id for consumer_id in row["consumers"])
    assert not any(row["id"].endswith("/library.py#worker") for row in actionable_unmatched_contracts(tmp_path))
    scoped = project_graph(tmp_path, symbol="worker", depth=1)
    scoped_row = next(row for row in scoped["contracts"] if row["id"].endswith("/library.py#worker"))
    assert any("consumer.py" in consumer_id for consumer_id in scoped_row["consumers"])



def test_enrichment_keeps_spanless_call_alongside_bound_call():
    base = {"src": "consumer", "dst": "worker", "type": "CALLS", "resolved": "syntactic"}
    edges = _enrich_edges([{**base, "span": [3, 3]}, {**base, "span": None}], {}, preserve_call_sites=True)
    assert {tuple(edge["span"] or ()) for edge in edges} == {(3, 3), ()}
