"""#859: a child pytest run never deletes the temporary files of another run.

pytest without ``--basetemp`` removes old numbered directories under ``<temp root>/pytest-of-<user>``
when it exits. The suite and the verifier therefore give every child a temp root of its own.
"""
from __future__ import annotations

import getpass
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import pytest

from agentic_pipeline import _controller_verification as verification
from agentic_pipeline.process_supervisor import ProcessSupervisor
from test_controller import ATTESTING, _controller, _init_git_repo
from test_verification_reservation import _ready_to_verify, _verify_kwargs

VAR = "PYTEST_DEBUG_TEMPROOT"
LINUX = sys.platform.startswith("linux")

PROBE = """import pathlib

def test_probe(tmp_path):
    pathlib.Path({out!r}).write_text(str(tmp_path))
"""

# argv: <record file> <directory the planted link points at> <exit code, or "sleep">
RECORD = """import os, pathlib, sys, time
root = os.environ.get("PYTEST_DEBUG_TEMPROOT", "")
if root:
    made = pathlib.Path(root) / "made"
    made.mkdir(exist_ok=True)
    (made / "f").write_text("x")
    try:
        os.symlink(sys.argv[2], made / "link")
    except OSError:
        pass
pathlib.Path(sys.argv[1] + ".tmp").write_text(root)
os.replace(sys.argv[1] + ".tmp", sys.argv[1])
if sys.argv[3] == "sleep":
    time.sleep(60)
sys.exit(int(sys.argv[3]))
"""


@pytest.fixture(params=["inherited", "supervised"])
def rig(request, tmp_path, monkeypatch):
    """A feature ready to verify, on both ways the controller starts its command.

    The controller's temp directory is ``tmp_path / "ctl"`` and its environment names no temp root, as
    outside this suite, so what the command gets is what the controller made for it.
    """
    if request.param == "supervised" and not LINUX:
        pytest.skip("process supervision is Linux-only")
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    head = _init_git_repo(repo)
    if request.param == "supervised":
        supervisor = ProcessSupervisor()
        request.addfinalizer(supervisor.close)  # else this process stays a subreaper for later tests
        ctrl = ctrl_mod.Controller(tmp_path / "c.db", process_supervisor=supervisor)
    else:
        ctrl = ctrl_mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    released = _ready_to_verify(ctrl_mod, ctrl, repo, head)
    (tmp_path / "ctl").mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "ctl"))
    monkeypatch.delenv(VAR, raising=False)

    def verify(argv):
        return ctrl.run_independent_milestone_verification(
            "feat-a", "M1", **_verify_kwargs(repo, argv, released["revision"]))

    return ctrl_mod, ctrl, repo, verify


def _record_argv(tmp_path: Path, end: str = "0") -> list[str]:
    script = tmp_path / "record.py"
    script.write_text(RECORD, encoding="utf-8")
    outside = tmp_path / "outside"
    outside.mkdir(exist_ok=True)
    (outside / "keep").write_text("keep")
    return [sys.executable, str(script), str(tmp_path / "root.txt"), str(outside), end]


def _recorded(tmp_path: Path) -> Path:
    text = (tmp_path / "root.txt").read_text()
    assert text, "the command got no temp root"
    return Path(text)


def _plant_shared_root(tmp_path: Path) -> tuple[Path, list[Path]]:
    """A fake shared temp directory holding old numbered directories, as other runs leave them."""
    shared = tmp_path / "shared"
    old = [shared / f"pytest-of-{getpass.getuser()}" / f"pytest-{n}" for n in range(8)]
    for directory in old:
        directory.mkdir(parents=True)
    return shared, old


def _probe(tmp_path: Path) -> tuple[list[str], Path]:
    probe = tmp_path / "probe"
    probe.mkdir()
    out = tmp_path / "tmp_path.txt"
    (probe / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    (probe / "test_probe.py").write_text(PROBE.format(out=str(out)), encoding="utf-8")
    return [sys.executable, "-B", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-c", str(probe / "pytest.ini"),
            "--rootdir", str(probe), str(probe / "test_probe.py")], out


def test_a_child_of_the_suite_stays_in_this_session(tmp_path, tmp_path_factory):
    shared, old = _plant_shared_root(tmp_path)
    argv, out = _probe(tmp_path)
    run = subprocess.run(argv, env={**os.environ, "TMPDIR": str(shared)}, capture_output=True, text=True, timeout=300)
    assert run.returncode == 0, run.stdout + run.stderr
    used = Path(out.read_text())
    assert not used.is_relative_to(shared.resolve())
    assert used.is_relative_to(tmp_path_factory.getbasetemp())
    assert [d for d in old if not d.is_dir()] == []


def test_a_verification_child_stays_in_a_private_root(tmp_path, rig, monkeypatch):
    _ctrl_mod, ctrl, repo, verify = rig
    shared, old = _plant_shared_root(tmp_path)
    monkeypatch.setenv("TMPDIR", str(shared))
    argv, out = _probe(tmp_path)
    verify(argv)
    used = Path(out.read_text())
    assert not used.is_relative_to(shared.resolve())
    assert used.is_relative_to((tmp_path / "ctl").resolve())
    assert not used.is_relative_to(repo.resolve())
    assert [d for d in old if not d.is_dir()] == []
    assert list((tmp_path / "ctl").iterdir()) == []
    with ctrl._connect() as conn:
        (row,) = conn.execute("SELECT command_argv_json FROM evidence_records").fetchall()
    assert json.loads(row[0]) == argv


@pytest.mark.parametrize("code", ["0", "3"], ids=["passes", "fails"])
def test_the_root_is_removed_and_links_are_not_followed(tmp_path, rig, code):
    ctrl_mod, ctrl, repo, verify = rig
    argv = _record_argv(tmp_path, code)
    if code == "0":
        verify(argv)
    else:
        with pytest.raises(ctrl_mod.ControllerError) as failed:
            verify(argv)
        assert failed.value.code == "verification_command_failed" and failed.value.exit_code == 3
    root = _recorded(tmp_path)
    assert root.parent == (tmp_path / "ctl").resolve()
    assert not os.path.lexists(root)
    assert (tmp_path / "outside" / "keep").read_text() == "keep"


def _kill_after_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run out the command's limit as soon as the sleeping script has written its record."""
    real_wait = ProcessSupervisor._wait_exit

    def wait_after_record(pid, timeout):
        end = time.monotonic() + 120
        while not (tmp_path / "root.txt").exists() and time.monotonic() < end:
            time.sleep(0.02)
        return real_wait(pid, 0.2)  # the script sleeps: this times out

    monkeypatch.setattr(ProcessSupervisor, "_wait_exit", staticmethod(wait_after_record))


@pytest.mark.skipif(not LINUX, reason="process groups are POSIX only")
def test_the_root_is_removed_when_the_command_is_killed_at_its_limit(tmp_path, rig, monkeypatch):
    _ctrl_mod, _ctrl, _repo, verify = rig
    _kill_after_record(tmp_path, monkeypatch)
    with pytest.raises(subprocess.TimeoutExpired):
        verify(_record_argv(tmp_path, "sleep"))
    assert not os.path.lexists(_recorded(tmp_path))
    assert (tmp_path / "outside" / "keep").read_text() == "keep"


@pytest.mark.parametrize("code", ["0", "3"], ids=["passes", "fails"])
def test_a_root_that_cannot_be_removed_changes_nothing_and_is_named(tmp_path, rig, monkeypatch, caplog, code):
    ctrl_mod, _ctrl, _repo, verify = rig

    def refuse(path, *args, **kwargs):
        raise PermissionError("planted")

    monkeypatch.setattr(shutil, "rmtree", refuse)
    with caplog.at_level(logging.WARNING, logger=verification.__name__):
        if code == "0":
            verify(_record_argv(tmp_path, code))
        else:
            with pytest.raises(ctrl_mod.ControllerError) as failed:
                verify(_record_argv(tmp_path, code))
            assert failed.value.code == "verification_command_failed"
    root = _recorded(tmp_path)
    assert root.is_dir()
    assert str(root) in caplog.text and "planted" in caplog.text


# argv: <record file> <directory the planted link points at>
LOCKED = """import os, pathlib, sys
root = pathlib.Path(os.environ["PYTEST_DEBUG_TEMPROOT"])
for name in ("readonly", "readonly/inner", "no-search"):
    (root / name).mkdir()
    (root / name / "f").write_text("x")
os.symlink(sys.argv[2], root / "readonly" / "link")
pathlib.Path(sys.argv[1]).write_text(str(root))
for name, mode in (("readonly/inner", 0o500), ("readonly", 0o500), ("no-search", 0o600)):
    os.chmod(root / name, mode)
"""

# argv: <record file>. "stuck" cannot be opened, so it cannot be made writable either.
STUCK = """import os, pathlib, sys
root = pathlib.Path(os.environ["PYTEST_DEBUG_TEMPROOT"])
for n in range(20):
    (root / f"d{n}").mkdir()
    (root / f"d{n}" / "f").write_text("x")
    (root / f"f{n}").write_text("x")
(root / "stuck").mkdir()
(root / "stuck" / "f").write_text("x")
pathlib.Path(sys.argv[1]).write_text(str(root))
os.chmod(root / "stuck", 0)
"""


def _unprivileged() -> None:
    if sys.platform == "win32" or os.geteuid() == 0:
        pytest.skip("needs POSIX directory permissions that bind this user")


def test_read_only_directories_left_by_the_command_are_removed(tmp_path, rig, caplog):
    _unprivileged()
    _ctrl_mod, _ctrl, _repo, verify = rig
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep").write_text("keep")
    outside.chmod(0o500)
    try:
        with caplog.at_level(logging.WARNING, logger=verification.__name__):
            verify([sys.executable, "-c", LOCKED, str(tmp_path / "root.txt"), str(outside)])
        assert not os.path.lexists(_recorded(tmp_path))
        assert outside.stat().st_mode & 0o777 == 0o500  # the link to it was not followed
        assert (outside / "keep").read_text() == "keep"
        assert caplog.text == ""
    finally:
        outside.chmod(0o700)


def test_what_cannot_be_removed_stays_alone_and_is_named(tmp_path, rig, caplog):
    _unprivileged()
    _ctrl_mod, _ctrl, _repo, verify = rig
    with caplog.at_level(logging.WARNING, logger=verification.__name__):
        verify([sys.executable, "-c", STUCK, str(tmp_path / "root.txt")])
    root = _recorded(tmp_path)
    try:
        assert os.listdir(root) == ["stuck"]
        assert str(root) in caplog.text and "PermissionError" in caplog.text and "stuck" in caplog.text
    finally:
        (root / "stuck").chmod(0o700)


@pytest.mark.skipif(not LINUX, reason="the run row is written on Linux only")
@pytest.mark.parametrize("end", ["0", "sleep"], ids=["returns", "killed-at-its-limit"])
def test_an_interrupt_during_the_removal_leaves_no_run_row(tmp_path, rig, monkeypatch, end):
    _ctrl_mod, ctrl, _repo, verify = rig
    rows_at_removal = []

    def rows():
        with ctrl._connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM verification_runs").fetchone()[0]

    def interrupted(root, identity):
        rows_at_removal.append(rows())
        raise KeyboardInterrupt

    monkeypatch.setattr(verification, "_remove_temp_root", interrupted)
    if end == "sleep":
        _kill_after_record(tmp_path, monkeypatch)
    with pytest.raises(KeyboardInterrupt):
        verify(_record_argv(tmp_path, end))
    assert rows_at_removal == [1]  # the row was there while the command's temp root was being removed
    assert rows() == 0


def test_a_removal_that_hangs_does_not_hold_the_verification(tmp_path, rig, monkeypatch, caplog):
    _ctrl_mod, _ctrl, _repo, verify = rig
    release, done = threading.Event(), threading.Event()
    real_rmtree = shutil.rmtree

    def hang(path, *args, **kwargs):
        release.wait(120)
        real_rmtree(path, *args, **kwargs)
        done.set()

    monkeypatch.setattr(shutil, "rmtree", hang)
    monkeypatch.setattr(verification, "_TEMP_REMOVAL_TIMEOUT", 0.1)
    try:
        with caplog.at_level(logging.WARNING, logger=verification.__name__):
            verify(_record_argv(tmp_path))
        assert not done.is_set()
        assert str(_recorded(tmp_path)) in caplog.text
    finally:
        release.set()
        assert done.wait(60)


@pytest.mark.skipif(sys.platform == "win32", reason="symlinks and rename over a directory are POSIX")
@pytest.mark.parametrize("swap", [
    "os.rmdir(root); os.symlink(victim, root)",
    "os.rmdir(root); os.rename(victim, root)",
], ids=["link", "another-directory"])
def test_a_replaced_root_is_left_alone(tmp_path, rig, caplog, swap):
    _ctrl_mod, _ctrl, _repo, verify = rig
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep").write_text("keep")
    script = (f"import os, pathlib\nroot = os.environ['{VAR}']\nvictim = {str(victim)!r}\n"
              f"pathlib.Path({str(tmp_path / 'root.txt')!r}).write_text(root)\n{swap}\n")
    with caplog.at_level(logging.WARNING, logger=verification.__name__):
        verify([sys.executable, "-c", script])
    root = _recorded(tmp_path)
    assert (root / "keep").read_text() == "keep"
    assert str(root) in caplog.text


@pytest.mark.parametrize("fault", ["inside-worktree", "cannot-create"])
def test_without_a_usable_root_the_command_runs_as_before(tmp_path, rig, monkeypatch, caplog, fault):
    ctrl_mod, _ctrl, repo, verify = rig
    if fault == "inside-worktree":
        monkeypatch.setattr(tempfile, "tempdir", str(repo))
    else:
        def refuse(*args, **kwargs):
            raise OSError("no space")

        monkeypatch.setattr(tempfile, "mkdtemp", refuse)
    argv = _record_argv(tmp_path, "3")
    with caplog.at_level(logging.WARNING, logger=verification.__name__):
        with pytest.raises(ctrl_mod.ControllerError) as failed:
            verify(argv)
    assert failed.value.code == "verification_command_failed"
    assert (tmp_path / "root.txt").read_text() == ""
    assert not list(repo.glob("apipe-vt-*"))
    assert "temporary directory" in caplog.text


def test_a_value_in_the_check_environment_is_kept(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "mkdtemp", lambda *a, **k: pytest.fail("made a root that is not used"))
    env = {VAR: str(tmp_path / "theirs")}
    with verification._child_temp_root(env, str(tmp_path / "repo")) as child:
        assert child == {VAR: str(tmp_path / "theirs")}


@pytest.mark.skipif(sys.platform == "win32", reason="env is POSIX")
def test_a_value_set_by_the_check_command_wins(tmp_path, rig):
    _ctrl_mod, _ctrl, _repo, verify = rig
    theirs = tmp_path / "theirs"
    theirs.mkdir()
    verify(["env", f"{VAR}={theirs}", *_record_argv(tmp_path)])
    assert _recorded(tmp_path) == theirs
    assert (theirs / "made" / "f").is_file()  # not ours, so not removed
    assert list((tmp_path / "ctl").iterdir()) == []
