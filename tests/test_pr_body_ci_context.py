import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

from hermes_pipeline.init import RUN_GATE_TEMPLATE, vendor_pipeline


@pytest.mark.parametrize("runner", ["vendored", "generated"])
@pytest.mark.parametrize("changed", [False, True])
def test_null_pr_body_fails_checklist_even_when_diff_empty(tmp_path, runner, changed):
    repo = tmp_path / "repo"
    repo.mkdir()
    source = Path(__file__).resolve().parents[1] / ".hermes" / "pipeline"
    dest = repo / ".hermes" / "pipeline"
    shutil.copytree(source, dest)
    if runner == "generated":
        (dest / "run_gate.py").write_text(RUN_GATE_TEMPLATE, encoding="utf-8")
    (repo / "file.txt").write_text("initial\n", encoding="utf-8")
    for args in (("init", "-q"), ("add", "."),
                 ("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "init")):
        subprocess.run(["git", *args], cwd=repo, check=True)
    if changed:
        (repo / "file.txt").write_text("changed\n", encoding="utf-8")
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"body": None}}), encoding="utf-8")
    env = os.environ | {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(event), "HPIPE_DIFF_SOURCE": "HEAD"}
    result = subprocess.run([sys.executable, str(dest / "run_gate.py"), "pr-checklist"], cwd=repo, env=env,
                            text=True, capture_output=True)
    assert result.returncode == 1, result.stdout + result.stderr
    artifact = json.loads((repo / ".hermes" / "artifacts" / "last-check.json").read_text(encoding="utf-8"))
    assert artifact["gates"][0]["status"] == "FAIL"
    event.write_text(json.dumps({"pull_request": {"body": "## Requirements\nValid\n## Acceptance\nValid"}}), encoding="utf-8")
    result = subprocess.run([sys.executable, str(dest / "run_gate.py"), "pr-checklist"], cwd=repo, env=env,
                            text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    artifact = json.loads((repo / ".hermes" / "artifacts" / "last-check.json").read_text(encoding="utf-8"))
    assert artifact["gates"][0]["status"] == "PASS"


@pytest.mark.parametrize("runner", ["vendored", "generated"])
@pytest.mark.parametrize("payload", [None, "not json", "{}", '{"pull_request":{"body":42}}'])
def test_bad_pr_event_fails_closed(tmp_path, runner, payload):
    source = Path(__file__).resolve().parents[1] / ".hermes" / "pipeline"
    dest = tmp_path / "repo" / ".hermes" / "pipeline"
    shutil.copytree(source, dest)
    if runner == "generated":
        (dest / "run_gate.py").write_text(RUN_GATE_TEMPLATE, encoding="utf-8")
    event = tmp_path / "event.json"
    if payload is not None:
        event.write_text(payload, encoding="utf-8")
    env = os.environ | {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(event)}
    result = subprocess.run([sys.executable, str(dest / "run_gate.py"), "pr-checklist"], cwd=dest.parent.parent,
                            env=env, text=True, capture_output=True)
    assert result.returncode == 2, result.stdout + result.stderr
    assert "vendored runner:" in result.stderr


@pytest.mark.parametrize("runner", ["vendored", "generated"])
@pytest.mark.parametrize("gates", [[], ["g0-laziness", "pr-checklist", "db-guard"]])
@pytest.mark.parametrize("body,expected", [("## Requirements\nValid\n## Acceptance\nValid", "PASS"), (None, "FAIL")])
def test_empty_diff_runs_body_gate_without_passing_unscanned_gates(tmp_path, runner, gates, body, expected):
    repo = tmp_path / "repo"
    repo.mkdir()
    dest = repo / ".hermes" / "pipeline"
    if runner == "generated":
        vendor_pipeline(repo)
    else:
        shutil.copytree(Path(__file__).resolve().parents[1] / ".hermes" / "pipeline", dest,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    (repo / "file.txt").write_text("initial\n", encoding="utf-8")
    for args in (("init", "-q"), ("add", "."),
                 ("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-qm", "init")):
        subprocess.run(["git", *args], cwd=repo, check=True)
    event = tmp_path / "event.json"
    event.write_text(json.dumps({"pull_request": {"body": body}}), encoding="utf-8")
    env = os.environ | {"GITHUB_EVENT_NAME": "pull_request", "GITHUB_EVENT_PATH": str(event), "HPIPE_DIFF_SOURCE": "HEAD"}
    result = subprocess.run([sys.executable, str(dest / "run_gate.py"), *gates], cwd=repo, env=env,
                            text=True, capture_output=True)
    assert result.returncode == (0 if expected == "PASS" else 1), result.stdout + result.stderr
    artifact = json.loads((repo / ".hermes" / "artifacts" / "last-check.json").read_text(encoding="utf-8"))
    assert artifact["diff"]["state"] == "EMPTY"
    statuses = {gate["name"]: gate["status"] for gate in artifact["gates"]}
    assert statuses["pr-checklist"] == expected
    assert statuses["g0-laziness"] == "SKIP"
    assert statuses["db-guard"] == "SKIP"
    assert all(status == "SKIP" for name, status in statuses.items()
               if name not in {"pr-checklist", "decision-citation"})


def test_direct_runner_empty_receipt_preserves_existing_gate_execution(tmp_path, monkeypatch):
    from hermes_pipeline import runner

    executed = []
    def run_gate(gate, *_args):
        executed.append(gate["name"])
        return runner._gate_entry(gate["name"], gate["kind"], "PASS", [], [], [])

    monkeypatch.setattr(runner, "_run_gate", run_gate)
    assert runner.run_checks(tmp_path, diff="", pr_body="body", diff_receipt={"state": "EMPTY"}) == 0
    assert {"g0-laziness", "secrets", "db-guard", "pr-checklist"}.issubset(executed)
