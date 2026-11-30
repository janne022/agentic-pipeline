import subprocess

import pytest

from agentic_pipeline.graph_view import project_graph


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


@pytest.mark.parametrize("init,consumer,matched", [
    # No package attribute can shadow the submodule: the import binds it.
    (None, "from package import real as x\ndef caller():\n    x.worker()\n", True),
    ("", "from package import real as x\ndef caller():\n    x.worker()\n", True),
    ("", "from package import real\ndef caller():\n    real.worker()\n", True),
    ("from .alternate import worker\n", "from package import real as x\ndef caller():\n    x.worker()\n", True),
    # The package itself binds the name, or may produce it dynamically.
    ("real = None\n", "from package import real as x\ndef caller():\n    x.worker()\n", False),
    ("def __getattr__(name):\n    return None\n",
     "from package import real as x\ndef caller():\n    x.worker()\n", False),
    ("from .alternate import *\n", "from package import real as x\ndef caller():\n    x.worker()\n", False),
    # A later rebinding still hides the module.
    ("", "from package import real as x\ndef caller(value):\n    x = value\n    x.worker()\n", False),
])
def test_from_import_binds_submodule_only_when_package_cannot_shadow_it(tmp_path, init, consumer, matched):
    package = tmp_path / "package"
    package.mkdir()
    if init is not None:
        (package / "__init__.py").write_text(init, encoding="utf-8")
    (package / "real.py").write_text("def worker():\n    pass\n", encoding="utf-8")
    (package / "alternate.py").write_text("def other():\n    pass\n", encoding="utf-8")
    (tmp_path / "consumer.py").write_text(consumer, encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    row = next(row for row in project_graph(tmp_path, build=True)["contracts"]
               if row["id"].endswith("/package/real.py#worker"))
    assert row["matched"] is matched
    if not matched:
        assert row["ambiguous_call_count"] >= 1


def test_relative_from_import_binds_sibling_submodule(tmp_path):
    package = tmp_path / "package"
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "store.py").write_text("def load_state():\n    pass\n", encoding="utf-8")
    (package / "service.py").write_text(
        "from . import store as storage\ndef caller():\n    storage.load_state()\n", encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    row = next(row for row in project_graph(tmp_path, build=True)["contracts"]
               if row["id"].endswith("/package/store.py#load_state"))
    assert row["matched"]
    assert row["verification"] == "call-edge"


def test_absolute_from_import_ignores_a_nested_same_suffixed_package(tmp_path):
    package = tmp_path / "tests" / "fixtures" / "email"
    package.mkdir(parents=True)
    (package / "utils.py").write_text("def worker():\n    pass\n", encoding="utf-8")
    (tmp_path / "consumer.py").write_text(
        "from email import utils\ndef caller():\n    utils.worker()\n", encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    row = next(row for row in project_graph(tmp_path, build=True)["contracts"]
               if row["id"].endswith("/fixtures/email/utils.py#worker"))
    assert not row["matched"]
    assert row["ambiguous_call_count"] >= 1
