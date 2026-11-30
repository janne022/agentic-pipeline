"""The repo can select a private runner without changing other generated workflows."""
import pytest
import yaml

from agentic_pipeline.citemplate import generate_workflow
from agentic_pipeline.manifest import ManifestError, load_validate


def test_configured_runner_is_used_only_by_its_manifest(tmp_path):
    manifest = tmp_path / "pipeline.yaml"
    manifest.write_text("version: 1\nstacks: [python]\nci:\n  runs_on: [self-hosted, Linux, X64, agentic-pipeline]\n")
    jobs = yaml.safe_load(generate_workflow(load_validate(manifest), repo_root=tmp_path))["jobs"]
    assert all(job["runs-on"] == ["self-hosted", "Linux", "X64", "agentic-pipeline"] for job in jobs.values())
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


GUARD = (
    "github.event_name != 'pull_request' || "
    "github.event.pull_request.head.repo.full_name == github.repository"
)


def _jobs(tmp_path, ci):
    manifest = tmp_path / "pipeline.yaml"
    manifest.write_text(f"version: 1\nstacks: [python]\nci:\n{ci}")
    return yaml.safe_load(generate_workflow(load_validate(manifest), repo_root=tmp_path))["jobs"]


@pytest.mark.parametrize("runs_on", ["[self-hosted, Linux]", "self-hosted"])
def test_self_hosted_jobs_get_fork_guard(tmp_path, runs_on):
    jobs = _jobs(tmp_path, f"  runs_on: {runs_on}\n")
    assert jobs
    for name, job in jobs.items():
        if name == "pr-checklist":
            assert job["if"] == f"({GUARD}) && (github.event_name == 'pull_request')"
        else:
            assert job["if"] == GUARD


def test_hosted_runner_has_no_fork_guard(tmp_path):
    jobs = _jobs(tmp_path, "  runs_on: ubuntu-latest\n")
    assert all(GUARD not in str(job.get("if", "")) for job in jobs.values())
    assert jobs["pr-checklist"]["if"] == "github.event_name == 'pull_request'"


def test_allow_fork_prs_opts_out(tmp_path):
    jobs = _jobs(tmp_path, "  runs_on: [self-hosted]\n  allow_fork_prs: true\n")
    assert all(GUARD not in str(job.get("if", "")) for job in jobs.values())


def test_allow_fork_prs_must_be_bool(tmp_path):
    manifest = tmp_path / "pipeline.yaml"
    manifest.write_text("version: 1\nci:\n  allow_fork_prs: 'yes'\n")
    with pytest.raises(ManifestError, match="ci.allow_fork_prs"):
        load_validate(manifest)


SHARED = ["self-hosted", "Linux", "X64", "agentic-pipeline"]
HEAVY = SHARED + ["hermes-heavy"]


def _gate_jobs(tmp_path, gate_runs_on, ci="[self-hosted, Linux, X64, agentic-pipeline]"):
    manifest = tmp_path / "pipeline.yaml"
    manifest.write_text(
        "version: 1\nstacks: [python]\n"
        f"gates:\n  unit: {{cmd: 'pytest', runs_on: {gate_runs_on}}}\n"
        f"ci:\n  runs_on: {ci}\n"
    )
    return yaml.safe_load(generate_workflow(load_validate(manifest), repo_root=tmp_path))["jobs"]


def test_gate_runs_on_list_applies_to_that_job_only(tmp_path):
    jobs = _gate_jobs(tmp_path, "[self-hosted, Linux, X64, agentic-pipeline, hermes-heavy]")
    assert jobs["unit"]["runs-on"] == HEAVY
    assert all(j["runs-on"] == SHARED for n, j in jobs.items() if n != "unit")
    assert "setup-python" not in str(jobs["unit"]["steps"])


def test_gate_runs_on_string_form(tmp_path):
    jobs = _gate_jobs(tmp_path, "my-label")
    assert jobs["unit"]["runs-on"] == "my-label"
    assert all(j["runs-on"] == SHARED for n, j in jobs.items() if n != "unit")


def test_gate_self_hosted_override_on_hosted_default_uses_self_hosted_steps(tmp_path):
    jobs = _gate_jobs(tmp_path, "[self-hosted, hermes-heavy]", ci="ubuntu-latest")
    assert jobs["unit"]["runs-on"] == ["self-hosted", "hermes-heavy"]
    assert "setup-python" not in str(jobs["unit"]["steps"])
    assert jobs["secrets"]["runs-on"] == "ubuntu-latest"
    assert "setup-python" in str(jobs["secrets"]["steps"])


def test_fork_guard_on_overridden_job_only_when_override_is_self_hosted(tmp_path):
    jobs = _gate_jobs(tmp_path, "[self-hosted, hermes-heavy]", ci="ubuntu-latest")
    assert jobs["unit"]["if"] == GUARD
    assert all(GUARD not in str(j.get("if", "")) for n, j in jobs.items() if n != "unit")
    jobs = _gate_jobs(tmp_path, "[self-hosted, hermes-heavy]")
    assert all(j["if"] in (GUARD, f"({GUARD}) && (github.event_name == 'pull_request')")
               for j in jobs.values())


def test_hosted_override_on_self_hosted_default_drops_guard_for_that_job(tmp_path):
    jobs = _gate_jobs(tmp_path, "ubuntu-latest")
    assert "if" not in jobs["unit"]
    assert jobs["secrets"]["if"] == GUARD


def test_fork_guard_on_overridden_job_only_when_override_is_self_hosted(tmp_path):
    jobs = _gate_jobs(tmp_path, "[self-hosted, hermes-heavy]", ci="ubuntu-latest")
    assert jobs["unit"]["if"] == GUARD
    assert all(GUARD not in str(j.get("if", "")) for n, j in jobs.items() if n != "unit")
    jobs = _gate_jobs(tmp_path, "[self-hosted, hermes-heavy]")
    assert all(j["if"] in (GUARD, f"({GUARD}) && (github.event_name == 'pull_request')")
               for j in jobs.values())


def test_hosted_override_on_self_hosted_default_drops_guard_for_that_job(tmp_path):
    jobs = _gate_jobs(tmp_path, "ubuntu-latest")
    assert "if" not in jobs["unit"]
    assert jobs["secrets"]["if"] == GUARD


def test_no_override_leaves_output_unchanged(tmp_path):
    manifest = tmp_path / "pipeline.yaml"
    manifest.write_text("version: 1\nstacks: [python]\ngates:\n  unit: {cmd: pytest}\n")
    jobs = yaml.safe_load(generate_workflow(load_validate(manifest), repo_root=tmp_path))["jobs"]
    assert all(j["runs-on"] == "ubuntu-latest" for j in jobs.values())


@pytest.mark.parametrize("value", ["[]", "[self-hosted, '']", "12", "''"])
def test_invalid_gate_runs_on_fails_closed(tmp_path, value):
    manifest = tmp_path / "pipeline.yaml"
    manifest.write_text(f"version: 1\ngates:\n  unit: {{cmd: pytest, runs_on: {value}}}\n")
    with pytest.raises(ManifestError, match="gates.unit.runs_on"):
        load_validate(manifest)
