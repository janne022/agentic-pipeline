import subprocess

import pytest

from hermes_pipeline.graph_view import project_graph


@pytest.mark.parametrize("consumer,ambiguous", [
    ("function f(worker: () => void) {\n  worker();\n}\n", True),
    ("function f(source: any) {\n  var worker = source;\n  worker();\n}\n", True),
    ("function outer(source: any) {\n  const worker = source;\n  function inner() {\n    worker();\n  }\n}\n", True),
    ("var worker = source;\nfunction f() {\n  worker();\n}\n", True),
    ("function f() {\n  worker();\n}\n", False),
])
def test_typescript_call_scope_keeps_unknown_bindings_ambiguous(tmp_path, consumer, ambiguous):
    (tmp_path / "library.ts").write_text("export function worker() {}\n", encoding="utf-8")
    (tmp_path / "consumer.ts").write_text(consumer, encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=tmp_path, check=True)
    view = project_graph(tmp_path, build=True)
    row = next(row for row in view["contracts"] if row["id"].endswith("/library.ts#worker"))
    if ambiguous:
        assert not row["matched"]
        assert row["ambiguous_call_count"] >= 1
    else:
        assert row["matched"]
        assert row["edge"]["verified"] is False
