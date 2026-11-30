from pathlib import Path
import subprocess

import pytest

from agentic_pipeline.graph_view import _call_shadowed_names, _enrich_edges, actionable_unmatched_contracts, project_graph


@pytest.mark.parametrize("source", [
    "def f(original):\n    _, worker = (None, original)\n    worker()\n",
    "def f(worker):\n    worker()\n",
    "def f(worker):\n    worker()\n    worker = 1\n",
    "def f(original):\n    worker = 1\n    worker = original\n    worker()\n",
    "def f(original):\n    worker = []\n    worker = original\n    worker()\n",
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
    "def worker():\n    pass\nworker = other\nworker()\n",
    "@replace\ndef worker():\n    pass\nworker()\n",
    "def worker():\n    pass\ndef worker():\n    pass\nworker()\n",
    "def worker():\n    pass\ntry:\n    fail()\nexcept Exception as worker:\n    pass\nworker()\n",
    "if enabled:\n    def worker():\n        pass\nworker()\n",
    "worker()\ndef worker():\n    pass\nworker()\n",
    "def outer(worker):\n    worker()\n    def worker():\n        pass\n",
])
def test_rebound_or_decorated_definition_is_not_resolved_as_local(tmp_path, source):
    (tmp_path / "consumer.py").write_text(source, encoding="utf-8")
    line = next(i for i, text in enumerate(source.splitlines(), 1) if text.strip() == "worker()")
    known = {}
    _call_shadowed_names(tmp_path, [{"id": "consumer", "type": "file", "file": "consumer.py"}],
                         [{"src": "consumer", "type": "CALLS", "span": [line, line]}],
                         local_definitions=known)
    assert "worker" not in known.get(("consumer", line), {})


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
    assert any(call["file"] == f"consumer.{extension}" and call["callee"] == "worker"
               for call in row["ambiguous_calls"])
    assert row["ambiguous_call_count"] >= 1
    assert "unknown origin" in row["classification_reading"]
    assert row["verification"] != "call-edge"
    assert not row["actionable"]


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


def test_spanless_or_unsupported_calls_are_not_treated_as_resolved(tmp_path):
    uncertain = {}
    nodes = [{"id": "python", "type": "file", "file": "source.py"},
             {"id": "other", "type": "file", "file": "source.rs"}]
    edges = [{"src": "python", "type": "CALLS", "span": None},
             {"src": "other", "type": "CALLS", "span": [4, 4]}]
    _call_shadowed_names(tmp_path, nodes, edges, uncertain=uncertain)
    assert uncertain[("python", 0)] == {"*"}
    assert uncertain[("other", 4)] == {"*"}


def test_known_same_file_definition_does_not_consume_another_definition(tmp_path):
    (tmp_path / "library.py").write_text("def worker():\n    return 1\n", encoding="utf-8")
    (tmp_path / "consumer.py").write_text(
        "def worker():\n    return 2\n\ndef invoke():\n    return worker()\n", encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    view = project_graph(tmp_path, build=True)
    library = next(row for row in view["contracts"] if row["id"].endswith("/library.py#worker"))
    local = next(row for row in view["contracts"] if row["id"].endswith("/consumer.py#worker"))
    assert library["actionable"] and not library["consumers"]
    assert local["matched"] and local["verification"] == "call-edge"


@pytest.mark.parametrize("binding, ambiguous", [("value", True), ("[]", False), (None, True)])
def test_shadowed_module_receiver_does_not_resolve_through_import(tmp_path, binding, ambiguous):
    (tmp_path / "library.py").write_text("def worker():\n    return 1\n", encoding="utf-8")
    body = ("def invoke(module):\n    module.worker()\n" if binding is None else
            f"def invoke(value):\n    module = {binding}\n    module.worker()\n")
    (tmp_path / "consumer.py").write_text(
        "import library as module\n" + body, encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    view = project_graph(tmp_path, build=True)
    row = next(row for row in view["contracts"] if row["id"].endswith("/library.py#worker"))
    assert any(call["callee"] == "module.worker" for call in row.get("ambiguous_calls", [])) is ambiguous
    assert row["verification"] != "call-edge"
    assert not row["matched"] and not row["consumers"]
    if ambiguous and not row["consumers"]:
        assert "No consumer has been established" in row["classification_reading"]
        assert "nothing consumes it" not in row["classification_reading"]


@pytest.mark.parametrize("consumer", [
    "def invoke():\n    external.publish()\n",
    "import other as external\ndef invoke():\n    external.publish()\n",
])
def test_unknown_qualified_receiver_does_not_resolve_unique_member_by_name(tmp_path, consumer):
    (tmp_path / "library.py").write_text("def publish():\n    return 1\n", encoding="utf-8")
    (tmp_path / "other.py").write_text("value = 1\n", encoding="utf-8")
    (tmp_path / "consumer.py").write_text(consumer, encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    view = project_graph(tmp_path, build=True)
    row = next(row for row in view["contracts"] if row["id"].endswith("/library.py#publish"))
    assert not row["matched"] and not row["consumers"]
    assert row["verification"] != "call-edge"
    assert any(call["file"] == "consumer.py" and call["callee"] == "external.publish"
               for call in row["ambiguous_calls"])
    gate_rows = actionable_unmatched_contracts(tmp_path, include_ambiguous=True)
    assert any(candidate["id"] == row["id"] and "consumer.py" in candidate["ambiguous_files"]
               for candidate in gate_rows)


def test_relative_from_import_resolves_the_submodule_not_the_alias_name(tmp_path):
    # An empty package __init__ binds no ``real``, so the import binds the
    # submodule; the alias spelling ``external`` names a different file.
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "real.py").write_text("def publish():\n    return 1\n", encoding="utf-8")
    (package / "external.py").write_text("def publish():\n    return 2\n", encoding="utf-8")
    (package / "consumer.py").write_text("from . import real as external\ndef invoke():\n    external.publish()\n", encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    rows = project_graph(tmp_path, build=True)["contracts"]
    real = next(row for row in rows if row["id"].endswith("/pkg/real.py#publish"))
    wrong = next(row for row in rows if row["id"].endswith("/pkg/external.py#publish"))
    assert real["matched"] and real["verification"] == "call-edge"
    assert not wrong["matched"] and not wrong["consumers"]
