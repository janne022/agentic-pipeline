"""The release smoke script runs a locally built wheel's gate entry (#429)."""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "smoke_gate_wheel.sh"


def test_release_workflow_runs_the_smoke_script_before_publishing():
    text = (ROOT / ".github" / "workflows" / "release.yml").read_text(encoding="utf-8")
    smoke = text.index("scripts/smoke_gate_wheel.sh")
    assert text.index("name: Build") < smoke < text.index("name: Publish the GitHub release")


@pytest.mark.skipif(not (shutil.which("uv") and shutil.which("bash")), reason="needs uv and bash")
def test_built_wheel_passes_clean_and_fails_planted(tmp_path):
    out = tmp_path / "dist"
    build = subprocess.run(["uv", "build", "--wheel", "--out-dir", str(out), str(ROOT)],
                           capture_output=True, text=True, timeout=300)
    assert build.returncode == 0, build.stderr
    wheel = next(out.glob("*.whl"))
    proc = subprocess.run(["bash", str(SCRIPT), str(wheel)],
                          capture_output=True, text=True, timeout=300)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "clean diff: gate passed" in proc.stdout
    assert "planted finding: gate failed as expected" in proc.stdout
