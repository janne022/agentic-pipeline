import subprocess

import pytest

from agentic_pipeline.graph_view import project_graph


def _rows(tmp_path, files):
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    return project_graph(tmp_path, build=True)["contracts"]


def _row(rows, suffix):
    return next(row for row in rows if row["id"].endswith(suffix))


@pytest.mark.parametrize("source,matched", [
    ("class A:\n    pass\n\ndef f():\n    return A()\n", True),
    ("class A:\n    pass\nA = other\n\ndef f():\n    return A()\n", False),
    ("from dataclasses import dataclass\n\n@dataclass\nclass A:\n    x: int = 0\n\ndef f():\n    return A()\n", True),
    ("def register(c):\n    return c\n\n@register\nclass A:\n    pass\n\ndef f():\n    return A()\n", False),
])
def test_same_file_class_instantiation(tmp_path, source, matched):
    rows = _rows(tmp_path, {"mod.py": source, "other.py": "x = 1\n"})
    row = _row(rows, "/mod.py#A")
    assert row["matched"] is matched
    if not matched:
        assert row["ambiguous_call_count"] >= 1


@pytest.mark.parametrize("call,matched", [
    ("y = [g(i) for i in z]\n", True),
    ("y = sorted(g(i) for i in z)\n", True),
    ("y = lambda: g(1)\n", True),
    ("y = {k: g(k) for k in z}\n", True),
    ("y = [g(1) for g in fns]\n", False),
    ("y = lambda g: g(1)\n", False),
])
def test_calls_inside_expression_scopes(tmp_path, call, matched):
    rows = _rows(tmp_path, {"mod.py": f"def g(x):\n    return x\n\nz = []\nfns = []\n{call}"})
    row = _row(rows, "/mod.py#g")
    assert row["matched"] is matched


@pytest.mark.parametrize("source,matched", [
    ("def f():\n    return g()\n\ndef g():\n    return 1\n", True),
    ("g()\n\ndef g():\n    return 1\n", False),
])
def test_forward_reference_only_from_function_body(tmp_path, source, matched):
    row = _row(_rows(tmp_path, {"mod.py": source}), "/mod.py#g")
    assert row["matched"] is matched


@pytest.mark.parametrize("init,consumer,matched", [
    ("def load(p):\n    return p\n", "from pkg import load\n\ndef run():\n    return load(1)\n", True),
    ("def load(p):\n    return p\n", "def run():\n    from pkg import load\n    return load(1)\n", True),
    ("def load(p):\n    return p\n", "from pkg import load as ld\n\ndef run():\n    return ld(1)\n", False),
    # A re-export in ``__init__`` is followed to the definition in ``impl.py``.
    ("from .impl import load\n", "from pkg import load\n\ndef run():\n    return load(1)\n", True),
    ("def __getattr__(n):\n    return None\ndef load(p):\n    return p\n",
     "from pkg import load\n\ndef run():\n    return load(1)\n", False),
    ("def load(p):\n    return p\nload = something\n", "from pkg import load\n\ndef run():\n    return load(1)\n", False),
])
def test_from_import_of_function_binds_definition(tmp_path, init, consumer, matched):
    files = {"pkg/__init__.py": init, "pkg/impl.py": "def load(p):\n    return p\n", "caller.py": consumer}
    rows = _rows(tmp_path, files)
    row = _row(rows, "/pkg/__init__.py#load" if "from .impl" not in init else "/pkg/impl.py#load")
    if "from .impl" not in init:
        # The re-export row is also reached by its own import edge.
        assert row["matched"] is matched
    else:
        assert row["matched"] is matched
        assert any(c.split("#")[0].endswith("/caller.py") for c in row["consumers"])
    if not matched and "ld(" not in consumer:
        assert row["ambiguous_call_count"] >= 1


def test_relative_from_import_binds_definition(tmp_path):
    rows = _rows(tmp_path, {
        "pkg/__init__.py": "",
        "pkg/advise.py": "def render_bundle(b):\n    return b\n",
        "pkg/caller.py": "from .advise import render_bundle\n\ndef run():\n    return render_bundle(1)\n",
    })
    assert _row(rows, "/pkg/advise.py#render_bundle")["matched"] is True


def test_python_local_does_not_create_cross_language_candidate(tmp_path):
    rows = _rows(tmp_path, {
        "a.py": "def go():\n    check = lambda: False\n    return check()\n",
        "w.ts": "export class FixtureWorld {\n  check() { return true }\n}\n",
    })
    row = next(row for row in rows if row["id"].endswith("FixtureWorld.check"))
    assert not row.get("ambiguous_calls")
    assert row.get("ambiguous_call_count", 0) == 0
    assert not row["consumers"]


def test_python_loop_variable_does_not_create_nested_candidate(tmp_path):
    nested = "def {0}():\n    def literal():\n        pass\n    return literal\n"
    rows = _rows(tmp_path, {
        "a.py": "def go(x):\n    for literal in x:\n        literal.strip()\n",
        "b.py": nested.format("outer") + "\n" + nested.format("other"),
    })
    literals = [row for row in rows if row["name"] == "literal"]
    assert literals
    for row in literals:
        assert row.get("ambiguous_call_count", 0) == 0
        assert not row.get("ambiguous_calls")
