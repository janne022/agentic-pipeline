import subprocess

import pytest

from hermes_pipeline.graph_view import project_graph


@pytest.mark.parametrize("consumer,matched", [
    ("import library as x\ndef caller():\n    x.worker()\n", True),
    ("def caller():\n    import library as x\n    x.worker()\n", True),
    ("def outer():\n    import library as x\n    def caller():\n        x.worker()\n", True),
    ("def setup():\n    import library as x\ndef caller():\n    x.worker()\n", False),
    ("def caller(value):\n    import library as x\n    x = value\n    x.worker()\n", False),
    ("import library as x\nx = object()\ndef caller():\n    x.worker()\n", False),
    ("import library as x\ndef replace(value):\n    global x\n    x = value\ndef caller():\n    x.worker()\n", False),
    ("def caller(flag):\n    if flag:\n        import library as x\n    x.worker()\n", False),
    ("import library as x\ndef caller():\n    x.other.worker()\n", False),
])
def test_qualified_calls_require_visible_unchanged_module_binding(tmp_path, consumer, matched):
    (tmp_path / "library.py").write_text("def worker():\n    pass\n", encoding="utf-8")
    (tmp_path / "consumer.py").write_text(consumer, encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    view = project_graph(tmp_path, build=True)
    row = next(row for row in view["contracts"] if row["id"].endswith("/library.py#worker"))
    assert row["matched"] is matched
    if not matched:
        assert row["ambiguous_call_count"] >= 1


def test_from_import_may_select_package_attribute_over_same_named_submodule(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    (package / "__init__.py").write_text("from . import alternate as real\n", encoding="utf-8")
    (package / "real.py").write_text("def worker():\n    pass\n", encoding="utf-8")
    (package / "alternate.py").write_text("def worker():\n    pass\n", encoding="utf-8")
    (tmp_path / "consumer.py").write_text(
        "from package import real as x\ndef caller():\n    x.worker()\n", encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    rows = project_graph(tmp_path, build=True)["contracts"]
    for filename in ("real.py", "alternate.py"):
        row = next(row for row in rows if row["id"].endswith(f"/package/{filename}#worker"))
        assert not row["matched"]
        assert any(call["file"] == "consumer.py" and call["callee"] == "x.worker"
                   for call in row["ambiguous_calls"])
