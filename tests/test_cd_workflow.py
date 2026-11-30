"""CD workflow (dev builds on GHCR) structure."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"
CD = WORKFLOWS / "cd.yml"


def _load(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def cd() -> dict:
    return _load(CD)


@pytest.fixture(scope="module")
def pipeline() -> dict:
    return _load(WORKFLOWS / "pipeline.yml")


def _job(cd: dict) -> dict:
    assert len(cd["jobs"]) == 1
    return next(iter(cd["jobs"].values()))


def _steps(cd: dict) -> list[dict]:
    return _job(cd)["steps"]


def _uses(doc: dict) -> dict[str, str]:
    out = {}
    for job in doc["jobs"].values():
        for step in job.get("steps", []):
            if "uses" in step:
                name, _, ref = step["uses"].partition("@")
                out[name] = ref
    return out


def _runs(cd: dict) -> str:
    return "\n".join(s.get("run", "") for s in _steps(cd))


def test_header_says_hand_maintained():
    head = CD.read_text(encoding="utf-8").splitlines()[0]
    assert "Hand-maintained" in head and "NOT generated" in head


def test_trigger_is_workflow_run_on_pipeline(cd, pipeline):
    on = cd.get("on", cd.get(True))
    assert list(on) == ["workflow_run"]
    wr = on["workflow_run"]
    assert wr["workflows"] == [pipeline["name"]]
    assert wr["types"] == ["completed"]
    assert wr["branches"] == ["main"]


def test_job_condition_has_three_guards(cd):
    cond = _job(cd)["if"]
    assert "github.event.workflow_run.conclusion == 'success'" in cond
    assert "github.event.workflow_run.event == 'push'" in cond
    assert "github.event.workflow_run.head_repository.full_name == github.repository" in cond


def test_permissions_and_concurrency(cd):
    assert cd["permissions"] == {"contents": "read"}
    assert _job(cd)["permissions"] == {"contents": "read", "packages": "write"}
    assert cd["concurrency"] == {"group": "cd-ghcr", "cancel-in-progress": False}


def test_runner_labels_match_release_without_heavy(cd):
    release = _load(WORKFLOWS / "release.yml")
    labels = _job(cd)["runs-on"]
    assert labels == release["jobs"]["release"]["runs-on"]
    assert labels == ["self-hosted", "Linux", "X64", "agentic-pipeline"]
    assert "hermes-heavy" not in labels


def test_no_expression_in_run_blocks(cd):
    for step in _steps(cd):
        assert "${{" not in step.get("run", ""), step.get("name")


def test_action_refs_equal_pipeline(cd, pipeline):
    used, ref = _uses(cd), _uses(pipeline)
    assert used.keys() == {"actions/checkout", "astral-sh/setup-uv", "oras-project/setup-oras"}
    for name in ("actions/checkout", "astral-sh/setup-uv"):
        assert used[name] == ref[name]
    setup = next(s for s in _steps(cd) if s.get("uses", "").startswith("astral-sh/setup-uv"))
    pipe_setup = next(
        s for j in pipeline["jobs"].values() for s in j["steps"]
        if s.get("uses", "").startswith("astral-sh/setup-uv")
    )
    assert setup["with"]["version"] == pipe_setup["with"]["version"]


def test_setup_oras_is_pinned_exactly(cd):
    step = next(s for s in _steps(cd) if s.get("uses", "").startswith("oras-project/setup-oras"))
    assert re.fullmatch(r"v\d+\.\d+\.\d+", step["uses"].partition("@")[2])
    assert re.fullmatch(r"\d+\.\d+\.\d+", str(step["with"]["version"]))


def test_checkout_uses_workflow_run_head_sha(cd):
    step = _steps(cd)[0]
    assert step["uses"].startswith("actions/checkout@")
    assert step["with"]["ref"] == "${{ github.event.workflow_run.head_sha }}"
    assert step["with"]["fetch-depth"] == 0


def test_push_uses_registry_config_and_cleanup_always(cd):
    runs = _runs(cd)
    assert "oras push" in runs and "--registry-config" in runs
    assert "--password-stdin" in runs
    last = _steps(cd)[-1]
    assert last["if"] == "always()"
    assert "rm -rf" in last["run"] and "oras-auth" in last["run"]


def test_edge_is_guarded_by_origin_main_comparison(cd):
    step = next(s for s in _steps(cd) if "edge" in s.get("run", ""))
    run = step["run"]
    assert "git fetch origin main" in run
    assert 'git rev-parse origin/main' in run
    assert run.index("rev-parse origin/main") < run.rindex("oras tag")


def test_dev_version_and_smoke_test_exist(cd):
    runs = _runs(cd)
    assert ".dev" in runs and "rev-list --count HEAD" in runs
    assert "uv version" in runs
    assert 'apipe" --help' in runs and "import agentic_pipeline" in runs
    assert "SHA256SUMS" in runs and "sha256sum -c" in runs
    assert "oras pull" in runs


def test_never_releases_or_tags(cd):
    text = CD.read_text(encoding="utf-8")
    for forbidden in ("gh release", "git tag", "refs/tags"):
        assert forbidden not in text


def test_docs_section():
    doc = (ROOT / "docs" / "release.md").read_text(encoding="utf-8")
    assert "## Dev builds on GHCR" in doc
    section = doc.split("## Dev builds on GHCR", 1)[1]
    assert "edge" in section and "oras pull" in section


def _push_step(cd: dict) -> dict:
    return next(s for s in _steps(cd) if s.get("name") == "Push the artifact")


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_push_step_passes_real_file_names_to_oras(cd, tmp_path):
    """A '*.whl:<type>' word is not a glob match, so bash would pass it literally."""
    dist = tmp_path / "dist"
    dist.mkdir()
    for name in ("agentic_pipeline-0.1.0.dev7-py3-none-any.whl",
                 "agentic_pipeline-0.1.0.dev7.tar.gz", "SHA256SUMS"):
        (dist / name).write_text("x")
    stub = tmp_path / "bin"
    stub.mkdir()
    log = tmp_path / "oras.args"
    (stub / "oras").write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{log.as_posix()}"\n')
    (stub / "oras").chmod(0o755)
    env = {
        "PATH": f"{stub}{os.pathsep}{os.environ.get('PATH', '')}",
        "RUNNER_TEMP": str(tmp_path),
        "OCI_REF": "ghcr.io/o/r/agentic-pipeline",
        "HEAD_SHA": "a" * 40,
        "DEV_VERSION": "0.1.0.dev7",
        "REPOSITORY": "o/r",
        "SERVER_URL": "https://github.com",
    }
    subprocess.run(["bash", "-c", _push_step(cd)["run"]], cwd=tmp_path, env=env, check=True)
    args = log.read_text().splitlines()
    assert "agentic_pipeline-0.1.0.dev7-py3-none-any.whl:application/vnd.agentic-pipeline.wheel.v1" in args
    assert "agentic_pipeline-0.1.0.dev7.tar.gz:application/vnd.agentic-pipeline.sdist.v1" in args
    assert "SHA256SUMS:text/plain" in args
    assert not any("*" in a for a in args)


def test_push_step_refuses_a_missing_wheel(cd, tmp_path):
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist" / "agentic_pipeline-0.1.0.dev7.tar.gz").write_text("x")
    env = {"PATH": os.environ.get("PATH", ""), "RUNNER_TEMP": str(tmp_path),
           "OCI_REF": "x", "HEAD_SHA": "a" * 40, "DEV_VERSION": "0.1.0.dev7"}
    res = subprocess.run(["bash", "-c", _push_step(cd)["run"]], cwd=tmp_path, env=env,
                         capture_output=True, text=True)
    assert res.returncode != 0
    assert "exactly one wheel" in res.stdout + res.stderr
