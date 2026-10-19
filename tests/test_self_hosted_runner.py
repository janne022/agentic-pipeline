"""The repo can select a private runner without changing other generated workflows."""
import pytest
import yaml

from hermes_pipeline.citemplate import generate_workflow
from hermes_pipeline.manifest import ManifestError, load_validate


def test_configured_runner_is_used_only_by_its_manifest(tmp_path):
    manifest = tmp_path / "pipeline.yaml"
    manifest.write_text("version: 1\nstacks: [python]\nci:\n  runs_on: [self-hosted, Linux, X64, hermes-pipeline]\n")
    jobs = yaml.safe_load(generate_workflow(load_validate(manifest), repo_root=tmp_path))["jobs"]
    assert all(job["runs-on"] == ["self-hosted", "Linux", "X64", "hermes-pipeline"] for job in jobs.values())
    assert "pipx install uv" not in generate_workflow(load_validate(manifest), repo_root=tmp_path)
    assert all("setup-python" not in str(job["steps"]) for job in jobs.values())
    assert all("uv run --no-project --python 3.12 --with pyyaml==6.0.3" in str(jobs[name]["steps"])
               for name in ("g0-laziness", "secrets", "db-guard", "pr-checklist", "supply-chain", "decision-citation"))
    manifest.write_text("version: 1\nstacks: [python]\n")
    jobs = yaml.safe_load(generate_workflow(load_validate(manifest), repo_root=tmp_path))["jobs"]
    assert all(job["runs-on"] == "ubuntu-latest" for job in jobs.values())


@pytest.mark.parametrize("value", ["[]", "[self-hosted, '']", "12"])
def test_invalid_runner_labels_fail_closed(tmp_path, value):
    manifest = tmp_path / "pipeline.yaml"
    manifest.write_text(f"version: 1\nci:\n  runs_on: {value}\n")
    with pytest.raises(ManifestError, match="ci.runs_on"):
        load_validate(manifest)
