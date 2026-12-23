"""Units of the supervised belt (#666): transports, skill lookup and ``run_cli``'s own decisions.

The process-level behaviour is in ``tests/v2/test_belt_supervised_run.py``.
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import time
from pathlib import Path

import pytest

from agentic_pipeline import assets, belt, claude_adapter as ca, testing_contracts
from agentic_pipeline.controller import ControllerError

ROOT = Path(__file__).resolve().parents[1]


class Handle:
    pid = 4242

    def __init__(self) -> None:
        self.status: int | None = None

    def exit_status(self):
        return self.status


def _drain_until(transport, count, timeout=10.0):
    events, deadline = [], time.monotonic() + timeout
    while len(events) < count and time.monotonic() < deadline:
        events += transport.drain(100)
        time.sleep(0.01)
    return events


def _supervised(tmp_path):
    handle, calls = Handle(), []

    def spawn(**kw):
        calls.append(kw)
        Path(kw["stdout_path"]).parent.mkdir(parents=True, exist_ok=True)
        Path(kw["stdout_path"]).write_bytes(b"")
        return handle

    transport = ca.SupervisedTransport(spawn, tmp_path / "streams")
    transport.bind(run_id="r/1", feature_id="f", milestone_id="M1", lease_id="lease-1")
    return transport, handle, calls


# -- SupervisedTransport -------------------------------------------------------------

def test_supervised_transport_launches_under_the_lease_and_tails_the_stream_file(tmp_path):
    transport, handle, calls = _supervised(tmp_path)
    transport.launch(["claude", "-p"], tmp_path)
    kw = calls[0]
    assert (kw["feature_id"], kw["milestone_id"], kw["lease_id"], kw["argv"], kw["cwd"]) == (
        "f", "M1", "lease-1", ["claude", "-p"], tmp_path)
    assert kw["stdout_path"].parent == tmp_path / "streams" and kw["stdout_path"].name.startswith("r_1-")
    assert transport.pid == 4242 and transport.returncode() is None
    with kw["stdout_path"].open("ab") as out:
        out.write(b'{"type": "system"}\nnot json\n{"type": "result"}')  # the last line has no newline yet
        out.flush()
        first = _drain_until(transport, 2)
        assert [e["type"] for e in first] == ["system", "_malformed"]
        handle.status = 0
    assert [e["type"] for e in _drain_until(transport, 1)] == ["result"]  # flushed once the process has exited
    assert transport.returncode() == 0


def test_supervised_transport_cannot_signal_and_refuses_a_second_launch(tmp_path):
    transport, _, _ = _supervised(tmp_path)
    transport.launch(["claude"], tmp_path)
    assert transport.terminate_group() is False  # the controller stops and verifies the tree at lease release
    with pytest.raises(ca.ClaudeAdapterError) as again:
        transport.launch(["claude"], tmp_path)
    assert again.value.code == "transport_reused"


def test_supervised_transport_turns_a_controller_refusal_into_a_typed_start_error(tmp_path):
    def spawn(**kw):
        raise ControllerError("process_supervision_unavailable", "$.process_supervisor", "supervisor", "no")

    transport = ca.SupervisedTransport(spawn, tmp_path)
    transport.bind(run_id="r", feature_id="f", milestone_id="M1", lease_id="lease-1")
    with pytest.raises(ca.ClaudeAdapterError) as refused:
        transport.launch(["claude"], tmp_path)
    assert refused.value.code == "claude_start_failed" and "process_supervision_unavailable" in str(refused.value)


def test_supervised_transport_without_a_lease_starts_nothing(tmp_path):
    calls = []
    transport = ca.SupervisedTransport(lambda **kw: calls.append(kw), tmp_path)
    transport.bind(run_id="r", feature_id="f", milestone_id="M1", lease_id=None)
    with pytest.raises(ca.ClaudeAdapterError) as refused:
        transport.launch(["claude"], tmp_path)
    assert refused.value.code == "lease_required" and calls == []


# -- RoleTransport -------------------------------------------------------------------

def test_a_write_role_without_a_spawn_capability_is_refused_not_started_unsupervised(tmp_path):
    transport = ca.RoleTransport(None, tmp_path)
    with pytest.raises(ca.ClaudeAdapterError) as refused:
        transport.bind(access="write", run_id="r", feature_id="f", milestone_id="M1", lease_id="lease-1")
    assert refused.value.code == "process_supervision_unavailable"
    with pytest.raises(ca.ClaudeAdapterError) as unbound:
        transport.launch(["x"], tmp_path)
    assert unbound.value.code == "transport_unbound"


def test_a_read_only_role_holds_no_lease_and_never_calls_spawn(tmp_path):
    spawned = []
    transport = ca.RoleTransport(lambda **kw: spawned.append(kw), tmp_path)
    transport.bind(access="read-only", run_id="qa-1", feature_id="f", milestone_id="final-qa", lease_id="qa-1")
    transport.launch([sys.executable, "-c", "import os, json; print(json.dumps({'sid': os.getsid(0), "
                      "'pgid': os.getpgid(0), 'pid': os.getpid()}))"], tmp_path)
    (event,) = _drain_until(transport, 1)
    while transport.returncode() is None:
        time.sleep(0.01)
    assert spawned == []
    if os.name == "posix":
        assert event["sid"] == os.getsid(0)  # the belt's session: the supervisor sees no stray root
        assert event["pgid"] == event["pid"]  # a group of its own, so it can still be stopped
    assert transport.pid == event["pid"]


def test_a_write_role_is_routed_through_spawn_with_its_lease(tmp_path):
    transport = ca.RoleTransport(lambda **kw: Handle(), tmp_path)
    transport.bind(access="write", run_id="r", feature_id="f", milestone_id="M1", lease_id="lease-9")
    transport.launch(["claude"], tmp_path)
    assert transport.pid == 4242


# -- testing skills (#666 requirement 5) -------------------------------------------------

def test_skills_come_from_the_target_then_the_source_checkout(tmp_path):
    own = tmp_path / "skills" / "testing-unit"
    own.mkdir(parents=True)
    (own / "SKILL.md").write_text("mine")
    assert testing_contracts.skill_file(tmp_path, "unit") == own / "SKILL.md"
    bare = tmp_path / "bare"
    bare.mkdir()
    assert testing_contracts.skill_file(bare, "unit") == ROOT / "skills" / "testing-unit" / "SKILL.md"


def test_an_installed_wheel_uses_the_packaged_skills(tmp_path, monkeypatch):
    packaged = tmp_path / "assets"
    shutil.copytree(ROOT / ".claude" / "skills", packaged / ".claude" / "skills")
    monkeypatch.setattr(assets, "checkout_root", lambda: None)
    monkeypatch.setattr(assets, "package_data_dir", lambda: packaged)
    bare = tmp_path / "bare"
    bare.mkdir()
    strategy, skills = testing_contracts.resolve_strategy(bare, "M1", ["api"], "low", "svc", False)
    assert sorted(skills) == ["foundations", "integration", "unit"]
    assert [c["layer"] for c in strategy["checks"]] == ["integration", "unit"]


def test_a_missing_skill_names_every_path_it_looked_at(tmp_path, monkeypatch):
    monkeypatch.setattr(assets, "checkout_root", lambda: None)
    monkeypatch.setattr(assets, "package_data_dir", lambda: tmp_path / "nowhere")
    with pytest.raises(testing_contracts.MissingSkillError) as refused:
        testing_contracts.resolve_strategy(tmp_path / "bare", "M1", ["api"], "low", "svc", False)
    text = str(refused.value)
    assert "testing-foundations/SKILL.md" in text
    assert str(tmp_path / "bare" / "skills") in text and str(tmp_path / "nowhere" / ".claude" / "skills") in text


def test_the_belt_refuses_a_missing_skill_before_a_lease_or_worker(tmp_path, monkeypatch):
    monkeypatch.setattr(assets, "checkout_root", lambda: None)
    monkeypatch.setattr(assets, "package_data_dir", lambda: tmp_path / "nowhere")

    class Untouched:
        def __getattr__(self, name):
            raise AssertionError(f"the belt touched {name} before it had its testing skills")

    b = belt.Belt(Untouched(), Untouched(), Untouched(), Untouched(), Untouched(), Untouched(), harness="claude",
                  project=tmp_path, state_dir=tmp_path / "s")
    m = {"id": "M1", "surfaces": ["api"], "risk": "low", "architecture": "svc", "visible_behavior": False}
    with pytest.raises(belt.BeltConfigError) as refused:
        b._strategy({"contract": {}}, m)
    assert refused.value.code == "testing_skills_missing" and "testing-foundations" in str(refused.value)


# -- run_cli -----------------------------------------------------------------------------

class _Supervisor:
    def __init__(self, available: bool = True, reason: str | None = None) -> None:
        self.available, self.reason, self.closed = available, reason, False

    def capabilities(self):
        return {"available": self.available, "reason": self.reason}

    def close(self):
        self.closed = True


@pytest.fixture(autouse=True)
def _no_real_gh(monkeypatch):
    monkeypatch.setattr(belt, "check_gh", lambda: None)  # #744: tested in test_belt_gh_check.py
    monkeypatch.setattr(belt, "check_claude", lambda: None)  # no real claude


def _args(tmp_path, **extra):
    return argparse.Namespace(harness="claude", project=None, db=tmp_path / "c.db", feature="feat", as_json=False,
                              **extra)


def test_run_cli_stops_before_any_adapter_or_controller_when_the_supervisor_is_unavailable(tmp_path, monkeypatch, capsys):
    sup = _Supervisor(False, "platform 'win32' is not Linux")
    monkeypatch.setattr(belt, "make_supervisor", lambda: sup)
    monkeypatch.setattr(belt, "Controller", lambda *a, **k: pytest.fail("a controller was built"))
    monkeypatch.setitem(belt.ADAPTERS, "claude", lambda *a, **k: pytest.fail("an adapter was built"))
    assert belt.run_cli(_args(tmp_path)) == 2
    err = capsys.readouterr().err
    assert "process_supervision_unavailable" in err and "platform 'win32' is not Linux" in err
    assert "no worker was started" in err
    assert sup.closed and not (tmp_path / "c.db").exists()


def test_run_cli_hands_the_controllers_supervised_spawn_to_the_adapter_and_sets_the_waits(tmp_path, monkeypatch):
    wt = tmp_path / "wt"
    wt.mkdir()
    seen = {}

    class Ctl:
        def __init__(self, db, process_supervisor=None):
            seen["supervisor"] = process_supervisor

        def get_feature(self, fid):
            return {"canonical_worktree": str(wt)}

        def release_stranded_worker_holds(self, fid, actor):
            return []

    class FakeBelt:
        def __init__(self, *a, **kw):
            seen["belt"] = kw

        def run(self, fid):
            return belt.RunResult("waiting", waiting_on="x", feature_id=fid)

    sup = _Supervisor()
    monkeypatch.setattr(belt, "make_supervisor", lambda: sup)
    monkeypatch.setattr(belt, "Controller", Ctl)
    monkeypatch.setattr(belt, "Belt", FakeBelt)
    monkeypatch.setattr(belt.agent_render, "validate", lambda *_: {})
    monkeypatch.setitem(belt.ADAPTERS, "claude", lambda project, **kw: seen.update(factory=kw) or belt.Ports(1, 2, 3, 4, 5))
    assert belt.run_cli(_args(tmp_path, worker_wait_hours=6, ci_wait_hours=0.5)) == 3
    assert seen["supervisor"] is sup and callable(seen["factory"]["spawn"])
    assert seen["factory"]["worker_wait_seconds"] == 6 * 3600
    assert seen["belt"]["max_observe_polls"] == 6 * 3600 // belt.POLL_SECONDS
    assert seen["belt"]["max_ci_polls"] == 0.5 * 3600 // belt.POLL_SECONDS
    assert seen["belt"]["hold_note"] == belt.HOLD_LIMIT and sup.closed


def test_the_default_waits_are_four_hours_each_and_settable(capsys):
    assert belt.DEFAULT_WAIT_HOURS >= 4 and belt._polls(belt.DEFAULT_WAIT_HOURS) * belt.POLL_SECONDS >= 4 * 3600
    from agentic_pipeline import cli
    with pytest.raises(SystemExit):
        cli.main(["run", "--help"])
    out = " ".join(capsys.readouterr().out.split())
    assert "--worker-wait-hours" in out and "--ci-wait-hours" in out and "default: 4" in out


@pytest.mark.parametrize("code", sorted(belt.HOLD_CODES))
def test_run_cli_reports_a_worktree_hold_with_the_documented_limit(tmp_path, monkeypatch, capsys, code):
    wt = tmp_path / "wt"
    wt.mkdir()

    class Ctl:
        def __init__(self, db, process_supervisor=None):
            pass

        def get_feature(self, fid):
            return {"canonical_worktree": str(wt)}

        def release_stranded_worker_holds(self, fid, actor):
            return []

    class RefusedBelt:
        def __init__(self, *a, **kw):
            pass

        def run(self, fid):
            raise ControllerError(code, "$.lease_id", "verified", "x", required_action="recover the lease")

    monkeypatch.setattr(belt, "make_supervisor", _Supervisor)
    monkeypatch.setattr(belt, "Controller", Ctl)
    monkeypatch.setattr(belt, "Belt", RefusedBelt)
    monkeypatch.setattr(belt.agent_render, "validate", lambda *_: {})
    monkeypatch.setitem(belt.ADAPTERS, "claude", lambda project, **kw: belt.Ports(1, 2, 3, 4, 5))
    assert belt.run_cli(_args(tmp_path)) == 3
    err = capsys.readouterr().err
    assert code in err and "#168" in err and "cannot be released by a new belt process" in err


def test_other_controller_errors_are_one_operator_message_not_a_traceback(tmp_path, monkeypatch, capsys):
    wt = tmp_path / "wt"
    wt.mkdir()

    class Ctl:
        def __init__(self, db, process_supervisor=None):
            pass

        def get_feature(self, fid):
            return {"canonical_worktree": str(wt)}

        def release_stranded_worker_holds(self, fid, actor):
            return []

    class Broken:
        def __init__(self, *a, **kw):
            pass

        def run(self, fid):
            raise ControllerError("stale_or_fenced_lease", "$.lease_id", "active", "x",
                                  required_action="request a new lease")

    monkeypatch.setattr(belt, "make_supervisor", _Supervisor)
    monkeypatch.setattr(belt, "Controller", Ctl)
    monkeypatch.setattr(belt, "Belt", Broken)
    monkeypatch.setattr(belt.agent_render, "validate", lambda *_: {})
    monkeypatch.setitem(belt.ADAPTERS, "claude", lambda project, **kw: belt.Ports(1, 2, 3, 4, 5))
    assert belt.run_cli(_args(tmp_path)) == 1  # nonzero, and no traceback
    err = capsys.readouterr().err
    assert err.strip().count("\n") == 0 and "Traceback" not in err
    assert "stale_or_fenced_lease" in err and "request a new lease" in err


def test_the_lease_ttl_is_the_worker_wait_plus_the_margin(tmp_path):
    def ttl(polls):
        return belt.Belt(None, None, None, None, None, None, harness="claude", project=tmp_path,
                         state_dir=tmp_path, max_observe_polls=polls).lease_ttl_seconds

    assert ttl(belt._polls(4)) == 4 * 3600 + belt.LEASE_MARGIN_SECONDS
    assert ttl(belt._polls(6)) == 6 * 3600 + belt.LEASE_MARGIN_SECONDS
    assert ttl(belt._polls(0.5)) == 1800 + belt.LEASE_MARGIN_SECONDS


def test_run_cli_reports_a_released_hold_and_goes_on(tmp_path, monkeypatch, capsys):
    wt = tmp_path / "wt"
    wt.mkdir()
    calls = []

    class Ctl:
        def __init__(self, db, process_supervisor=None):
            pass

        def get_feature(self, fid):
            return {"canonical_worktree": str(wt)}

        def release_stranded_worker_holds(self, fid, actor):
            calls.append((fid, actor))
            return [{"lease_id": "L1", "feature_id": fid, "workers": [{"pid": 7, "how": "no_such_pid"}]}]

    class DoneBelt:
        def __init__(self, *a, **kw):
            pass

        def run(self, fid):
            return belt.RunResult("waiting", waiting_on="x", feature_id=fid)

    monkeypatch.setattr(belt, "make_supervisor", _Supervisor)
    monkeypatch.setattr(belt, "Controller", Ctl)
    monkeypatch.setattr(belt, "Belt", DoneBelt)
    monkeypatch.setattr(belt.agent_render, "validate", lambda *_: {})
    monkeypatch.setitem(belt.ADAPTERS, "claude", lambda project, **kw: belt.Ports(1, 2, 3, 4, 5))
    belt.run_cli(_args(tmp_path))
    assert calls == [("feat", "belt")]
    err = capsys.readouterr().err
    assert "released the worktree hold of lease L1" in err and "pid 7 (no_such_pid)" in err
