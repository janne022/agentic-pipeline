"""Generated CI checks the decision records (#335 item 6).

The step sits in the `decision-citation` job. The tests run the command the
step carries, against the vendored copy a target repository would run.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from agentic_pipeline.citemplate import generate_workflow
from agentic_pipeline.decisions import index_text, write_record
from agentic_pipeline.init import VENDORED_MODULES, vendor_pipeline
from agentic_pipeline.manifest import load_validate

REPO = Path(__file__).resolve().parents[1]
STEP = "Check decision records"
SELF_HOSTED = "ci: { runs_on: [self-hosted, Linux] }\n"
RELEASE = ("gate_source:\n  mode: release\n  version: \"1.2.3\"\n"
           f"  sha256: \"{'a' * 64}\"\n")


def _record(root: Path, key: str = "one-thing") -> Path:
    return write_record(
        root, key, status="proposed", decided_by="owner", decided_at="2026-01-02",
        scope="*", decision="Do it.", why="Because.", rejected_because="Nothing.",
        revisit_when="Never.",
    )


def _index(root: Path) -> None:
    index = root / ".apipe" / "decisions.json"
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_text(index_text(root), encoding="utf-8")


def _jobs(root: Path, extra: str = "") -> dict:
    manifest = root / ".apipe" / "pipeline.yaml"
    manifest.parent.mkdir(parents=True, exist_ok=True)
    manifest.write_text("version: 1\nstacks: [python]\n" + extra, encoding="utf-8")
    return yaml.safe_load(generate_workflow(load_validate(manifest), root))["jobs"]


def _decision_steps(jobs: dict) -> list[tuple[str, dict]]:
    return [(name, step) for name, job in jobs.items() for step in job["steps"]
            if step.get("name") == STEP]


class TestTemplate:
    @pytest.mark.parametrize("extra", ["", SELF_HOSTED])
    def test_without_records_there_is_no_step(self, tmp_path, extra):
        assert _decision_steps(_jobs(tmp_path, extra)) == []

    def test_a_note_without_frontmatter_is_not_a_record(self, tmp_path):
        note = tmp_path / "docs" / "decisions" / "notes.md"
        note.parent.mkdir(parents=True)
        note.write_text("# just a note\n", encoding="utf-8")
        assert _decision_steps(_jobs(tmp_path)) == []

    def test_hosted_runner_runs_the_vendored_check(self, tmp_path):
        _record(tmp_path)
        [(job, step)] = _decision_steps(_jobs(tmp_path))
        assert job == "decision-citation"
        assert step["run"] == "python -B .apipe/pipeline/decisionscheck.py"

    def test_self_hosted_runner_runs_the_vendored_check_through_uv(self, tmp_path):
        _record(tmp_path)
        [(job, step)] = _decision_steps(_jobs(tmp_path, SELF_HOSTED))
        assert job == "decision-citation"
        assert step["run"] == (
            "uv run --no-project --python 3.12 --with pyyaml==6.0.3 "
            "python -B .apipe/pipeline/decisionscheck.py")

    def test_release_mode_runs_the_pinned_wheel(self, tmp_path):
        _record(tmp_path)
        [(job, step)] = _decision_steps(_jobs(tmp_path, RELEASE))
        assert job == "decision-citation"
        assert step["run"] == (
            'uvx --from "$APIPE_GATE_WHEEL" --python 3.12 apipe decisions check')
        assert step["env"] == {"APIPE_GATE_WHEEL": "${{ steps.gatewheel.outputs.wheel }}"}

    def test_a_malformed_record_alone_still_gets_the_step(self, tmp_path):
        bad = tmp_path / "docs" / "decisions" / "bad.md"
        bad.parent.mkdir(parents=True)
        bad.write_text("---\nkey: bad\n---\n", encoding="utf-8")
        assert len(_decision_steps(_jobs(tmp_path))) == 1

    def test_step_precedes_the_cancel_on_failure_step(self, tmp_path):
        _record(tmp_path)
        jobs = _jobs(tmp_path, SELF_HOSTED.replace(
            "[self-hosted, Linux] }",
            "[self-hosted, Linux], cancel_run_on_failure: [decision-citation] }"))
        names = [s.get("name") for s in jobs["decision-citation"]["steps"]]
        assert names.index(STEP) < names.index("Cancel this run (gate failed)")


class TestCommand:
    """The step's own command, run where the workflow runs it: the repo root."""

    def _run(self, root: Path) -> subprocess.CompletedProcess:
        [(_, step)] = _decision_steps(_jobs(root))
        argv = step["run"].split()
        assert argv[0] == "python"
        return subprocess.run(
            [sys.executable, *argv[1:]], cwd=root, capture_output=True,
            text=True, encoding="utf-8", timeout=120,
        )

    @pytest.fixture
    def target(self, tmp_path):
        vendor_pipeline(tmp_path)
        _record(tmp_path)
        _index(tmp_path)
        return tmp_path

    def test_passes_on_a_current_index(self, target):
        proc = self._run(target)
        assert proc.returncode == 0, proc.stdout + proc.stderr

    def test_fails_on_a_stale_index(self, target):
        _record(target, "second-thing")
        proc = self._run(target)
        assert proc.returncode == 1
        assert "index drift" in proc.stderr

    def test_fails_on_a_missing_index(self, target):
        (target / ".apipe" / "decisions.json").unlink()
        proc = self._run(target)
        assert proc.returncode == 1
        assert "index drift" in proc.stderr

    def test_fails_on_an_invalid_record_even_with_a_matching_index(self, target):
        bad = target / "docs" / "decisions" / "bad.md"
        bad.write_text("---\nkey: bad\nstatus: nope\n---\n", encoding="utf-8")
        _index(target)
        proc = self._run(target)
        assert proc.returncode == 1
        assert "docs/decisions/bad.md" in proc.stderr
        assert "index drift" not in proc.stderr

    def test_an_old_vendored_copy_fails_instead_of_passing(self, target):
        (target / ".apipe" / "pipeline" / "decisionscheck.py").unlink()
        assert self._run(target).returncode != 0

    def test_module_is_vendored(self):
        assert "decisionscheck.py" in VENDORED_MODULES

    def test_passes_on_this_repository(self):
        [(_, step)] = _decision_steps(
            yaml.safe_load((REPO / ".github" / "workflows" / "pipeline.yml")
                           .read_text(encoding="utf-8"))["jobs"])
        assert step["run"].endswith("python -B .apipe/pipeline/decisionscheck.py")
        proc = subprocess.run(
            [sys.executable, "-B", ".apipe/pipeline/decisionscheck.py"], cwd=REPO,
            capture_output=True, text=True, encoding="utf-8", timeout=120,
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
