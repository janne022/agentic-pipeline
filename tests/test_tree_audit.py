"""The audit that fails a test writing into the real source tree (#680)."""
from __future__ import annotations

import getpass
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

import conftest
import tree_audit
from tree_audit import TreeAudit

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent


@pytest.fixture
def audit(tmp_path: Path) -> TreeAudit:
    for name in ("src", ".apipe"):
        (tmp_path / name).mkdir()
    return TreeAudit(tmp_path)


def test_write_and_delete_are_recorded(audit: TreeAudit, tmp_path: Path) -> None:
    probe = tmp_path / "src" / "probe.py"
    audit.hook("open", (str(probe), "w", 0))
    audit.hook("open", (str(probe), None, os.O_WRONLY | os.O_CREAT))
    audit.hook("os.remove", (str(probe), -1))
    audit.hook("os.rename", (str(tmp_path / "out"), str(probe), -1, -1))
    audit.hook("os.mkdir", (str(tmp_path / "src" / "new"), 0o777, -1))
    assert audit.drain() == [
        "open src/probe.py", "os.remove src/probe.py", "os.rename src/probe.py", "os.mkdir src/new",
    ]
    assert audit.drain() == []


def test_reads_caches_and_other_places_are_not_recorded(audit: TreeAudit, tmp_path: Path) -> None:
    audit.hook("open", (str(tmp_path / "src" / "a.py"), "r", os.O_RDONLY))
    audit.hook("open", (str(tmp_path / "src" / "__pycache__" / "a.pyc"), "wb", 0))
    audit.hook("open", (str(tmp_path / ".apipe" / "graph" / "store"), "w", 0))
    audit.hook("open", (str(tmp_path / "elsewhere.txt"), "w", 0))
    audit.hook("open", (3, "w", 0))
    audit.hook("os.mkdir", (str(tmp_path / "src"), 0o777, -1))
    audit.hook("os.remove", ("a.py", 7))
    assert audit.drain() == []


def test_the_suite_fails_a_test_that_writes_into_the_real_tree() -> None:
    # Raise the audit event only: nothing is written.
    real = Path(__file__).resolve().parents[1] / "src" / "never_written.py"
    sys.audit("open", str(real), "w", 0)
    with pytest.raises(pytest.fail.Exception, match="open src/never_written.py"):
        conftest._fail_on_tree_writes()


def _child_env() -> dict[str, str]:
    # CI and BUILD_NUMBER stop pytest from shortening its summary lines.
    env = {k: v for k, v in os.environ.items()
           if (not k.startswith("PYTEST_") or k == "PYTEST_DEBUG_TEMPROOT")  # the session's, #859
           and k not in ("CI", "BUILD_NUMBER")}
    env["PYTHONPATH"] = os.pathsep.join([str(TESTS), str(REPO / "src")])
    return env


# --- writes after the last test --------------------------------------------------

# Raises the audit event only, in a teardown: nothing is written.
LATE = """import sys
import pytest

@pytest.fixture(scope={scope!r})
def late():
    yield
    sys.audit("open", {path!r}, "w", 0)

def test_one(late):
    {body}
"""


def _run_late(tmp_path: Path, source: str, extra: list[str], **env: str) -> str:
    """Run ``source`` as a test file under this repository's conftest.py; the run must fail.

    The child gets its own base temporary directory. Without one, a child with ``-n`` takes
    the next numbered directory under the user's shared pytest root and, when it exits,
    deletes the old ones: whole suite runs left by others, which can take minutes.
    """
    (tmp_path / "test_late.py").write_text(source, encoding="utf-8")
    (tmp_path / "pytest.ini").write_text("[pytest]\n", encoding="utf-8")
    run = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "conftest", "-p", "no:cacheprovider",
         "-c", "pytest.ini", "--rootdir", ".", "--basetemp", "basetemp", "test_late.py", *extra],
        cwd=tmp_path, env={**_child_env(), **env}, capture_output=True, text=True, timeout=300,
    )
    assert run.returncode == 1, run.stdout + run.stderr
    return run.stdout


def _reports(out: str, message: str) -> int:
    """How often ``message`` is reported; the summary at the end only repeats the reports."""
    return out.partition("short test summary info")[0].count(message)


@pytest.mark.parametrize("scope,extra", [("module", []), ("session", []), ("session", ["-n", "1"])])
def test_a_write_after_the_last_test_fails_the_run(tmp_path: Path, scope: str, extra: list[str]) -> None:
    probe = str(REPO / "src" / "never_written.py")
    out = _run_late(tmp_path, LATE.format(scope=scope, path=probe, body="pass"), extra)
    assert _reports(out, "open src/never_written.py") == 1, out
    assert "earlier test" in out


def test_the_child_run_does_not_clean_up_other_runs(tmp_path: Path) -> None:
    root = tmp_path / "temproot"
    old = [root / f"pytest-of-{getpass.getuser()}" / f"pytest-{n}" for n in range(8)]
    for directory in old:
        directory.mkdir(parents=True)
    source = LATE.format(scope="session", path=str(REPO / "src" / "never_written.py"), body="pass")
    _run_late(tmp_path, source, ["-n", "1"], PYTEST_DEBUG_TEMPROOT=str(root))
    assert [d for d in old if not d.is_dir()] == []


@pytest.mark.parametrize("extra", [[], ["-n", "1"]])
def test_a_write_of_the_last_test_is_reported_once(tmp_path: Path, extra: list[str]) -> None:
    """The test's own check and the check after the last test do not report a write twice."""
    probe, body = (str(REPO / "src" / n) for n in ("never_written.py", "in_the_body.py"))
    source = LATE.format(scope="function", path=probe, body=f'sys.audit("open", {body!r}, "w", 0)')
    out = _run_late(tmp_path, source, extra)
    assert _reports(out, "open src/in_the_body.py") == 1, out
    assert _reports(out, "open src/never_written.py") == 1, out


# --- real operations, on a tree in tmp_path --------------------------------------


def _record(tmp_path: Path, code: str) -> list[str]:
    """Run ``code`` in a process whose audit watches ``tmp_path / "tree"``; return what it saw."""
    for name in ("tree/src", "tree/docs", "outside"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    (tmp_path / "outside" / "a.txt").write_text("a", encoding="utf-8")
    script = (
        "import json, os, shutil, sys\nfrom tree_audit import TreeAudit\n"
        "base = sys.argv[1]\ntree = os.path.join(base, 'tree')\n"
        "outside = os.path.join(base, 'outside')\nsource = os.path.join(outside, 'a.txt')\n"
        "audit = TreeAudit(tree)\naudit.install()\n" + code + "\nprint(json.dumps(audit.drain()))\n"
    )
    run = subprocess.run([sys.executable, "-c", script, str(tmp_path)], env=_child_env(),
                         capture_output=True, text=True, timeout=120)
    assert run.returncode == 0, run.stderr
    assert run.stderr == ""  # an error in a finalizer is only printed
    return json.loads(run.stdout.splitlines()[-1])


def _symlink(target: Path, link: Path) -> None:
    link.parent.mkdir(parents=True, exist_ok=True)
    try:
        link.symlink_to(target, target_is_directory=target.is_dir())
    except OSError as e:
        pytest.skip(f"cannot create a symlink here: {e}")


def test_a_write_through_a_symlink_into_the_tree_is_seen(tmp_path: Path) -> None:
    (tmp_path / "tree" / "src").mkdir(parents=True)
    (tmp_path / "tree" / "src" / "there.py").write_text("", encoding="utf-8")
    _symlink(tmp_path / "tree" / "src", tmp_path / "outside" / "dir")
    _symlink(tmp_path / "tree" / "src" / "there.py", tmp_path / "outside" / "file")
    seen = _record(tmp_path, "open(os.path.join(outside, 'dir', 'new.py'), 'w').close()\n"
                             "open(os.path.join(outside, 'file'), 'a').close()\n"
                             "os.remove(os.path.join(outside, 'dir', 'new.py'))")
    assert seen == ["open src/new.py", "open src/there.py", "os.remove src/new.py"]


def test_a_symlink_itself_is_not_its_target(tmp_path: Path) -> None:
    """Removing or renaming a link changes the link, not its target. A write by a name inside a
    watched directory is recorded even through a link that leaves the tree: the audit that read
    names only as text saw it, and a test must not reach outside by way of the tree."""
    (tmp_path / "tree" / "src").mkdir(parents=True)
    (tmp_path / "outside").mkdir()
    _symlink(tmp_path / "tree" / "src", tmp_path / "outside" / "dir")
    _symlink(tmp_path / "outside", tmp_path / "tree" / "docs" / "out")
    seen = _record(tmp_path, "open(os.path.join(tree, 'docs', 'out', 'b.txt'), 'w').close()\n"
                             "os.rename(os.path.join(outside, 'dir'), os.path.join(outside, 'moved'))\n"
                             "os.remove(os.path.join(outside, 'moved'))")
    assert seen == ["open docs/out/b.txt"]


def test_a_write_into_a_watched_directory_that_is_a_link_is_seen(tmp_path: Path) -> None:
    (tmp_path / "tree").mkdir()
    (tmp_path / "outside").mkdir()
    _symlink(tmp_path / "outside", tmp_path / "tree" / "scripts")
    seen = _record(tmp_path, "open(os.path.join(tree, 'scripts', 'new.py'), 'w').close()\n"
                             "os.remove(os.path.join(tree, 'scripts', 'new.py'))")
    assert seen == ["open scripts/new.py", "os.remove scripts/new.py"]


@pytest.mark.parametrize("name,answer,event,args", [
    ("abspath", "elsewhere", "open", ("src/new", "w", 0)),
    ("isdir", True, "os.mkdir", ("src/new", 0o777, -1)),
])
def test_patching_os_path_does_not_hide_a_write(
    audit: TreeAudit, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    name: str, answer: object, event: str, args: tuple,
) -> None:
    path = str(tmp_path / args[0])
    with monkeypatch.context() as patch:
        patch.setattr(os.path, name, lambda *a, **k: answer)
        audit.hook(event, (path, *args[1:]))
    assert audit.drain() == [f"{event} src/new"]


def test_patching_realpath_does_not_hide_a_write_through_a_link(
    audit: TreeAudit, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    link = tmp_path / "way_in"
    _symlink(tmp_path / "src", link)
    elsewhere = str(tmp_path / "elsewhere")
    with monkeypatch.context() as patch:
        patch.setattr(os.path, "realpath", lambda *a, **k: elsewhere)
        audit.hook("open", (str(link / "new"), "w", 0))
    assert audit.drain() == ["open src/new"]


def test_the_windows_copy_event_is_recorded(audit: TreeAudit, tmp_path: Path) -> None:
    audit.hook("_winapi.CopyFile2", (str(tmp_path / "a"), str(tmp_path / "src" / "a"), 0))
    audit.hook("_winapi.CopyFile2", (str(tmp_path / "src" / "a"), str(tmp_path / "b"), 0))
    assert audit.drain() == ["_winapi.CopyFile2 src/a"]


@pytest.mark.skipif(sys.platform != "win32", reason="Windows path forms and copy")
def test_copy2_other_case_and_extended_length_paths_are_seen(tmp_path: Path) -> None:
    seen = _record(tmp_path, "shutil.copy2(source, os.path.join(tree, 'src', 'copied'))\n"
                             "open(os.path.join(tree.upper(), 'SRC', 'upper'), 'w').close()\n"
                             "long = chr(92) * 2 + '?' + chr(92) + os.path.join(tree, 'src', 'long')\n"
                             "open(long, 'w').close()")
    assert [s.split(" ", 1)[1].lower() for s in seen] == ["src/copied", "src/upper", "src/long"]


def test_a_path_the_audit_cannot_resolve_does_not_break_the_caller(
    audit: TreeAudit, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An audit hook that raises fails the operation it watches."""
    def boom(*args: object, **kwargs: object) -> str:
        raise OSError("patched by the test under watch")

    monkeypatch.setattr(tree_audit, "_realpath", boom)
    audit.hook("open", (str(tmp_path / "src" / "a"), "w", 0))
    assert audit.drain() == ["open src/a"]
    audit.hook("open", ("a\0b", "w", 0))
    assert audit.drain() == []


@pytest.mark.parametrize("name,event,args", [
    ("_isdir", "os.mkdir", ("src/a", 0o777, -1)),
    ("_abspath", "open", ("src/a", "w", 0)),
])
def test_the_hook_never_raises(
    audit: TreeAudit, monkeypatch: pytest.MonkeyPatch, name: str, event: str, args: tuple,
) -> None:
    def boom(*a: object, **k: object) -> str:
        raise RuntimeError("patched by the test under watch")

    monkeypatch.setattr(tree_audit, name, boom)
    audit.hook(event, args)


def test_writes_from_threads_and_at_shutdown_go_through(tmp_path: Path) -> None:
    seen = _record(tmp_path, """import threading
def write(name):
    open(os.path.join(tree, 'src', name), 'w').close()
threads = [threading.Thread(target=write, args=(str(i),)) for i in range(20)]
[t.start() for t in threads]
[t.join() for t in threads]
class Late:
    def __del__(self, open=open, path=os.path.join(tree, 'src', 'late')):
        open(path, 'w').close()
keep = Late()""")
    assert len(seen) == 20
    assert (tmp_path / "tree" / "src" / "late").is_file()
