import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "probe_container_containment.py"


def load():
    spec = importlib.util.spec_from_file_location("containment_probe", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


probe = load()
CID = "a" * 64
IMAGE_ID = "sha256:" + "b" * 64
TOP_HEADER = "PID PPID SID PGID COMMAND"


def top(detached_sid="20", pgid="20"):
    return "\n".join([
        TOP_HEADER,
        "10 1 10 10 /bin/sh -c setsid sh -c 'while :; do sleep 1; done' & wait",
        f"20 10 {detached_sid} {pgid} sh -c while :; do sleep 1; done",
        "30 20 20 20 sleep 1",
    ])


def test_import_has_no_side_effects(monkeypatch):
    def boom(*a, **k):
        raise AssertionError("subprocess used at import")

    monkeypatch.setattr(subprocess, "run", boom)
    load()


def test_requires_opt_in_flag(monkeypatch):
    monkeypatch.setattr(probe, "run", lambda *a: pytest.fail("docker must not run without --run"))
    with pytest.raises(SystemExit) as exc:
        probe.main([])
    assert exc.value.code != 0


def test_detached_shell_in_wrapper_session_is_rejected():
    assert probe.find_detached(probe.parse_top(top(detached_sid="10", pgid="10"))) is None


def test_detached_shell_in_new_session_is_accepted():
    assert probe.find_detached(probe.parse_top(top()))["pid"] == "20"


def test_matching_args_without_session_leader_is_rejected():
    assert probe.find_detached(probe.parse_top(top(detached_sid="20", pgid="10"))) is None


def fake_docker(calls, inspect_states, fail_rm=False):
    states = list(inspect_states)

    def fake(*args):
        calls.append(args)
        if args[:2] == ("image", "inspect"):
            return '[{"Id": "%s", "Config": {}}]' % IMAGE_ID
        if args[0] == "run":
            return CID
        if args[0] == "top":
            return top()
        if args[0] == "inspect":
            if "HostConfig" in args[2]:
                return "none true 32"
            return states.pop(0) if len(states) > 1 else states[0]
        if args[0] == "exec":
            return "yes"
        if args[0] == "rm" and fail_rm:
            raise subprocess.CalledProcessError(1, "docker rm")
        return ""

    return fake


def patch_clock(monkeypatch):
    clock = iter(range(0, 1000))
    monkeypatch.setattr(probe.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(probe.time, "sleep", lambda s: None)


def test_kill_polls_until_not_running(monkeypatch):
    calls = []
    monkeypatch.setattr(probe, "run", fake_docker(calls, ["true 0", "true 0", "false 137"]))
    monkeypatch.setattr(probe.time, "sleep", lambda s: None)
    assert probe.main(["--run"]) == 0
    kill_at = calls.index(("kill", CID))
    assert len([c for c in calls[kill_at:] if c[0] == "inspect"]) == 3


def test_kill_fails_closed_when_container_never_stops(monkeypatch):
    calls = []
    monkeypatch.setattr(probe, "run", fake_docker(calls, ["true 0"]))
    patch_clock(monkeypatch)
    with pytest.raises(RuntimeError, match="remains running"):
        probe.main(["--run"])
    assert ("rm", "--force", "--volumes", CID) in calls


def test_cleanup_failure_keeps_original_error(monkeypatch, capsys):
    monkeypatch.setattr(probe, "run", fake_docker([], ["true 0"], fail_rm=True))
    patch_clock(monkeypatch)
    with pytest.raises(RuntimeError, match="remains running"):
        probe.main(["--run"])
    assert "cleanup also failed" in capsys.readouterr().err


def test_cleanup_failure_alone_still_fails(monkeypatch):
    monkeypatch.setattr(probe, "run", fake_docker([], ["false 137"], fail_rm=True))
    monkeypatch.setattr(probe.time, "sleep", lambda s: None)
    with pytest.raises(RuntimeError, match="cleanup failed"):
        probe.main(["--run"])


def test_custom_image_is_inspected(monkeypatch):
    calls = []
    monkeypatch.setattr(probe, "run", fake_docker(calls, ["false 137"]))
    monkeypatch.setattr(probe.time, "sleep", lambda s: None)
    probe.main(["--run", "--image", "other:1"])
    assert calls[0] == ("image", "inspect", "other:1")
