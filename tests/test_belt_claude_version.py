"""`apipe run` refuses a Claude Code without ``--restricted``, before a hold is released or a worker starts (#781)."""
from __future__ import annotations

import subprocess

import pytest

from agentic_pipeline import belt
from test_belt_run import _CliRig


def _done(stdout="", code=0):
    return lambda argv: subprocess.CompletedProcess(argv, code, stdout, "")


def _raises(error):
    def run(argv):
        raise error

    return run


def _check(monkeypatch, run, found="/fake/claude"):
    monkeypatch.setattr(belt.shutil, "which", lambda _name: found)
    belt.check_claude(run)


@pytest.mark.parametrize("version", ["2.1.248", "2.1.346", "2.2.0", "3.0.0"])
def test_a_new_enough_claude_is_accepted(monkeypatch, version):
    _check(monkeypatch, _done(f"{version} (Claude Code)\n"))


@pytest.mark.parametrize("run, said", [
    (_done("2.1.247 (Claude Code)\n"), "found version: 2.1.247"),
    (_done("1.9.999 (Claude Code)\n"), "found version: 1.9.999"),
    (_done(""), "found version: unreadable"),
    (_done("Claude Code, newest\n"), "found version: unreadable"),
    (_done("warning 9.9.9\n"), "found version: unreadable"),
    (_done("2.1.300 (Claude Code)\n", code=1), "exited 1"),
    (_raises(subprocess.TimeoutExpired(["claude"], 60)), "timed out"),
    (_raises(PermissionError("denied")), "could not be run (PermissionError)"),
])
def test_a_too_old_or_unreadable_claude_is_refused(monkeypatch, run, said):
    with pytest.raises(belt.BeltConfigError) as caught:
        _check(monkeypatch, run)
    assert caught.value.code == "claude_unsuitable"
    assert said in str(caught.value) and "2.1.248" in str(caught.value)


def test_a_missing_claude_is_refused(monkeypatch):
    with pytest.raises(belt.BeltConfigError) as caught:
        _check(monkeypatch, _done("2.1.300"), found=None)
    assert caught.value.code == "claude_unsuitable"
    assert "found version: none" in str(caught.value) and "2.1.248" in str(caught.value)


@pytest.mark.parametrize("version", ["2.1.100 (Claude Code)", None])
def test_apipe_run_exits_2_before_any_hold_or_worker(tmp_path, monkeypatch, capsys, version):
    check = belt.check_claude  # _CliRig stubs it; this test runs the real one
    worktree = tmp_path / "wt"
    worktree.mkdir()
    cli = _CliRig(monkeypatch, tmp_path, worktree)
    monkeypatch.setattr(belt, "check_claude", lambda: check(_done(version or "")))
    monkeypatch.setattr(belt.shutil, "which", lambda _name: "/fake/claude" if version else None)
    assert belt.run_cli(cli.args(tmp_path)) == 2
    err = capsys.readouterr().err
    assert "claude_unsuitable" in err and "2.1.248" in err and "no worker was started" in err
    called = [name for name, _ in cli.rig.ctrl.calls]
    assert "release_stranded_worker_holds" not in called and cli.rig.writes() == []
    assert cli.projects == [] and cli.rig.implementer.starts == []


def test_another_harness_is_not_asked_for_claude(tmp_path, monkeypatch):
    worktree = tmp_path / "wt"
    worktree.mkdir()
    cli = _CliRig(monkeypatch, tmp_path, worktree)
    cli.rig.ctrl.feature["feature_state"] = "DRAFT"
    monkeypatch.setattr(belt, "check_claude", lambda: pytest.fail("claude was asked for"))
    monkeypatch.setitem(belt.ADAPTERS, "other", belt.ADAPTERS["claude"])
    args = cli.args(tmp_path)
    args.harness = "other"
    belt.run_cli(args)
    assert cli.projects == [worktree.resolve()]
