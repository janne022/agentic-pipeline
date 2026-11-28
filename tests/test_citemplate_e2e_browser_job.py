"""The repo's own `e2e` gate (#358): board browser tests as a CI job.

The job must install the pinned pnpm deps with a frozen lockfile, keep the
declared self-hosted runner labels and timeout, and carry no way to swallow a
failing browser test.
"""

from pathlib import Path

import yaml

from hermes_pipeline.citemplate import generate_workflow
from hermes_pipeline.manifest import load_validate

REPO = Path(__file__).resolve().parents[1]


def _e2e_job():
    wf = generate_workflow(load_validate(REPO / ".hermes" / "pipeline.yaml"), REPO)
    return yaml.safe_load(wf)["jobs"]["e2e"]


def test_e2e_job_installs_frozen_deps_before_running_browser_tests():
    steps = _e2e_job()["steps"]
    runs = [s.get("run", "") for s in steps]
    install = next(i for i, r in enumerate(runs) if r == "pnpm install --frozen-lockfile")
    test = next(i for i, r in enumerate(runs) if "tests/*.browser.test.cjs" in r)
    assert install < test
    assert "playwright install chromium" in runs[test]


def test_e2e_job_cannot_swallow_a_failing_browser_test():
    job = _e2e_job()
    assert "continue-on-error" not in job
    for step in job["steps"]:
        assert "continue-on-error" not in step
        assert "|| true" not in step.get("run", "")


def test_e2e_job_runs_on_the_shared_self_hosted_labels_not_heavy():
    job = _e2e_job()
    assert job["runs-on"] == ["self-hosted", "Linux", "X64", "hermes-pipeline"]
    assert job["timeout-minutes"] == 20
