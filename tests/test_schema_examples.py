"""Schema examples from t_0b7d66f8 comment 7 parse clean.

Acceptance: "schema examples parse clean: the FastAPI+React example in
t_0b7d66f8 comment 7, the .NET example, minimal `version: 1`, missing
manifest -> defaults; unknown gates key -> exit 2".

C2 resolution: contract_drift carries spec/gen_cmd/check_cmd (gen_paths
dropped — check_cmd carries the paths explicitly). The FastAPI example
therefore uses `check_cmd: "git diff --exit-code web/src/api"`.
"""

import pytest

from hermes_pipeline.manifest import ManifestError, load_validate, plan_gates

FASTAPI_REACT_EXAMPLE = """\
version: 1
repo: { owner: janne022, name: skafferi, default_branch: main }
stacks: [python, node]
gates:
  lint:      { cmd: "ruff check ." }
  typecheck: { cmd: "mypy src" }
  unit:      { cmd: "pytest -q" }
  build:     { cmd: "pnpm -C web build" }
  contract_drift:
    spec: "openapi/openapi.yaml"
    gen_cmd: "pnpm -C web gen:api"
    check_cmd: "git diff --exit-code web/src/api"
    fail_hint: "pnpm -C web gen:api, then commit web/src/api"
  e2e:
    cmd: "pnpm -C web test:e2e"
    services: [api, db]
frontend:
  journeys_dir: ".hermes/journeys"
  axe: true
db_guard: { pattern: "test|ci" }
supply_chain: { pnpm_minimumReleaseAge: 4320 }
ci:
  provider: github-actions
  required_checks: [g0-laziness, secrets, db-guard, pr-checklist, lint, typecheck, unit, build, contract-drift, e2e]
  contract: janne022/skafferi
"""

DOTNET_EXAMPLE = """\
version: 1
stacks: [dotnet]
gates:
  lint:      { cmd: "dotnet format --verify-no-changes" }
  typecheck: { cmd: "dotnet build -c Release --no-restore -warnaserror" }
  unit:      { cmd: "dotnet test -c Release --no-build" }
  build:     { cmd: "dotnet publish -c Release --no-restore" }
  contract_drift:
    spec: "openapi/openapi.yaml"
    gen_cmd: "nswag run nswag.json"
    check_cmd: "git diff --exit-code src/GeneratedClients"
"""


def write_manifest(tmp_path, text):
    d = tmp_path / ".hermes"
    d.mkdir(exist_ok=True)
    p = d / "pipeline.yaml"
    p.write_text(text)
    return p


class TestSchemaExamples:
    def test_fastapi_react_example_parses_clean(self, tmp_path):
        """The C2-adapted example declares e2e services -> needs the compose
        file at repo root (validator rule); scaffold it like the example repo
        would have it."""
        (tmp_path / "docker-compose.yml").write_text("services: {}\n")
        p = write_manifest(tmp_path, FASTAPI_REACT_EXAMPLE)
        m = load_validate(p)
        assert m.owner == "janne022" and m.name == "skafferi"
        assert m.stacks == ["python", "node"]
        assert m.ci_contract == "janne022/skafferi"
        plan = {g["name"]: g for g in plan_gates(m)}
        cd = plan["contract-drift"]
        assert cd["cmd"] == "pnpm -C web gen:api"
        assert cd["check_cmd"] == "git diff --exit-code web/src/api"
        assert plan["e2e"]["services"] == ["api", "db"]

    def test_dotnet_example_parses_clean(self, tmp_path):
        p = write_manifest(tmp_path, DOTNET_EXAMPLE)
        m = load_validate(p)
        assert m.stacks == ["dotnet"]
        plan = {g["name"]: g for g in plan_gates(m)}
        assert plan["lint"]["cmd"] == "dotnet format --verify-no-changes"
        cd = plan["contract-drift"]
        assert cd["cmd"] == "nswag run nswag.json"
        assert cd["check_cmd"] == "git diff --exit-code src/GeneratedClients"

    def test_minimal_version_1_parses_with_defaults(self, tmp_path):
        p = write_manifest(tmp_path, "version: 1\n")
        m = load_validate(p)
        assert m.version == 1
        assert m.stacks == []
        assert m.db_guard_pattern == r"(?:^|[_\-.])(?:test|ci)(?:$|[_\-.])"
        assert m.pnpm_minimum_release_age == 4320
        # day-one plan: generic gates only
        plan = plan_gates(m)
        assert all(g["kind"] == "generic" for g in plan)

    def test_missing_manifest_yields_defaults(self, tmp_path):
        m = load_validate(tmp_path / ".hermes" / "pipeline.yaml")
        assert m.version == 1
        assert m.gates == {}
        assert m.ci_provider == "github-actions"

    def test_unknown_gates_key_is_config_error(self, tmp_path):
        p = write_manifest(tmp_path, 'version: 1\ngates:\n  lints: { cmd: "x" }\n')
        with pytest.raises(ManifestError) as ei:
            load_validate(p)
        assert any("lints" in e and "unknown gate" in e for e in ei.value.errors)
