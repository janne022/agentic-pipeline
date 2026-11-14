import json
import subprocess
from pathlib import Path

import pytest

from hermes_pipeline.graph_view import project_graph
from hermes_pipeline.runner import run_checks


def _commit(repo: Path) -> None:
    for args in [("init", "-q", "-b", "main"), ("config", "user.name", "test"),
                 ("config", "user.email", "test@example.com"), ("add", "."),
                 ("commit", "-qm", "fixture")]:
        subprocess.run(["git", *args], cwd=repo, check=True)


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
    _commit(tmp_path)
    view = project_graph(tmp_path, build=True)
    row = next(row for row in view["contracts"] if row["id"].endswith("/library.ts#worker"))
    if ambiguous:
        assert not row["matched"]
        assert row["ambiguous_call_count"] >= 1
    else:
        assert row["matched"]
        assert row["edge"]["verified"] is False


CANDIDATE_TS = "export function worker() {}\nexport default function primary() {}\n"


@pytest.mark.parametrize("caller,target,matched", [
    # A named import binds the name to that file's export.
    ("import { worker } from './candidate';\nexport function invoke() {\n  return worker();\n}\n",
     "worker", True),
    # An aliased named import reaches the export under its own name.
    ("import { worker as run } from './candidate';\nexport function invoke() {\n  return run();\n}\n",
     "worker", True),
    # A default import reaches the file's declared default export.
    ("import main from './candidate';\nexport function invoke() {\n  return main();\n}\n",
     "primary", True),
    # A namespace import binds the module; its member is the definition.
    ("import * as ns from './candidate';\nexport function invoke() {\n  return ns.worker();\n}\n",
     "worker", True),
    # Importing a different name binds nothing called worker.
    ("import { primary } from './candidate';\nexport function invoke() {\n  return worker();\n}\n",
     "worker", True),
    # A package import binds only its own names; other calls stay attributable.
    ("import { thing } from 'some-package';\nexport function invoke() {\n  return worker();\n}\n",
     "worker", True),
    # A local rebinding of the imported name hides the import.
    ("import { worker } from './candidate';\nexport function invoke(source: any) {\n"
     "  const worker = source;\n  return worker();\n}\n", "worker", False),
    # A parameter of the imported name shadows it.
    ("import { worker } from './candidate';\nexport function invoke(worker: () => void) {\n"
     "  return worker();\n}\n", "worker", False),
    # A namespace whose name is rebound inside the call's scope is not the module.
    ("import * as ns from './candidate';\nexport function invoke(source: any) {\n"
     "  const ns = source;\n  return ns.worker();\n}\n", "worker", False),
    # An unresolvable specifier does not establish where worker comes from.
    ("import { worker } from 'some-package';\nexport function invoke() {\n  return worker();\n}\n",
     "worker", False),
    # A dynamic import's result is an unknown value.
    ("export async function invoke() {\n  const ns = await import('./candidate');\n"
     "  return ns.worker();\n}\n", "worker", False),
])
def test_es_imports_bind_the_names_they_import(tmp_path, caller, target, matched):
    (tmp_path / "candidate.ts").write_text(CANDIDATE_TS, encoding="utf-8")
    (tmp_path / "caller.ts").write_text(caller, encoding="utf-8")
    _commit(tmp_path)
    rows = project_graph(tmp_path, build=True)["contracts"]
    row = next(row for row in rows if row["id"].endswith(f"/candidate.ts#{target}"))
    assert row["matched"] is matched
    if matched:
        assert any(consumer.endswith("/caller.ts") for consumer in row["consumers"])
    else:
        assert not row["consumers"]
        assert row["ambiguous_call_count"] >= 1


def test_named_import_selects_the_imported_file_over_a_same_named_definition(tmp_path):
    (tmp_path / "candidate.ts").write_text("export function worker() {}\n", encoding="utf-8")
    (tmp_path / "other.ts").write_text("export function worker() {}\n", encoding="utf-8")
    (tmp_path / "caller.ts").write_text(
        "import { worker } from './candidate';\nexport function invoke() {\n  return worker();\n}\n",
        encoding="utf-8")
    _commit(tmp_path)
    rows = {row["id"].rsplit("/", 1)[-1]: row for row in project_graph(tmp_path, build=True)["contracts"]
            if row["id"].endswith("#worker")}
    assert rows["candidate.ts#worker"]["matched"]
    assert not rows["other.ts#worker"]["matched"]
    assert not rows["other.ts#worker"]["consumers"]


def _diff(path: str) -> str:
    return (f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n"
            "@@ -1 +1,2 @@\n+export function touched() {}\n+\n")


def test_contract_orphans_gate_passes_an_imported_typescript_call(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".hermes").mkdir(parents=True)
    (repo / ".hermes" / "pipeline.yaml").write_text(
        "version: 1\ngates:\n  contract_orphans: {}\n", encoding="utf-8")
    (repo / "candidate.ts").write_text("export function worker(){}\n", encoding="utf-8")
    (repo / "caller.ts").write_text(
        "import { worker } from './candidate';\nexport function invoke(){ return worker(); }\n",
        encoding="utf-8")
    _commit(repo)
    def violations(path: str) -> tuple[int, list[str]]:
        code = run_checks(repo, diff=_diff(path), only=["contract-orphans"])
        gates = json.loads((repo / ".hermes" / "artifacts" / "last-check.json").read_text())["gates"]
        return code, next(g for g in gates if g["name"] == "contract-orphans")["violations"]

    # worker is consumed through the import, so its definition holds nothing.
    code, found = violations("candidate.ts")
    assert code == 0, found
    # The caller's own export (invoke) is a genuine orphan; the worker call is
    # not an unresolved possible call.
    _, found = violations("caller.ts")
    assert not any("unresolved possible calls" in item or "'worker'" in item for item in found)
