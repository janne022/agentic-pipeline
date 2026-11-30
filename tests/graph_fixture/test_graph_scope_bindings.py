from pathlib import Path
import subprocess

import pytest

from agentic_pipeline.graph_view import _call_shadowed_names, project_graph


def _sites(tmp_path: Path, source: str, lines: list[int], name: str = "source.py"):
    (tmp_path / name).write_text(source, encoding="utf-8")
    nodes = [{"id": "file", "type": "file", "file": name}]
    edges = [{"src": "file", "dst": "worker.split", "type": "CALLS", "span": [line, line]} for line in lines]
    return _call_shadowed_names(tmp_path, nodes, edges)


def test_destructuring_is_local_to_the_function_containing_the_call(tmp_path):
    sites = _sites(tmp_path, "def first():\n    _, (worker, *rest) = (1, ('local', 'other'))\n    worker.split()\n\ndef second():\n    worker.split()\n", [3, 6])
    assert "worker" in sites[("file", 3)]
    assert "worker" not in sites[("file", 6)]


def test_local_list_stays_a_list_after_adding_unknown_iterable(tmp_path):
    source = "def f(values):\n    worker = [item for item in values]\n    worker += values\n    worker.split()\n"
    assert "worker" in _sites(tmp_path, source, [4])[("file", 4)]


def test_generator_on_call_line_does_not_hide_outer_list_binding(tmp_path):
    source = "def f(values):\n    worker = []\n    worker.extend(item for item in values)\n"
    assert "worker" in _sites(tmp_path, source, [3])[("file", 3)]


def test_same_named_call_inside_lambda_is_not_assumed_to_use_outer_binding(tmp_path):
    source = "def f(value):\n    worker = []\n    worker.append((lambda worker: worker())(value))\n"
    assert "worker" not in _sites(tmp_path, source, [3]).get(("file", 3), set())


def test_import_in_inner_scope_does_not_inherit_outer_shadow(tmp_path):
    sites = _sites(tmp_path, "def outer():\n    worker = 'local'\n    def inner():\n        import worker\n        worker.split()\n    worker.split()\n", [5, 6])
    assert "worker" not in sites[("file", 5)]
    assert "worker" in sites[("file", 6)]


def test_method_does_not_inherit_class_body_binding(tmp_path):
    sites = _sites(tmp_path, "class Example:\n    worker = value\n    def method(self):\n        worker.split()\n", [4])
    assert "worker" not in sites[("file", 4)]


def test_ambiguous_or_unparseable_sources_do_not_hide_calls(tmp_path):
    assert not _sites(tmp_path, "def broken(:\n    worker.split()\n", [2])
    assert not _sites(tmp_path, "def f(): return (lambda worker: worker.split())(value)\n", [1])
    assert not _sites(tmp_path, "function f() { const [worker] = xs; worker.split(); }\n", [1], "source.js")


@pytest.mark.parametrize("name", ["source.js", "source.jsx", "source.ts", "source.tsx"])
def test_js_array_binding_only_suppresses_calls_in_its_direct_block(tmp_path, name):
    source = "function first() {\n  const [x, [worker]] = [1, ['local']];\n  worker.split();\n}\nfunction second() {\n  worker.split();\n}\n"
    sites = _sites(tmp_path, source, [3, 6], name)
    assert "worker" in sites[("file", 3)]
    assert ("file", 6) not in sites


def test_js_ambiguous_or_nested_calls_remain_visible(tmp_path):
    source = "function first() {\n  const [worker] = rows;\n  if (flag) { worker.split(); }\n}\n"
    assert not _sites(tmp_path, source, [3], "source.js")


def test_ts_binding_inside_nested_block_does_not_escape_that_block(tmp_path):
    source = "function first() {\n  if (flag) {\n    const [worker] = ['local'];\n    worker.split();\n  }\n  worker.split();\n}\n"
    sites = _sites(tmp_path, source, [4, 6], "source.ts")
    assert "worker" in sites[("file", 4)]
    assert ("file", 6) not in sites


def test_ts_return_expression_uses_direct_block_binding(tmp_path):
    source = "function first() {\n  const [worker] = ['local'];\n  return worker.split();\n}\n"
    assert "worker" in _sites(tmp_path, source, [3], "source.ts")[("file", 3)]


def test_ts_nested_arrow_does_not_inherit_unproven_outer_binding(tmp_path):
    source = "function first() {\n  const [worker] = rows;\n  const f = () => worker.split();\n}\n"
    assert not _sites(tmp_path, source, [3], "source.ts")


def test_ts_object_binding_records_values_not_property_keys(tmp_path):
    source = "function first() {\n  const {worker: local, nested: {value: inner}} = {worker: 'local', nested: {value: 1}};\n  worker.split();\n}\n"
    sites = _sites(tmp_path, source, [3], "source.ts")
    assert sites[("file", 3)] == {"local", "inner"}


def test_ts_default_destructuring_binds_only_targets(tmp_path):
    source = "function first() {\n  const [worker = fallback, ...rest] = data;\n  worker.split();\n}\n"
    sites = _sites(tmp_path, source, [3], "source.ts")
    assert ("file", 3) not in sites


def test_deep_or_unreadable_parser_keeps_candidates_visible(tmp_path, monkeypatch):
    from agentic_pipeline import graph_view
    from agentic_pipeline.repo_graph import extract
    def fail(*args, **kwargs):
        raise RecursionError("too deep")
    monkeypatch.setattr(graph_view.ast, "parse", fail)
    monkeypatch.setattr(extract, "parser_for", fail)
    assert not _sites(tmp_path, "worker()\n", [1])
    assert not _sites(tmp_path, "worker();\n", [1], "source.ts")


@pytest.mark.parametrize("genuine", [False, True])
def test_projection_distinguishes_tuple_binding_from_other_scope(tmp_path, genuine):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "library.py").write_text("def worker():\n    pass\n", encoding="utf-8")
    source = "def local():\n    _, worker = (1, 'local')\n    worker.split()\n"
    if genuine:
        source += "\ndef external():\n    worker()\n"
    (repo / "consumer.py").write_text(source, encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "fixture"], cwd=repo, check=True)
    view = project_graph(repo, build=True)
    row = next(row for row in view["contracts"] if row["id"].endswith("/library.py#worker"))
    assert row["matched"] is genuine
    assert (row["verification"] == "call-edge") is genuine


@pytest.mark.parametrize("extension", ["ts"])
@pytest.mark.parametrize("genuine", [False, True])
@pytest.mark.parametrize("binding", ["const [worker] = ['local'];", "const {item: worker} = {item: 'local'};"])
def test_js_projection_preserves_calls_from_other_functions(tmp_path, extension, genuine, binding):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / f"library.{extension}").write_text("export function worker() {}\n", encoding="utf-8")
    source = f"function local() {{\n  {binding}\n  worker.split();\n}}\n"
    if genuine:
        source += "function external() {\n  worker();\n}\n"
    (repo / f"consumer.{extension}").write_text(source, encoding="utf-8")
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "test"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-qm", "fixture"], cwd=repo, check=True)
    view = project_graph(repo, build=True)
    row = next(row for row in view["contracts"] if row["id"].endswith(f"/library.{extension}#worker"))
    assert row["matched"] is genuine
