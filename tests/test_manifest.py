"""Manifest parser: load_validate (binding schema: t_0b7d66f8 comment 7)."""

import pytest

from hermes_pipeline.manifest import (
    ContractDriftSpec,
    E2ESpec,
    GateSpec,
    ManifestError,
    load_validate,
)


def write(repo, rel, text):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


class TestLoadValidateBasics:
    def test_missing_manifest_yields_implicit_v1_defaults(self, tmp_path):
        m = load_validate(tmp_path / ".hermes" / "pipeline.yaml")
        assert m.version == 1
        assert m.stacks == []
        assert m.gates == {}

    def test_minimal_version_1_parses(self, tmp_path):
        p = write(tmp_path, ".hermes/pipeline.yaml", "version: 1\n")
        m = load_validate(p)
        assert m.version == 1
        assert m.warnings == []

    def test_unknown_major_version_is_config_error(self, tmp_path):
        p = write(tmp_path, ".hermes/pipeline.yaml", "version: 2\n")
        with pytest.raises(ManifestError) as ei:
            load_validate(p)
        assert ei.value.errors

    def test_non_int_version_is_config_error(self, tmp_path):
        p = write(tmp_path, ".hermes/pipeline.yaml", "version: one\n")
        with pytest.raises(ManifestError):
            load_validate(p)


class TestGatesValidation:
    def test_unknown_gate_key_is_config_error(self, tmp_path):
        p = write(
            tmp_path,
            ".hermes/pipeline.yaml",
            "version: 1\ngates:\n  lints: { cmd: \"ruff check .\" }\n",
        )
        with pytest.raises(ManifestError) as ei:
            load_validate(p)
        assert any("lints" in e for e in ei.value.errors)

    def test_gate_cmd_required_non_empty(self, tmp_path):
        p = write(
            tmp_path,
            ".hermes/pipeline.yaml",
            "version: 1\ngates:\n  unit: { cmd: \"\" }\n",
        )
        with pytest.raises(ManifestError) as ei:
            load_validate(p)
        assert any("unit" in e and "cmd" in e for e in ei.value.errors)

    def test_gatespec_defaults_applied(self, tmp_path):
        p = write(
            tmp_path,
            ".hermes/pipeline.yaml",
            "version: 1\ngates:\n  lint: { cmd: \"ruff check .\" }\n",
        )
        m = load_validate(p)
        gs = m.gates["lint"]
        assert isinstance(gs, GateSpec)
        assert gs.workdir == "." and gs.timeout_minutes == 15 and gs.env == {}

    def test_contract_drift_required_fields(self, tmp_path):
        p = write(
            tmp_path,
            ".hermes/pipeline.yaml",
            "version: 1\ngates:\n  contract_drift: { spec: \"o.yaml\", gen_cmd: \"gen\" }\n",
        )
        with pytest.raises(ManifestError) as ei:
            load_validate(p)
        assert any("check_cmd" in e for e in ei.value.errors)

    def test_contract_drift_defaults(self, tmp_path):
        p = write(
            tmp_path,
            ".hermes/pipeline.yaml",
            "version: 1\ngates:\n  contract_drift: { spec: \"o.yaml\", gen_cmd: \"gen\", check_cmd: \"git diff --exit-code src/gen\" }\n",
        )
        m = load_validate(p)
        cd = m.gates["contract_drift"]
        assert isinstance(cd, ContractDriftSpec)
        assert cd.fail_hint is None

    def test_e2e_defaults_and_missing_compose_rule(self, tmp_path):
        write(tmp_path, "docker-compose.yml", "services: {}\n")
        p = write(
            tmp_path,
            ".hermes/pipeline.yaml",
            "version: 1\ngates:\n  e2e: { cmd: \"pnpm test:e2e\", services: [api] }\n",
        )
        m = load_validate(p)
        e = m.gates["e2e"]
        assert isinstance(e, E2ESpec)
        assert e.compose_file == "docker-compose.yml" and e.journeys_precheck is True

    def test_e2e_job_shape_keys_reach_the_plan(self, tmp_path):
        from hermes_pipeline.manifest import plan_gates

        p = write(
            tmp_path,
            ".hermes/pipeline.yaml",
            "version: 1\ngates:\n  e2e:\n    cmd: x\n    timeout_minutes: 30\n"
            "    setup: node\n    runs_on: [self-hosted, Linux]\n",
        )
        m = load_validate(p)
        e = m.gates["e2e"]
        assert (e.timeout_minutes, e.setup, e.runs_on) == (30, "node", ["self-hosted", "Linux"])
        entry = next(g for g in plan_gates(m) if g["name"] == "e2e")
        assert (entry["timeout_minutes"], entry["setup"], entry["runs_on"]) == (
            30, "node", ["self-hosted", "Linux"],
        )

    @pytest.mark.parametrize(
        "body, needle",
        [
            ("timeout_minutes: soon", "gates.e2e.timeout_minutes"),
            ("setup: ruby", "gates.e2e.setup"),
            ("runs_on: []", "gates.e2e.runs_on"),
        ],
    )
    def test_e2e_bad_job_shape_keys_are_config_errors(self, tmp_path, body, needle):
        p = write(
            tmp_path,
            ".hermes/pipeline.yaml",
            f"version: 1\ngates:\n  e2e:\n    cmd: x\n    {body}\n",
        )
        with pytest.raises(ManifestError) as ei:
            load_validate(p)
        assert any(needle in e for e in ei.value.errors)

    def test_e2e_services_without_compose_file_is_config_error(self, tmp_path):
        p = write(
            tmp_path,
            ".hermes/pipeline.yaml",
            "version: 1\ngates:\n  e2e: { cmd: \"x\", services: [api, db] }\n",
        )
        with pytest.raises(ManifestError) as ei:
            load_validate(p)
        assert any("compose" in e for e in ei.value.errors)

    def test_gates_not_a_map_is_config_error(self, tmp_path):
        p = write(tmp_path, ".hermes/pipeline.yaml", "version: 1\ngates: [lint]\n")
        with pytest.raises(ManifestError):
            load_validate(p)
