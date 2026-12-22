"""`apipe run` refuses a `gh` that cannot read CI, before a hold is released or a worker starts (#744)."""
from __future__ import annotations

import os
import subprocess

import pytest

from agentic_pipeline import belt
from test_belt_run import _CliRig

posix_only = pytest.mark.skipif(os.name == "nt", reason="the fake gh is a shell script")


def _fake_gh(directory, help_text):
    directory.mkdir()
    exe = directory / "gh"
    exe.write_text("#!/bin/sh\n"
                   "if [ \"$1\" = --version ]; then echo 'gh version 2.46.0 (fake)'; exit 0; fi\n"
                   f"echo '{help_text}'\n")
    exe.chmod(0o755)


def _cli(monkeypatch, tmp_path):
    check = belt.check_gh  # _CliRig stubs it; these tests run the real one
    worktree = tmp_path / "wt"
    worktree.mkdir()
    cli = _CliRig(monkeypatch, tmp_path, worktree)
    monkeypatch.setattr(belt, "check_gh", check)
    return cli


def _refused(cli, tmp_path, capsys):
    assert belt.run_cli(cli.args(tmp_path)) == 2
    err = capsys.readouterr().err
    assert "gh_unsuitable" in err and "--slurp" in err and "official gh release" in err
    called = [name for name, _ in cli.rig.ctrl.calls]
    assert "release_stranded_worker_holds" not in called and cli.rig.writes() == []
    assert cli.projects == [] and cli.rig.implementer.starts == []
    return err


@posix_only
def test_a_gh_without_slurp_exits_2_naming_its_version(tmp_path, monkeypatch, capsys):
    cli = _cli(monkeypatch, tmp_path)
    _fake_gh(tmp_path / "bin", "  --paginate   Make additional HTTP requests")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    assert "gh version 2.46.0" in _refused(cli, tmp_path, capsys)


def test_a_missing_gh_exits_2(tmp_path, monkeypatch, capsys):
    cli = _cli(monkeypatch, tmp_path)
    (tmp_path / "empty").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    assert "found version: none" in _refused(cli, tmp_path, capsys)


@posix_only
def test_a_gh_with_slurp_is_accepted(tmp_path, monkeypatch):
    _fake_gh(tmp_path / "bin", "      --slurp    Use with --paginate")
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))
    belt.check_gh()


def _refusal(monkeypatch, run):
    monkeypatch.setattr(belt.shutil, "which", lambda _name: "/fake/gh")
    with pytest.raises(belt.BeltConfigError) as caught:
        belt.check_gh(run)
    assert caught.value.code == "gh_unsuitable"
    return str(caught.value)


@pytest.mark.parametrize("error, said", [
    (subprocess.TimeoutExpired(["gh"], 60), "timed out"),
    (PermissionError("denied"), "could not be run (PermissionError)"),
])
def test_a_gh_that_hangs_or_cannot_start_is_not_reported_as_old(monkeypatch, error, said):
    def run(argv):
        raise error

    message = _refusal(monkeypatch, run)
    assert said in message and "has no `gh api --slurp` option" not in message


def test_a_gh_whose_help_fails_is_reported_as_not_runnable(monkeypatch):
    message = _refusal(monkeypatch, lambda argv: subprocess.CompletedProcess(argv, 1, "--slurp", "boom"))
    assert "could not be run" in message and "exited 1" in message
    assert "has no `gh api --slurp` option" not in message and "boom" not in message


@pytest.mark.parametrize("help_text", ["", "\ufffd\x00 garbage", "  --slurpfile  Another option"])
def test_odd_help_output_is_refused(monkeypatch, help_text):
    message = _refusal(monkeypatch, lambda argv: subprocess.CompletedProcess(argv, 0, help_text, ""))
    assert "has no `gh api --slurp` option" in message


@pytest.mark.parametrize("version", ["", subprocess.TimeoutExpired(["gh"], 60)])
def test_an_unreadable_version_is_unknown_and_still_refused(monkeypatch, version):
    def run(argv):
        if argv[1] == "api":
            return subprocess.CompletedProcess(argv, 0, "--paginate", "")
        if isinstance(version, Exception):
            raise version
        return subprocess.CompletedProcess(argv, 0, version, "")

    assert "found version: unknown" in _refusal(monkeypatch, run)
