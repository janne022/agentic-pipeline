"""E2E service cleanup must cover setup, test failure, and success."""

import subprocess

from hermes_pipeline import runner



def _run_e2e(tmp_path, monkeypatch, cmd_result, setup_error=None):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        if " compose " in f" {command} " and " up -d " in f" {command} ":
            if setup_error:
                raise setup_error
            return subprocess.CompletedProcess(command, 0, "", "")
        if command == "pytest":
            return cmd_result(command)
        if " compose " in f" {command} " and " down" in command:
            return subprocess.CompletedProcess(command, 0, "", "")
        raise AssertionError(f"unexpected subprocess: {command}")

    monkeypatch.setattr(runner.subprocess, "run", run)
    result = runner._run_e2e(
        {"services": ["db"], "compose_file": "compose.yml", "cmd": "pytest",
         "journeys_precheck": False},
        tmp_path, tmp_path, {}, 10,
    )
    assert calls.count("docker compose -f compose.yml down") == 1
    return result


def test_services_are_cleaned_after_successful_e2e(tmp_path, monkeypatch):
    result = _run_e2e(
        tmp_path, monkeypatch,
        lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""),
    )
    assert result["status"] == "PASS"


def test_services_are_cleaned_after_e2e_command_failure(tmp_path, monkeypatch):
    result = _run_e2e(
        tmp_path, monkeypatch,
        lambda cmd: subprocess.CompletedProcess(cmd, 1, "", "failed"),
    )
    assert result["status"] == "FAIL"


def test_services_are_cleaned_after_compose_setup_failure(tmp_path, monkeypatch):
    error = subprocess.CalledProcessError(1, "compose up")
    result = _run_e2e(
        tmp_path, monkeypatch,
        lambda cmd: subprocess.CompletedProcess(cmd, 0, "", ""),
        setup_error=error,
    )
    assert result["status"] == "FAIL"
