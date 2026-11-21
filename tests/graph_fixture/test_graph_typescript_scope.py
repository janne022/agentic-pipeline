import json
import subprocess
from pathlib import Path

import pytest

from fixture_repo import fx_repo, project_lifted  # noqa: F401
from hermes_pipeline.graph_view import project_graph
from hermes_pipeline.runner import run_checks


@pytest.fixture(scope="module")
def real(fx_repo: Path) -> dict:  # noqa: F811
    """The fixture repository's projection (its ``features/support`` TS files)."""
    return project_lifted(fx_repo)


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


INVOKE_WORKER = "import { worker } from './candidate';\nexport function invoke() {\n  return worker();\n}\n"
REAL_TS = "export function worker() {}\n"


@pytest.mark.parametrize("candidate,attributed,unattributed", [
    # (a) A re-export is followed to its definition, and a same-named method is not the export.
    ("export { worker } from './real';\nexport class Svc { worker() {} }\n",
     "real.ts#worker", ["candidate.ts#Svc.worker"]),
    # (b) A nested function is not the file's top-level export; the re-export is.
    ("export { worker } from './real';\nexport function setup() {\n  function worker() {}\n}\n",
     "real.ts#worker", ["candidate.ts#worker"]),
    # (c) ``export { other as worker }`` exports ``other``, not the local worker.
    ("function worker() {}\nfunction other() { return 1; }\nexport { other as worker };\n",
     "candidate.ts#other", ["candidate.ts#worker", "real.ts#worker"]),
    # An exported local declared before the export clause.
    ("function local() {}\nexport { local as worker };\n", "candidate.ts#local", ["real.ts#worker"]),
    # A name the file declares but does not export is not reachable by import.
    ("function worker() {}\n", None, ["candidate.ts#worker", "real.ts#worker"]),
])
def test_named_import_reaches_only_the_top_level_export(tmp_path, candidate, attributed, unattributed):
    (tmp_path / "candidate.ts").write_text(candidate, encoding="utf-8")
    (tmp_path / "real.ts").write_text(REAL_TS, encoding="utf-8")
    (tmp_path / "caller.ts").write_text(INVOKE_WORKER, encoding="utf-8")
    _commit(tmp_path)
    rows = {row["id"].rsplit("/", 1)[-1]: row for row in project_graph(tmp_path, build=True)["contracts"]}

    def called_from_caller(row):
        return any(consumer.endswith("/caller.ts") for consumer in row["consumers"])

    if attributed is not None:
        assert rows[attributed]["matched"] and called_from_caller(rows[attributed])
    for key in unattributed:
        assert not called_from_caller(rows[key]), key
    if attributed is None:
        # The call is retained as an unresolved possible call, not dropped.
        assert any(call["file"] == "caller.ts" for call in rows["real.ts#worker"]["ambiguous_calls"])


@pytest.mark.parametrize("candidate", [
    "export class Svc { worker() {} }\n",
    "export * from './real';\nexport class Svc { worker() {} }\n",
])
def test_namespace_member_is_not_a_same_named_method(tmp_path, candidate):
    (tmp_path / "candidate.ts").write_text(candidate, encoding="utf-8")
    (tmp_path / "real.ts").write_text(REAL_TS, encoding="utf-8")
    (tmp_path / "caller.ts").write_text(
        "import * as ns from './candidate';\nexport function invoke() {\n  return ns.worker();\n}\n",
        encoding="utf-8")
    _commit(tmp_path)
    rows = {row["id"].rsplit("/", 1)[-1]: row for row in project_graph(tmp_path, build=True)["contracts"]}
    for key in ("candidate.ts#Svc.worker", "real.ts#worker"):
        assert not any(consumer.endswith("/caller.ts") for consumer in rows[key]["consumers"]), key
    assert any(call["file"] == "caller.ts" and call["callee"] == "ns.worker"
               for call in rows["candidate.ts#Svc.worker"]["ambiguous_calls"])


def _rows(repo: Path) -> dict:
    return {row["id"].rsplit("/", 1)[-1]: row for row in project_graph(repo, build=True)["contracts"]}


def _called_from(row: dict, filename: str) -> bool:
    return any(consumer.endswith(f"/{filename}") for consumer in row["consumers"])


def test_export_matches_a_disambiguated_top_level_id(tmp_path):
    # Two same-named functions get ``@L..C..`` ids; the top-level export is
    # still the one an import reaches, and the nested one is not.
    (tmp_path / "candidate.ts").write_text(
        "export function worker() {}\nfunction setup() {\n  function worker() {}\n}\n", encoding="utf-8")
    (tmp_path / "caller.ts").write_text(INVOKE_WORKER, encoding="utf-8")
    _commit(tmp_path)
    rows = _rows(tmp_path)
    top = next(key for key in rows if key.startswith("candidate.ts#worker@L1"))
    nested = next(key for key in rows if key.startswith("candidate.ts#worker@L3"))
    assert rows[top]["matched"] and _called_from(rows[top], "caller.ts")
    assert not _called_from(rows[nested], "caller.ts")


@pytest.mark.parametrize("steps", [
    # Module-level call.
    "import { startFixture } from './fixture.ts';\nstartFixture('a');\n",
    # Inside a callback with a TypeScript ``this`` parameter, next to a class.
    "import { startFixture } from './fixture.ts';\nclass FixtureWorld {}\n"
    "export const run = async function (this: FixtureWorld) {\n  await startFixture('a');\n};\n",
])
def test_imported_call_outside_a_plain_function_is_attributed(tmp_path, steps):
    (tmp_path / "fixture.ts").write_text(
        "export async function startFixture(mutation = '') {\n  return mutation;\n}\n", encoding="utf-8")
    (tmp_path / "steps.ts").write_text(steps, encoding="utf-8")
    _commit(tmp_path)
    row = _rows(tmp_path)["fixture.ts#startFixture"]
    assert row["matched"] and _called_from(row, "steps.ts")


@pytest.mark.parametrize("declaration", [
    "export class Svc {\n  static make() {}\n}\n",
    "export abstract class Svc {\n  static make() {}\n}\n",
    "@dec\nexport class Svc {\n  static make() {}\n}\n",
    "export @dec class Svc {\n  static make() {}\n}\n",
])
def test_static_member_of_an_imported_class_is_that_class_member(tmp_path, declaration):
    (tmp_path / "candidate.ts").write_text(
        "function dec(value: any) { return value; }\n" + declaration
        + "export class Other {\n  static make() {}\n}\n", encoding="utf-8")
    (tmp_path / "elsewhere.ts").write_text("export class Svc {\n  static make() {}\n}\n", encoding="utf-8")
    (tmp_path / "caller.ts").write_text(
        "import { Svc } from './candidate';\nexport function invoke() {\n  return Svc.make();\n}\n",
        encoding="utf-8")
    _commit(tmp_path)
    rows = _rows(tmp_path)
    member = next(key for key, row in rows.items() if key.startswith("candidate.ts#")
                  and key.endswith("make") and "Other" not in key)
    assert rows[member]["matched"] and _called_from(rows[member], "caller.ts")
    for key in ("candidate.ts#Other.make", "elsewhere.ts#Svc.make"):
        assert not _called_from(rows[key], "caller.ts"), key


def test_static_member_requires_the_export_to_be_a_class(tmp_path):
    (tmp_path / "candidate.ts").write_text(
        "export function Svc() {\n  function make() {}\n}\n", encoding="utf-8")
    (tmp_path / "caller.ts").write_text(
        "import { Svc } from './candidate';\nexport function invoke() {\n  return Svc.make();\n}\n",
        encoding="utf-8")
    _commit(tmp_path)
    row = _rows(tmp_path)["candidate.ts#make"]
    assert not _called_from(row, "caller.ts")


def test_export_keyword_on_its_own_line_still_exports(tmp_path):
    (tmp_path / "candidate.ts").write_text("export\nfunction worker() {}\n", encoding="utf-8")
    (tmp_path / "caller.ts").write_text(INVOKE_WORKER, encoding="utf-8")
    _commit(tmp_path)
    row = _rows(tmp_path)["candidate.ts#worker"]
    assert row["matched"] and _called_from(row, "caller.ts")


def test_real_repository_step_calls_reach_the_fixture_export(real):  # fixture repo: same TS shape  # noqa: F811
    row = next(row for row in real["contracts"]
               if row["id"].endswith("features/support/fixture.ts#startFixture"))
    assert row["matched"]
    assert any(consumer.endswith("features/support/steps.ts") for consumer in row["consumers"])
    assert not any(call["file"] == "features/support/steps.ts" for call in row.get("ambiguous_calls") or [])


@pytest.mark.parametrize("probe", [
    {"candidate.ts": "export function worker(){}\nfunction setup(){\n  function worker(){}\n}\n",
     "caller.ts": "import { worker } from './candidate';\nexport function invoke(){ return worker(); }\n"},
    {"fixture.ts": "export async function startFixture(m = '') { return m; }\n",
     "steps.ts": "import { startFixture } from './fixture.ts';\nstartFixture('a');\n"},
    {"candidate.ts": "export class Svc { static make(){} }\n",
     "caller.ts": "import { Svc } from './candidate';\nexport function invoke(){ return Svc.make(); }\n"},
])
def test_contract_orphans_gate_holds_no_resolved_import_call(tmp_path, probe):
    repo = tmp_path / "repo"
    (repo / ".hermes").mkdir(parents=True)
    (repo / ".hermes" / "pipeline.yaml").write_text(
        "version: 1\ngates:\n  contract_orphans: {}\n", encoding="utf-8")
    for name, text in probe.items():
        (repo / name).write_text(text, encoding="utf-8")
    _commit(repo)
    definition = next(iter(probe))
    for name in probe:
        code = run_checks(repo, diff=_diff(name), only=["contract-orphans"])
        gates = json.loads((repo / ".hermes" / "artifacts" / "last-check.json").read_text())["gates"]
        violations = next(g for g in gates if g["name"] == "contract-orphans")["violations"]
        assert not any("unresolved possible calls" in item for item in violations), (name, violations)
        # The first probe's nested helper is deliberately uncalled, so only the
        # probes whose every definition is consumed can expect a clean exit.
        if name == definition and "function setup" not in probe[name]:
            assert code == 0, violations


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


def test_nested_function_in_abstract_class_method_is_not_a_static_member(tmp_path):
    (tmp_path / "candidate.ts").write_text(
        "export abstract class Svc {\n  static keep() {}\n  run() {\n    function make() {}\n  }\n}\n",
        encoding="utf-8")
    (tmp_path / "caller.ts").write_text(
        "import { Svc } from './candidate';\nexport function invoke() {\n  Svc.keep();\n  return Svc.make();\n}\n",
        encoding="utf-8")
    _commit(tmp_path)
    rows = _rows(tmp_path)
    assert not _called_from(rows["candidate.ts#make"], "caller.ts")
    # The real static member of the same abstract class stays attributed.
    assert _called_from(rows["candidate.ts#keep"], "caller.ts")


def test_program_scope_loop_variable_is_not_the_import(tmp_path):
    (tmp_path / "lib.ts").write_text("export function worker() {}\n", encoding="utf-8")
    (tmp_path / "caller.ts").write_text(
        "import { worker } from './lib';\nconst items: Array<() => void> = [];\n"
        "for (const worker of items) {\n  worker();\n}\n", encoding="utf-8")
    _commit(tmp_path)
    assert not _called_from(_rows(tmp_path)["lib.ts#worker"], "caller.ts")


def test_aliased_import_does_not_bind_the_exported_name_locally(tmp_path):
    (tmp_path / "lib.ts").write_text("export function worker() {}\n", encoding="utf-8")
    (tmp_path / "caller.ts").write_text(
        "import { worker as w } from './lib';\nworker();\n", encoding="utf-8")
    _commit(tmp_path)
    rows = _rows(tmp_path)
    assert not _called_from(rows["lib.ts#worker"], "caller.ts")
    assert not any(key.startswith("name:") or row["id"].startswith("name:") for key, row in rows.items())


def test_aliased_import_is_still_attributed_under_its_alias(tmp_path):
    (tmp_path / "lib.ts").write_text("export function worker() {}\n", encoding="utf-8")
    (tmp_path / "caller.ts").write_text(
        "import { worker as w } from './lib';\nw();\n", encoding="utf-8")
    _commit(tmp_path)
    assert _called_from(_rows(tmp_path)["lib.ts#worker"], "caller.ts")
