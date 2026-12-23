"""Verifier supervision for ``verify-milestone`` (#276, Phase 2c)."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import time

import pytest
import yaml

from agentic_pipeline import controller as ctrl_mod
from agentic_pipeline.controller import controller_cli_main
from agentic_pipeline.process_supervisor import ProcessSupervisor, SupervisorUnavailable
sys.path.insert(0, str(Path(__file__).resolve().parent / "v2"))
from test_controller import TEST_REPO, _init_git_repo, _sample_contract

linux_only = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="ProcessSupervisor is Linux only")


def _alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            raw = fh.read().decode()
    except OSError:
        return False
    return raw[raw.rfind(")") + 2] not in "ZX"


def _cli(db, root, *argv) -> int:
    return controller_cli_main(["--db", str(db), "--repo", str(root), *argv])


def _prepare(tmp_path):
    """Create a feature, lease M1 and request verification through the CLI. Returns ctx."""
    db = tmp_path / "c.db"
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "probe.py").write_text(
        "import os, sys\nfrom pathlib import Path\n"
        "Path(sys.argv[1]).write_text(__import__('json').dumps("
        "{'pgid': os.getpgid(0), 'sid': os.getsid(0), 'env': sorted(os.environ)}))\n")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "probe"], cwd=repo, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    contract = _sample_contract()
    contract["coverage"][0]["layer"] = "unit"
    contract["milestones"][0]["surfaces"] = ["domain"]
    contract["milestones"][0]["visible_behavior"] = False
    cfile = tmp_path / "contract.yaml"
    cfile.write_text(yaml.safe_dump(contract))
    root = Path(ctrl_mod.__file__).resolve().parents[2]
    assert _cli(db, root, "create-feature", "--feature", "f", "--repository", TEST_REPO, "--worktree", str(repo),
                "--branch", "main", "--base-sha", head, "--idempotency-key", "k1") == 0
    assert _cli(db, root, "approve-contract", "--feature", "f", "--contract-file", str(cfile),
                "--expected-revision", "1", "--idempotency-key", "k2") == 0
    assert _cli(db, root, "acquire-lease", "--feature", "f", "--milestone", "M1", "--worker", "w",
                "--run-id", "r", "--expected-revision", "2", "--idempotency-key", "k3") == 0
    ctrl = ctrl_mod.Controller(db, root=root)
    lease_id = ctrl.get_feature("f")["milestones"]["M1"]["active_lease_id"]
    return db, root, repo, head, lease_id


def _request(ctx):
    db, root, repo, head, lease_id = ctx
    assert _cli(db, root, "request-verification", "--feature", "f", "--milestone", "M1", "--lease-id", lease_id,
                "--head-sha", head, "--summary", "done", "--expected-revision", "3",
                "--idempotency-key", "k4") == 0


def _verify(ctx, *command):
    db, root, *_ = ctx
    return _cli(db, root, "verify-milestone", "--feature", "f", "--milestone", "M1", "--layer", "unit",
                "--environment", "python-unit", "--case-id", "public-page;renders", "--case-id", "public-page;renders;fails",
                "--expected-revision", "4",
                "--idempotency-key", "k5", "--", *command)


@linux_only
def test_t1_verify_milestone_end_to_end_isolated(tmp_path, monkeypatch, capsys):
    ctx = _prepare(tmp_path)
    _request(ctx)
    db, root, repo, head, lease_id = ctx
    monkeypatch.setenv("APIPE_LEASE_TOKEN", "secret-lease-value")
    monkeypatch.setenv("GH_TOKEN", "x-gh-value")
    out_file = tmp_path / "probe.json"
    capsys.readouterr()
    assert _verify(ctx, sys.executable, "probe.py", str(out_file)) == 0
    probe = json.loads(out_file.read_text())
    assert probe["pgid"] != os.getpgid(0)
    assert probe["sid"] != os.getsid(0)
    assert "APIPE_LEASE_TOKEN" not in probe["env"] and "GH_TOKEN" not in probe["env"]
    assert "APIPE_VERIFIER" in probe["env"]
    ctrl = ctrl_mod.Controller(db, root=root)
    assert ctrl.get_feature("f")["milestones"]["M1"]["state"] == "VERIFIED"
    events = [e for e in ctrl.list_events("f") if e["event_type"] == "MILESTONE_VERIFIED"]
    iso = events[0]["details"]["verifier_isolation"]
    assert iso["pgid"] == probe["pgid"] and iso["sid"] == probe["sid"]
    assert iso["env_keys"] == sorted(iso["env_keys"]) and "APIPE_VERIFIER" in iso["env_keys"]
    assert "GH_TOKEN" not in iso["env_keys"]
    dumped = json.dumps(events, default=str)
    assert "secret-lease-value" not in dumped and "x-gh-value" not in dumped


@linux_only
def test_t2_frozen_harness_change_is_refused(tmp_path):
    ctx = _prepare(tmp_path)
    _request(ctx)
    repo = ctx[2]
    (repo / "features" / "spec.feature").write_text("Feature: Spec\n  Scenario: S\n    Given tampered\n")
    marker = tmp_path / "ran"
    assert _verify(ctx, sys.executable, "-c", f"open({str(marker)!r}, 'w').close()") == 1
    assert not marker.exists()
    ctrl = ctrl_mod.Controller(ctx[0], root=ctx[1])
    assert ctrl.get_feature("f")["milestones"]["M1"]["state"] != "VERIFIED"


@linux_only
def test_t2_protected_set_weakening_is_refused(tmp_path, capsys):
    ctx2 = _protected_weaken_flow(tmp_path)
    marker = tmp_path / "ran2"
    db, root, _repo, head, lease_id = ctx2
    capsys.readouterr()
    # the weakened result is refused when verification is requested (#365), so it is never queued or run
    assert _cli(db, root, "request-verification", "--feature", "f", "--milestone", "M1", "--lease-id", lease_id,
                "--head-sha", head, "--summary", "done", "--expected-revision", "3", "--idempotency-key", "k4") == 1
    assert "protected_set_weakened" in capsys.readouterr().err
    assert ctrl_mod.Controller(db, root=root).get_feature("f")["milestones"]["M1"]["state"] != "VERIFYING"
    assert _verify(ctx2, sys.executable, "-c", f"open({str(marker)!r}, 'w').close()") == 1
    assert not marker.exists()


def _protected_weaken_flow(tmp_path):
    db = tmp_path / "p.db"
    repo = tmp_path / "prepo"
    (repo / "tests").mkdir(parents=True)
    (repo / "tests" / "test_a.py").write_text("def test_a():\n    assert 1\n")
    base = _init_git_repo(repo)
    contract = _sample_contract()
    contract["coverage"][0]["layer"] = "unit"
    contract["milestones"][0]["surfaces"] = ["domain"]
    contract["milestones"][0]["visible_behavior"] = False
    cfile = tmp_path / "pc.yaml"
    cfile.write_text(yaml.safe_dump(contract))
    root = Path(ctrl_mod.__file__).resolve().parents[2]
    assert _cli(db, root, "create-feature", "--feature", "f", "--repository", TEST_REPO, "--worktree", str(repo),
                "--branch", "main", "--base-sha", base, "--idempotency-key", "k1") == 0
    assert _cli(db, root, "approve-contract", "--feature", "f", "--contract-file", str(cfile),
                "--expected-revision", "1", "--idempotency-key", "k2") == 0
    assert _cli(db, root, "acquire-lease", "--feature", "f", "--milestone", "M1", "--worker", "w",
                "--run-id", "r", "--expected-revision", "2", "--idempotency-key", "k3") == 0
    lease_id = ctrl_mod.Controller(db, root=root).get_feature("f")["milestones"]["M1"]["active_lease_id"]
    (repo / "tests" / "test_a.py").write_text("import pytest\n@pytest.mark." + "skip\ndef test_a():\n    assert 1\n")
    subprocess.run(["git", "commit", "-qam", "worker"], cwd=repo, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    return (db, root, repo, head, lease_id)


@pytest.mark.parametrize("platform", ["win32", "darwin"])
def test_t3_non_linux_refuses_and_never_runs(tmp_path, monkeypatch, capsys, platform):
    ctx = _prepare(tmp_path)
    _request(ctx)
    marker = tmp_path / "ran"
    monkeypatch.setattr(sys, "platform", platform)
    capsys.readouterr()
    assert _verify(ctx, sys.executable, "-c", f"open({str(marker)!r}, 'w').close()") == 1
    err = json.loads(capsys.readouterr().err.strip().splitlines()[-1])
    assert err["error"]["code"] == "verification_supervision_unsupported"
    assert not marker.exists()


@linux_only
def test_t4_run_isolated_kills_leftover_group(tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    code = ("import subprocess, sys\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n")
    with ProcessSupervisor() as sup:
        rc, output, rec = sup.run_isolated([sys.executable, "-c", code], cwd=tmp_path, env={"PATH": os.environ["PATH"]},
                                           timeout=30)
    assert rc == 0 and isinstance(output, str)
    assert rec["pgid"] != os.getpgid(0) and rec["sid"] != os.getsid(0)
    assert rec["env_keys"] == ["PATH"]
    assert not _alive(int(pidfile.read_text()))


@linux_only
def test_t4_run_isolated_timeout_kills_group(tmp_path):
    pidfile = tmp_path / "child.pid"
    code = (f"import os, time\nopen({str(pidfile)!r}, 'w').write(str(os.getpid()))\ntime.sleep(60)\n")
    with ProcessSupervisor() as sup:
        started = time.monotonic()
        with pytest.raises(subprocess.TimeoutExpired):
            # The timeout always elapses, and the child must have written its pid by then.
            sup.run_isolated([sys.executable, "-c", code], cwd=tmp_path, env={}, timeout=10)
    assert time.monotonic() - started < 20
    assert not _alive(int(pidfile.read_text()))


_SETSID_CODE = ("import os, subprocess, sys\n"
                "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], start_new_session=True)\n"
                "open({pidfile!r}, 'w').write(str(p.pid))\n{tail}")
_DAEMON_CODE = ("import os, sys, time\n"
                "if os.fork() == 0:\n"
                "    os.setsid()\n"
                "    if os.fork() == 0:\n"
                "        open({pidfile!r}, 'w').write(str(os.getpid()))\n"
                "        time.sleep(60)\n"
                "    os._exit(0)\n"
                "os.wait()\n"
                "while not os.path.exists({pidfile!r}) or not open({pidfile!r}).read(): time.sleep(0.01)\n"
                "{tail}")


def _wait_pid(pidfile):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        if pidfile.exists() and pidfile.read_text():
            return int(pidfile.read_text())
        time.sleep(0.02)
    raise AssertionError("pidfile never written")


@linux_only
@pytest.mark.parametrize("template", [_SETSID_CODE, _DAEMON_CODE])
def test_run_isolated_kills_escapee(tmp_path, template):
    pidfile = tmp_path / "escapee.pid"
    code = template.format(pidfile=str(pidfile), tail="")
    with ProcessSupervisor() as sup:
        rc, _out, rec = sup.run_isolated([sys.executable, "-c", code], cwd=tmp_path,
                                         env={"PATH": os.environ["PATH"]}, timeout=30)
    pid = _wait_pid(pidfile)
    assert rc == 0
    assert not _alive(pid)
    assert pid in rec["escapees_killed"] and rec["escapees_killed"] == sorted(rec["escapees_killed"])
    assert rec["env_keys"] == ["PATH"]


@linux_only
@pytest.mark.parametrize("template", [_SETSID_CODE, _DAEMON_CODE])
def test_run_isolated_timeout_kills_escapee(tmp_path, template):
    pidfile = tmp_path / "escapee.pid"
    code = template.format(pidfile=str(pidfile), tail="import time; time.sleep(60)\n")
    with ProcessSupervisor() as sup:
        with pytest.raises(subprocess.TimeoutExpired):
            # The timeout always elapses, and the escapee must be started and recorded by then.
            sup.run_isolated([sys.executable, "-c", code], cwd=tmp_path, env={"PATH": os.environ["PATH"]},
                             timeout=10)
    assert not _alive(_wait_pid(pidfile))


@linux_only
def test_run_isolated_escapees_empty_normally(tmp_path):
    with ProcessSupervisor() as sup:
        _rc, _out, rec = sup.run_isolated([sys.executable, "-c", "pass"], cwd=tmp_path, env={}, timeout=10)
    assert rec["escapees_killed"] == []


@linux_only
def test_run_isolated_spares_other_leases_and_runs(tmp_path):
    import threading

    pidfile = tmp_path / "other.pid"
    sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
    other_code = _SETSID_CODE.format(pidfile=str(pidfile), tail="import time; time.sleep(5)\n")
    with ProcessSupervisor() as sup:
        lease = sup.spawn("other-lease", sleeper, cwd=tmp_path, env={"PATH": os.environ["PATH"]})
        result = {}

        def other():
            result["rec"] = sup.run_isolated([sys.executable, "-c", other_code], cwd=tmp_path,
                                             env={"PATH": os.environ["PATH"]}, timeout=30)

        thread = threading.Thread(target=other)
        thread.start()
        other_escapee = _wait_pid(pidfile)
        try:
            _rc, _out, rec = sup.run_isolated([sys.executable, "-c", "import time; time.sleep(0.3)"],
                                              cwd=tmp_path, env={}, timeout=10)
            assert rec["escapees_killed"] == []
            assert _alive(lease.pid) and _alive(other_escapee)
        finally:
            thread.join()
            sup.terminate_lease("other-lease")
    assert not _alive(other_escapee)  # killed by its own run, not the first one
    assert result["rec"][2]["escapees_killed"] == [other_escapee]


def _wait_dead(pid: int, limit: float = 10.0) -> bool:
    """SIGKILL is delivered asynchronously: wait (bounded) until ``pid`` is gone or a zombie."""
    deadline = time.monotonic() + limit
    while _alive(pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    return not _alive(pid)


def _proc_state(pid: int) -> str | None:
    try:
        with open(f"/proc/{pid}/stat", "rb") as fh:
            raw = fh.read().decode()
    except OSError:
        return None
    return raw[raw.rfind(")") + 2]


@linux_only
def test_run_isolated_root_is_zombie_while_group_is_killed_then_reaped(tmp_path, monkeypatch):
    seen: dict = {}
    real = ProcessSupervisor._kill_group

    def spy(self, pgid, *args, **kwargs):
        seen["state"] = _proc_state(pgid)
        return real(self, pgid, *args, **kwargs)

    monkeypatch.setattr(ProcessSupervisor, "_kill_group", spy)
    with ProcessSupervisor() as sup:
        rc, _out, rec = sup.run_isolated([sys.executable, "-c", "raise SystemExit(0)"], cwd=tmp_path, env={}, timeout=10)
    assert seen["state"] == "Z"  # exited, not yet reaped, so its pid cannot be reused
    assert rc == 0
    assert _proc_state(rec["pgid"]) is None  # reaped afterwards


@linux_only
def test_run_isolated_never_signals_a_process_that_took_over_the_root_pid(tmp_path, monkeypatch):
    """A foreign process in place of the root (pid reuse) is never attributed to the run (#384)."""
    from agentic_pipeline.process_supervisor import read_proc

    foreign = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    try:
        foreign_info = read_proc(foreign.pid)
        assert foreign_info is not None
        real = ProcessSupervisor.descendants

        def descendants(root_pid, procs=None):
            if read_proc(root_pid) is None:  # the root is already reaped: its pid is up for reuse
                return [foreign_info]
            return real(root_pid, procs)

        monkeypatch.setattr(ProcessSupervisor, "descendants", staticmethod(descendants))
        with ProcessSupervisor() as sup:
            rc, _out, rec = sup.run_isolated([sys.executable, "-c", "raise SystemExit(0)"], cwd=tmp_path, env={},
                                             timeout=10)
        assert rc == 0 and rec["escapees_killed"] == []
        assert foreign.poll() is None and _alive(foreign.pid)
    finally:
        foreign.kill()
        foreign.wait()


@linux_only
@pytest.mark.parametrize("code,expected", [
    ("raise SystemExit(3)", 3),
    ("import os, signal; os.kill(os.getpid(), signal.SIGKILL)", -9),
    ("import subprocess, sys; subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
     "raise SystemExit(7)", 7),
])
def test_run_isolated_return_codes(tmp_path, code, expected):
    with ProcessSupervisor() as sup:
        rc, _out, _rec = sup.run_isolated([sys.executable, "-c", code], cwd=tmp_path, env={}, timeout=30)
    assert rc == expected


@linux_only
def test_run_isolated_unreadable_start_time_records_no_descent(tmp_path, monkeypatch):
    calls = []
    real = ProcessSupervisor.descendants
    monkeypatch.setattr(ProcessSupervisor, "descendants",
                        staticmethod(lambda root_pid, procs=None: calls.append(root_pid) or real(root_pid, procs)))
    monkeypatch.setattr("agentic_pipeline.process_supervisor.read_proc", lambda pid: None)
    with ProcessSupervisor() as sup:
        rc, _out, _rec = sup.run_isolated([sys.executable, "-c", "pass"], cwd=tmp_path, env={}, timeout=10)
    assert rc == 0 and calls == []


@linux_only
def test_group_runner_kills_group_after_normal_exit_and_keeps_return_code(tmp_path):
    from agentic_pipeline._controller_verification import _run_group_with_timeout

    pidfile = tmp_path / "gc.pid"
    code = ("import subprocess, sys\n"
            "p = subprocess.Popen([sys.executable, '-c', 'import os, time; os.close(1); os.close(2); time.sleep(60)'])\n"
            f"open({str(pidfile)!r}, 'w').write(str(p.pid))\n"
            "raise SystemExit(5)\n")
    assert _run_group_with_timeout([sys.executable, "-c", code], cwd=tmp_path, timeout=30) == 5
    assert _wait_dead(int(pidfile.read_text()))


@linux_only
def test_group_runner_timeout_raises_after_killing_group(tmp_path):
    from agentic_pipeline._controller_verification import _run_group_with_timeout

    pidfile = tmp_path / "gc.pid"
    code = ("import os, time\n"
            f"open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
            "time.sleep(60)\n")
    with pytest.raises(subprocess.TimeoutExpired):
        _run_group_with_timeout([sys.executable, "-c", code], cwd=tmp_path, timeout=5)
    assert _wait_dead(_wait_pid(pidfile))


@linux_only
def test_group_runner_kills_group_on_interrupt(tmp_path, monkeypatch):
    from agentic_pipeline._controller_verification import _run_group_with_timeout
    from agentic_pipeline.process_supervisor import ProcessSupervisor as PS

    pidfile = tmp_path / "gc.pid"
    code = ("import os, time\n"
            f"open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
            "time.sleep(60)\n")

    def interrupted(pid, timeout):
        _wait_pid(pidfile)
        raise KeyboardInterrupt

    monkeypatch.setattr(PS, "_wait_exit", staticmethod(interrupted))
    with pytest.raises(KeyboardInterrupt):
        _run_group_with_timeout([sys.executable, "-c", code], cwd=tmp_path, timeout=30)
    assert _wait_dead(_wait_pid(pidfile))


def test_t4_run_isolated_refuses_when_unavailable(tmp_path):
    sup = ProcessSupervisor()
    sup.close()
    with pytest.raises(SupervisorUnavailable):
        sup.run_isolated([sys.executable, "-c", "pass"], cwd=tmp_path, env={}, timeout=5)


def test_attestation_follows_availability():
    from agentic_pipeline._controller_base import ProcessSupervisorAttestation
    sup = ProcessSupervisor()
    att = ProcessSupervisorAttestation(sup)
    assert att.attests_verifier_isolation("f", "M1") is sup.available
    sup.close()
    assert att.attests_verifier_isolation("f", "M1") is False
    assert att.attests_supervised_dispatch("f") is False


def test_t5_env_scrub():
    from agentic_pipeline._controller_verification import scrub_verifier_env
    env = {
        "PATH": "/bin", "HOME": "/h", "LANG": "C", "LC_ALL": "C", "TMPDIR": "/t", "TERM": "xterm",
        "PYTHONHASHSEED": "0", "PYTHONPATH": "/evil", "PYTHONSTARTUP": "/x",
        "APIPE_LEASE_TOKEN": "a", "APIPE_LEASE_ID": "a", "APIPE_WORKER_ID": "a", "GH_TOKEN": "a", "GITHUB_TOKEN": "a",
        "AWS_SECRET_ACCESS_KEY": "a", "MY_CREDENTIALS": "a", "DB_PASSWORD": "a", "OPENAI_API_KEY": "a",
        "lower_token": "a",  # g0:allow:secrets #276 fake variable name for the scrub test
        "HERMES_SUPERVISION_TOKEN": "a", "LC_TOKEN": "a", "RANDOM_OTHER": "a",  # g0:allow:secrets #276 fake variable names for the scrub test
    }
    out = scrub_verifier_env(env)
    assert out == {"PATH": "/bin", "HOME": "/h", "LANG": "C", "LC_ALL": "C", "TMPDIR": "/t", "TERM": "xterm",
                   "PYTHONHASHSEED": "0", "APIPE_VERIFIER": "1"}
    assert scrub_verifier_env({}) == {"APIPE_VERIFIER": "1"}
    assert env["GH_TOKEN"] == "a"  # input untouched
