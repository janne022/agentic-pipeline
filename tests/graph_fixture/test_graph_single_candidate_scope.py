"""A bare Python call that matches exactly one definition by name is still
scope-checked: nested definitions are reachable only from their own file and
class-scope names are invisible to the methods of that class."""
import subprocess
from pathlib import Path

from agentic_pipeline.graph_view import project_graph


def _rows(repo: Path, files: dict[str, str]) -> dict:
    for name, text in files.items():
        (repo / name).write_text(text, encoding="utf-8")
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=repo, check=True)
    return {row["id"].rsplit("/", 1)[-1]: row for row in project_graph(repo, build=True)["contracts"]}


def _consumed_by(row: dict, filename: str) -> bool:
    return any(consumer.endswith(f"/{filename}") for consumer in row["consumers"])


def test_bare_call_in_method_does_not_resolve_to_class_scope_helper(tmp_path):
    rows = _rows(tmp_path, {
        "svc.py": "class Svc:\n    def tidy(self):\n        return 1\n\n"
                  "    def run(self):\n        return tidy()\n",
    })
    assert not _consumed_by(rows["svc.py#Svc.tidy"], "svc.py")


def test_bare_call_does_not_resolve_to_nested_def_in_other_file(tmp_path):
    rows = _rows(tmp_path, {
        "lib.py": "def outer():\n    def nested_step():\n        return 1\n    return nested_step\n",
        "use.py": "def go():\n    return nested_step()\n",
    })
    nested = next(row for key, row in rows.items() if key.startswith("lib.py#nested_step"))
    assert not _consumed_by(nested, "use.py")


def test_bare_call_to_a_module_level_function_still_resolves(tmp_path):
    rows = _rows(tmp_path, {
        "lib.py": "def shared_step():\n    return 1\n",
        "use.py": "def go():\n    return shared_step()\n",
    })
    assert _consumed_by(rows["lib.py#shared_step"], "use.py")
