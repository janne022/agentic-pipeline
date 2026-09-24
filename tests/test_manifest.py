"""Manifest parser: load_validate (binding schema: t_0b7d66f8 comment 7)."""

import pytest

from hermes_pipeline.manifest import ManifestError, load_validate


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
