"""The release smoke script runs a locally built wheel's gate entry (#429)."""
from __future__ import annotations

import os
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


def _run_with_stub_uvx(tmp_path, planted_body):
    """Run the script with a stub `uvx`: exit 0 on the clean run, then `planted_body`."""
    stub_dir = tmp_path / "bin"
    stub_dir.mkdir()
    count = tmp_path / "count"
    stub = stub_dir / "uvx"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        f'if [ ! -e "{count.as_posix()}" ]; then : > "{count.as_posix()}"; exit 0; fi\n'
        + planted_body,
        encoding="utf-8", newline="\n")
    stub.chmod(0o755)
    wheel = tmp_path / "x.whl"
    wheel.write_text("", encoding="utf-8")
    env = {**os.environ, "PATH": f"{stub_dir.as_posix()}{os.pathsep}{os.environ['PATH']}"}
    return subprocess.run(["bash", str(SCRIPT), str(wheel)], capture_output=True,
                          text=True, timeout=120, env=env)


@pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")
@pytest.mark.parametrize("body", [
    'echo "Traceback (most recent call last):" >&2\nexit 1\n',  # crash with the finding code
    'echo "usage: apipe gate" >&2\nexit 2\n',                    # usage error
])
def test_a_gate_crash_on_the_planted_run_fails_the_smoke(tmp_path, body):
    proc = _run_with_stub_uvx(tmp_path, body)
    assert proc.returncode != 0
    assert "crashed" in proc.stdout + proc.stderr
    assert "gate failed as expected" not in proc.stdout


@pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")
def test_a_reported_finding_on_the_planted_run_passes_the_smoke(tmp_path):
    proc = _run_with_stub_uvx(tmp_path, 'echo "FAIL: secrets"\necho "  leak.txt: aws key"\nexit 1\n')
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "planted finding: gate failed as expected" in proc.stdout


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
