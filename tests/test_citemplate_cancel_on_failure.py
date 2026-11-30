"""`ci.cancel_run_on_failure`: a failed gate job cancels the rest of the run.

`unit` and `unit-graph` run in parallel. When `unit` fails, the PR is red
whatever `unit-graph` says, so the 25-minute graph job only holds a heavy
runner. GitHub cannot cancel one sibling job, so the failed job cancels the
whole run through the REST API. Its own failure is already recorded.
"""

from pathlib import Path

import pytest
import yaml

from agentic_pipeline.citemplate import generate_workflow
from agentic_pipeline.manifest import ManifestError, load_validate

REPO_ROOT = Path(__file__).resolve().parents[1]
CANCEL_API = "actions/runs/$GITHUB_RUN_ID/cancel"


def _write(tmp_path, ci_extra=""):
    p = tmp_path / ".apipe" / "pipeline.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(
        "version: 1\nstacks: [python]\n"
        "gates:\n"
        "  unit: { cmd: pytest -q }\n"
        "  unit_graph: { cmd: pytest -q tests/test_graph_x.py }\n"
        "ci:\n  runs_on: ubuntu-latest\n" + ci_extra,
        encoding="utf-8",
    )
    return p


def _jobs(tmp_path, ci_extra=""):
    manifest = load_validate(_write(tmp_path, ci_extra))
    return yaml.safe_load(generate_workflow(manifest, tmp_path))["jobs"]


def _cancel_steps(job):
    return [s for s in job["steps"] if CANCEL_API in s.get("run", "")]


def test_listed_gate_cancels_the_run_when_it_fails(tmp_path):
    jobs = _jobs(tmp_path, "  cancel_run_on_failure: [unit]\n")
    steps = _cancel_steps(jobs["unit"])
    assert len(steps) == 1
    step = steps[0]
    assert jobs["unit"]["steps"][-1] is step, "the cancel step must run last"
    assert step["if"] == "failure()"
    assert step["env"]["GH_TOKEN"] == "${{ github.token }}"
    assert "-X POST" in step["run"]
    assert jobs["unit"]["permissions"] == {"contents": "read", "actions": "write"}


def test_unlisted_gates_are_unchanged(tmp_path):
    with_cancel = _jobs(tmp_path, "  cancel_run_on_failure: [unit]\n")
    without = _jobs(tmp_path / "plain")
    for name, job in with_cancel.items():
        if name == "unit":
            continue
        assert job == without[name], name
        assert not _cancel_steps(job)
        assert "permissions" not in job


def test_absent_key_emits_no_cancel_step(tmp_path):
    for job in _jobs(tmp_path).values():
        assert not _cancel_steps(job)
        assert "permissions" not in job


@pytest.mark.parametrize("value", ["unit", "[unit, '']", "[nope]", "[unit_graph]", "[1]"])
def test_invalid_values_fail_closed(tmp_path, value):
    with pytest.raises(ManifestError, match="ci.cancel_run_on_failure"):
        load_validate(_write(tmp_path, f"  cancel_run_on_failure: {value}\n"))


def test_this_repo_cancels_the_run_when_unit_fails():
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "pipeline.yml").read_text(encoding="utf-8")
    )
    jobs = workflow["jobs"]
    assert len(_cancel_steps(jobs["unit"])) == 1
    assert not _cancel_steps(jobs["unit-graph"])
