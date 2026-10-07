"""Manifest: ci / db_guard / supply_chain / frontend sections (t_0b7d66f8 c7)."""

import pytest

from hermes_pipeline.manifest import ManifestError, load_validate


def write(repo, rel, text):
    p = repo / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


class TestCiSection:
    def test_ci_defaults(self, tmp_path):
        p = write(tmp_path, ".hermes/pipeline.yaml", "version: 1\n")
        m = load_validate(p)
        assert m.ci_provider == "github-actions"
        assert m.ci_contract is None

    def test_unknown_provider_is_config_error(self, tmp_path):
        p = write(
            tmp_path,
            ".hermes/pipeline.yaml",
            "version: 1\nci: { provider: gitlab }\n",
        )
        with pytest.raises(ManifestError):
            load_validate(p)

    def test_bad_contract_regex_is_config_error(self, tmp_path):
        p = write(
            tmp_path,
            ".hermes/pipeline.yaml",
            'version: 1\nci: { contract: "no-slash" }\n',
        )
        with pytest.raises(ManifestError):
            load_validate(p)

    def test_unknown_required_check_is_config_error(self, tmp_path):
        p = write(
            tmp_path,
            ".hermes/pipeline.yaml",
            'version: 1\nci: { required_checks: ["secrets-scan"] }\n',
        )
        with pytest.raises(ManifestError) as ei:
            load_validate(p)
        assert any("secrets-scan" in e for e in ei.value.errors)

    def test_required_checks_accept_declared_and_generic_names(self, tmp_path):
        text = (
            "version: 1\n"
            "gates:\n  unit: { cmd: \"pytest -q\" }\n"
            'ci: { required_checks: ["g0-laziness", "secrets", "unit", "e2e"] }\n'
        )
        p = write(tmp_path, ".hermes/pipeline.yaml", text)
        m = load_validate(p)
        assert m.ci_required_checks == ["g0-laziness", "secrets", "unit", "e2e"]


class TestOtherSections:
    def test_db_guard_default_pattern(self, tmp_path):
        p = write(tmp_path, ".hermes/pipeline.yaml", "version: 1\n")
        m = load_validate(p)
        assert m.db_guard_pattern == r"(?:^|[_\-.])(?:test|ci)(?:$|[_\-.])"

    def test_supply_chain_default(self, tmp_path):
        p = write(tmp_path, ".hermes/pipeline.yaml", "version: 1\n")
        m = load_validate(p)
        assert m.pnpm_minimum_release_age == 4320

    def test_frontend_defaults(self, tmp_path):
        p = write(tmp_path, ".hermes/pipeline.yaml", "version: 1\n")
        m = load_validate(p)
        assert m.journeys_dir == ".hermes/journeys"
        assert m.axe is False  # no node stack declared

    def test_axe_defaults_true_with_node_stack(self, tmp_path):
        p = write(
            tmp_path, ".hermes/pipeline.yaml", "version: 1\nstacks: [node]\n"
        )
        m = load_validate(p)
        assert m.axe is True

    def test_invalid_db_guard_regex_is_config_error(self, tmp_path):
        p = write(
            tmp_path,
            ".hermes/pipeline.yaml",
            'version: 1\ndb_guard: { pattern: "((" }\n',
        )
        with pytest.raises(ManifestError):
            load_validate(p)
