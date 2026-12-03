"""E2E service cleanup must cover setup, test failure, and success."""

import subprocess
import re

from agentic_pipeline import runner



def _run_e2e(tmp_path, monkeypatch, cmd_result, setup_error=None, cleanup_error=None):
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        assert kwargs["env"]["DOCKER_HOST"] == "unix:///isolated-test-docker.sock"
        assert kwargs["env"]["SERVICE_IMAGE"] == "example:test"
        if isinstance(command, list):
            assert kwargs["env"]["COMPOSE_PROJECT_NAME"] == command[3]
        if isinstance(command, list) and command[-3:] == ["up", "-d", "db"]:
            if setup_error:
                raise setup_error
            return subprocess.CompletedProcess(command, 0, b"", b"")
        if command == "pytest":
            project = calls[0][3]
            assert kwargs["env"]["COMPOSE_PROJECT_NAME"] == project
            return cmd_result(command)
        if isinstance(command, list) and command[-1:] == ["down"]:
            if isinstance(cleanup_error, Exception):
                raise cleanup_error
            if cleanup_error:
                return subprocess.CompletedProcess(command, 1, b"", b"cleanup failure")
            return subprocess.CompletedProcess(command, 0, b"", b"")
        raise AssertionError(f"unexpected subprocess: {command}")

    monkeypatch.setattr(runner.subprocess, "run", run)
    result = runner._run_e2e(
        {"services": ["db"], "compose_file": "compose.yml", "cmd": "pytest",
         "journeys_precheck": False},
        tmp_path, tmp_path, {"DOCKER_HOST": "unix:///isolated-test-docker.sock", "SERVICE_IMAGE": "example:test"}, 10,
    )
    start, cleanup = calls[0], calls[-1]
    assert start[:3] == ["docker", "compose", "--project-name"]
    assert re.fullmatch(r"apipe-e2e-[0-9a-f]{32}", start[3])
    assert cleanup == [*start[:-3], "down"]
    assert sum(isinstance(call, list) and call[-1:] == ["down"] for call in calls) == 1
    return result


def test_services_are_cleaned_after_successful_e2e(tmp_path, monkeypatch):
    result = _run_e2e(
        tmp_path, monkeypatch,
        lambda cmd: subprocess.CompletedProcess(cmd, 0, b"", b""),
    )
    assert result["status"] == "PASS"


def test_services_are_cleaned_after_e2e_command_failure(tmp_path, monkeypatch):
    result = _run_e2e(
        tmp_path, monkeypatch,
        lambda cmd: subprocess.CompletedProcess(cmd, 1, b"", b"failed"),
    )
    assert result["status"] == "FAIL"


def test_services_are_cleaned_after_compose_setup_failure(tmp_path, monkeypatch):
    error = subprocess.CalledProcessError(1, "compose up")
    result = _run_e2e(
        tmp_path, monkeypatch,
        lambda cmd: subprocess.CompletedProcess(cmd, 0, b"", b""),
        setup_error=error,
    )
    assert result["status"] == "FAIL"


def test_cleanup_failure_prevents_passing_even_after_successful_test(tmp_path, monkeypatch):
    result = _run_e2e(tmp_path, monkeypatch, lambda cmd: subprocess.CompletedProcess(cmd, 0, b"", b""),
                      cleanup_error=True)
    assert result["status"] == "FAIL"
    assert any("cleanup failure" in message for message in result["violations"])


def test_cleanup_timeout_and_failed_test_are_both_reported(tmp_path, monkeypatch):
    result = _run_e2e(tmp_path, monkeypatch, lambda cmd: subprocess.CompletedProcess(cmd, 1, b"", b"test failure"),
                      cleanup_error=subprocess.TimeoutExpired("compose down", 60))
    assert result["status"] == "FAIL"
    assert any("test failure" in message for message in result["violations"])
    assert any("cleanup failed" in message for message in result["violations"])
