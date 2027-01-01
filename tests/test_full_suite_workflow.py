"""#829: ``.github/workflows/full-suite.yml`` runs the two halves of the suite on one named head."""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
PATH = ROOT / ".github" / "workflows" / "full-suite.yml"
GATES = {"full-suite": "unit", "full-suite-graph": "unit_graph"}


def _workflow() -> dict:
    return yaml.safe_load(PATH.read_text(encoding="utf-8"))


def _manifest() -> dict:
    return yaml.safe_load((ROOT / ".apipe" / "pipeline.yaml").read_text(encoding="utf-8"))


def test_it_runs_only_when_dispatched_with_a_head():
    on = _workflow()["on"]
    assert list(on) == ["workflow_dispatch"]
    assert on["workflow_dispatch"]["inputs"] == {
        "head_sha": {"description": on["workflow_dispatch"]["inputs"]["head_sha"]["description"],
                     "required": True, "type": "string"}}


def test_it_may_only_read_and_holds_no_secret():
    workflow = _workflow()
    assert workflow["permissions"] == {"contents": "read"}
    assert not any("permissions" in job for job in workflow["jobs"].values())
    text = PATH.read_text(encoding="utf-8")
    assert "secrets" not in text and "github.token" not in text


def test_the_input_is_never_expanded_into_a_script():
    for job in _workflow()["jobs"].values():
        for step in job["steps"]:
            assert "${{" not in step.get("run", ""), step


@pytest.mark.parametrize("name", GATES)
def test_the_first_step_fails_on_another_head(name):
    step = _workflow()["jobs"][name]["steps"][0]
    assert step["env"] == {"HEAD_SHA": "${{ inputs.head_sha }}", "RUN_SHA": "${{ github.sha }}"}
    assert "if" not in step and "continue-on-error" not in step
    bash = shutil.which("bash")
    if bash is None:
        pytest.skip("no bash")

    def run(head: str) -> int:
        env = {**os.environ, "HEAD_SHA": head, "RUN_SHA": "a" * 40}
        return subprocess.run([bash, "-eo", "pipefail", "-c", step["run"]], env=env, check=False,
                              capture_output=True).returncode

    assert run("a" * 40) == 0
    for wrong in ("b" * 40, "", "a" * 12, "$RUN_SHA", "*"):
        assert run(wrong) != 0, wrong


@pytest.mark.parametrize("name", GATES)
def test_each_job_runs_the_command_of_its_gate_on_its_runners(name):
    gate = _manifest()["gates"][GATES[name]]
    job = _workflow()["jobs"][name]
    assert job["name"] == name and job["runs-on"] == gate["runs_on"]
    assert job["timeout-minutes"] == gate["timeout_minutes"]
    assert job["env"] == {"UV_PYTHON": "3.12", "APIPE_TESTS_FULL": "1"}
    assert [s["run"] for s in job["steps"][1:] if "run" in s] == [gate["cmd"]]
    assert not any("if" in s or "continue-on-error" in s for s in job["steps"])
    assert "if" not in job and "continue-on-error" not in job and "needs" not in job


def test_the_tools_are_pinned_as_in_the_pipeline():
    pipeline = yaml.safe_load((ROOT / ".github" / "workflows" / "pipeline.yml").read_text(encoding="utf-8"))
    theirs = [{k: s[k] for k in ("uses", "with") if k in s} for s in pipeline["jobs"]["unit"]["steps"] if "uses" in s]
    for job in _workflow()["jobs"].values():
        assert [s for s in job["steps"] if "uses" in s] == theirs


def test_no_job_is_named_like_a_required_context():
    workflow = _workflow()
    required = {"unit", "pr-checklist", "decision-citation", *_manifest()["gates"], "unit-graph",
                *(_manifest()["ci"].get("required_checks") or [])}
    assert set(workflow["jobs"]) == set(GATES) and not set(GATES) & required
    assert workflow["name"] != "pipeline"
