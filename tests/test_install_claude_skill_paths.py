"""Path shapes under `.claude/skills` that must neither crash an install nor lead a write out
of the target (#335): what cannot be written safely is kept, named, and the install finishes."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import guard_hook, install_claude
from agentic_pipeline.cli import main

SKILLS = ".claude/skills"
UNIT = f"{SKILLS}/testing-unit"
UNIT_MD = f"{UNIT}/SKILL.md"
INIT = f"{SKILLS}/pipeline-init"
REFS = f"{INIT}/references"
OTHER_MD = f"{SKILLS}/testing-security/SKILL.md"


@pytest.fixture
def target(tmp_path: Path) -> Path:
    repo = tmp_path / "target"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


@pytest.fixture
def outside(tmp_path: Path) -> Path:
    folder = tmp_path / "outside"
    folder.mkdir()
    return folder


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(install_claude, "build_snapshot", lambda _target: None)
    monkeypatch.setattr(install_claude.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setenv("APIPE_HOME", str(guard_hook.pipeline_root()))


def install(target: Path, *extra: str) -> int:
    return main(["install", "claude", "--repo", str(target), *extra])


def doctor(target: Path) -> int:
    return main(["install", "doctor", "--harness", "claude", "--repo", str(target)])


def tree(folder: Path) -> dict[str, bytes]:
    return {p.relative_to(folder).as_posix(): p.read_bytes() if p.is_file() else b""
            for p in folder.rglob("*")}


def file_at(path: Path, data: bytes = b"mine\n") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def link(path: Path, to: Path, *, folder: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.symlink(to, path, target_is_directory=folder)
    except OSError as exc:
        pytest.skip(f"this platform cannot create links: {exc}")


def junction(path: Path, to: Path) -> None:
    winapi = pytest.importorskip("_winapi")
    if not hasattr(winapi, "CreateJunction"):
        pytest.skip("junctions are a Windows thing")
    path.parent.mkdir(parents=True, exist_ok=True)
    winapi.CreateJunction(str(to), str(path))


# name -> (make the shape, the path the output must name)
SHAPES = {
    "file-as-skill-folder": (lambda t, o: file_at(t / UNIT), UNIT),
    "file-as-skills-folder": (lambda t, o: file_at(t / SKILLS), SKILLS),
    "file-as-references": (lambda t, o: file_at(t / REFS), REFS),
    "folder-as-skill-file": (lambda t, o: (t / UNIT_MD).mkdir(parents=True), UNIT_MD),
    "dangling-skills-folder": (lambda t, o: link(t / SKILLS, o / "gone", folder=True), SKILLS),
    "dangling-skill-folder": (lambda t, o: link(t / UNIT, o / "gone", folder=True), UNIT),
    "dangling-skill-file": (lambda t, o: link(t / UNIT_MD, o / "created.md"), UNIT_MD),
    "linked-skills-folder": (lambda t, o: link(t / SKILLS, o, folder=True), SKILLS),
    "linked-skill-folder": (lambda t, o: link(t / UNIT, o, folder=True), UNIT),
    "linked-references": (lambda t, o: link(t / REFS, o, folder=True), REFS),
    "linked-skill-file": (lambda t, o: (file_at(o / "mine.md"), link(t / UNIT_MD, o / "mine.md")),
                          UNIT_MD),
    "skill-file-linked-to-folder": (lambda t, o: link(t / UNIT_MD, o, folder=True), UNIT_MD),
    "link-loop": (lambda t, o: link(t / UNIT, t / UNIT, folder=True), UNIT),
    "junction-skills-folder": (lambda t, o: junction(t / SKILLS, o), SKILLS),
    "junction-skill-folder": (lambda t, o: junction(t / UNIT, o), UNIT),
    "junction-references": (lambda t, o: junction(t / REFS, o), REFS),
}


@pytest.mark.parametrize("extra", [(), ("--force",)], ids=["plain", "force"])
@pytest.mark.parametrize("shape", SHAPES)
def test_a_path_that_cannot_be_written_is_kept_and_the_install_finishes(
        target, outside, capsys, shape, extra):
    make, named = SHAPES[shape]
    make(target, outside)
    before = tree(outside)
    assert install(target, *extra) == 0
    out = capsys.readouterr().out
    assert f"note: kept {named}, which is " in out
    assert tree(outside) == before, "the install wrote outside the target"
    assert (target / ".apipe" / "station.json").is_file()
    assert (target / ".apipe" / "pipeline" / "run_gate.py").is_file()
    if named != SKILLS:
        assert (target / OTHER_MD).is_file()  # the other skills still arrive
    proposed = target / ".apipe" / "pipeline.yaml.proposed"
    (target / ".apipe" / "pipeline.yaml").write_bytes(proposed.read_bytes())
    assert install(target, *extra) == 0
    capsys.readouterr()
    code = doctor(target)
    out = capsys.readouterr().out
    assert code == 0, out
    assert f"note: kept {named}, which is " in out
    assert "finding:" not in out
    if named == SKILLS:  # `--design` cannot install there either, so it is not advised
        assert "design skills not installed" not in out
    assert tree(outside) == before


def test_a_blocked_folder_is_not_written_at_all_and_comes_back_when_fixed(target, capsys):
    file_at(target / REFS)
    assert install(target) == 0
    out = capsys.readouterr().out
    assert not (target / INIT / "SKILL.md").exists()
    assert "SKILL.md" in out.split(f"note: kept {REFS}", 1)[1].splitlines()[0]
    (target / REFS).unlink()
    assert install(target) == 0
    assert (target / INIT / "SKILL.md").is_file() and (target / REFS / "graph.md").is_file()


def test_a_linked_claude_folder_gets_no_skills(target, outside, capsys):
    """Settings and roles go through the link as before; skills do not."""
    link(target / ".claude", outside, folder=True)
    assert install(target) == 0
    assert "note: kept .claude, which is a link" in capsys.readouterr().out
    assert not (outside / "skills").exists()


def stale(target: Path, monkeypatch) -> None:
    """An install by an older station: UNIT_MD is outdated and still untouched."""
    current = install_claude.skill_files
    with monkeypatch.context() as m:
        m.setattr(install_claude, "skill_files",
                  lambda root=None: {**current(root), UNIT_MD: (b"older shipped\n", True)})
        assert install(target) == 0


def read_only(path: Path) -> None:
    path.chmod(stat.S_IREAD)
    if os.access(path, os.W_OK):
        pytest.skip("this user can write read-only files")


@pytest.mark.parametrize("extra", [(), ("--force",)], ids=["plain", "force"])
def test_a_read_only_outdated_skill_file_is_kept(target, monkeypatch, capsys, extra):
    stale(target, monkeypatch)
    read_only(target / UNIT_MD)
    capsys.readouterr()
    try:
        assert install(target, *extra) == 0
        assert f"note: kept {UNIT_MD}, which is read-only" in capsys.readouterr().out
        assert (target / UNIT_MD).read_bytes() == b"older shipped\n"
    finally:
        (target / UNIT_MD).chmod(stat.S_IREAD | stat.S_IWRITE)


def test_a_read_only_current_skill_file_is_left_alone_silently(target, capsys):
    assert install(target) == 0
    read_only(target / UNIT_MD)
    capsys.readouterr()
    try:
        assert install(target) == 0
        assert "note: kept" not in capsys.readouterr().out
    finally:
        (target / UNIT_MD).chmod(stat.S_IREAD | stat.S_IWRITE)


def test_an_outdated_hard_link_is_not_written_through(target, outside, monkeypatch, capsys):
    stale(target, monkeypatch)
    try:
        os.link(target / UNIT_MD, outside / "shared.md")
    except OSError as exc:
        pytest.skip(f"this platform cannot create hard links: {exc}")
    capsys.readouterr()
    assert install(target) == 0
    assert f"note: kept {UNIT_MD}, which is a hard link" in capsys.readouterr().out
    assert (outside / "shared.md").read_bytes() == b"older shipped\n"


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
def test_a_skill_folder_without_write_permission_is_kept(target, capsys):
    folder = target / UNIT
    folder.mkdir(parents=True)
    folder.chmod(0o555)
    try:
        if os.access(folder, os.W_OK):
            pytest.skip("this user can write read-only folders")
        assert install(target) == 0
        assert f"note: kept {UNIT}, which is read-only" in capsys.readouterr().out
    finally:
        folder.chmod(0o755)


@pytest.mark.skipif(os.name == "nt", reason="POSIX permission bits")
@pytest.mark.parametrize("rel", [UNIT_MD, UNIT], ids=["file", "folder"])
def test_an_unreadable_skill_path_is_kept(target, capsys, rel):
    assert install(target) == 0
    path = target / rel
    mode = path.stat().st_mode
    path.chmod(0)
    try:
        if os.access(path, os.R_OK):
            pytest.skip("this user can read anything")
        capsys.readouterr()
        assert install(target) == 0
        assert f"note: kept {UNIT_MD}, which is not readable" in capsys.readouterr().out
    finally:
        path.chmod(mode)


def test_a_write_that_still_fails_is_reported_and_the_install_finishes(target, monkeypatch, capsys):
    real = Path.write_bytes

    def write(self: Path, data) -> int:
        if self.as_posix().endswith(UNIT_MD):
            raise PermissionError("locked by another program")
        return real(self, data)

    monkeypatch.setattr(Path, "write_bytes", write)
    assert install(target) == 0
    assert f"warning: skill file not written: {UNIT_MD}" in capsys.readouterr().err
    assert (target / ".apipe" / "pipeline" / "run_gate.py").is_file()
    record = (target / ".apipe" / "station.json").read_text(encoding="utf-8")
    assert OTHER_MD in record and UNIT_MD not in record


def test_a_dry_run_names_a_blocked_path_and_writes_nothing(target, capsys):
    file_at(target / SKILLS)
    assert install(target, "--dry-run") == 0
    assert f"note: kept {SKILLS}, which is " in capsys.readouterr().out
    assert not (target / ".apipe").exists()


def test_a_folder_kept_for_one_file_names_what_is_missing_from_it(target, capsys):
    file_at(target / INIT / "SKILL.md")
    assert install(target) == 0
    line = next(ln for ln in capsys.readouterr().out.splitlines() if f"kept your own {INIT}" in ln)
    shutil.rmtree(target / INIT)
    assert install(target) == 0
    for path in (target / REFS).glob("*.md"):
        assert f"references/{path.name}" in line.split("missing from it:", 1)[1]


# Reparse points made by hand, which needs no rights: (tag, data) as Windows stores them.
LX_SYMLINK = (0xA000001D, b"\x02\x00\x00\x00mine.md")  # what WSL creates; a name surrogate
# no program follows this from a file call, so reading it raises WinError 1920
APP_EXEC_LINK = (0x8000001B, b"\x03\x00\x00\x00" + b"\0" * 8)
VENDORED_MD = f"{SKILLS}/animation-vocabulary/SKILL.md"


def reparse_point(path: Path, tag: int, data: bytes) -> None:
    import ctypes
    from ctypes import wintypes

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    # GENERIC_WRITE, OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT
    handle = kernel32.CreateFileW(str(path), 0x40000000, 0, None, 3, 0x00200000, None)
    assert handle != wintypes.HANDLE(-1).value, ctypes.get_last_error()
    buf = tag.to_bytes(4, "little") + len(data).to_bytes(2, "little") + b"\0\0" + data
    done = wintypes.DWORD()
    try:
        ok = kernel32.DeviceIoControl(  # FSCTL_SET_REPARSE_POINT
            wintypes.HANDLE(handle), 0x000900A4, buf, len(buf), None, 0,
            ctypes.byref(done), None)
        error = ctypes.get_last_error()
    finally:
        kernel32.CloseHandle(wintypes.HANDLE(handle))
    if not ok:
        pytest.skip(f"this file system cannot hold the reparse point: {error}")


@pytest.mark.skipif(os.name != "nt", reason="Windows reparse points")
@pytest.mark.parametrize("rel", [UNIT_MD, VENDORED_MD], ids=["first-party", "vendored"])
@pytest.mark.parametrize("point, what", [(LX_SYMLINK, "a link"), (APP_EXEC_LINK, "not readable")],
                         ids=["wsl-symlink", "unreadable"])
def test_a_reparse_point_as_skill_file_is_kept(target, capsys, point, what, rel):
    reparse_point(target / rel, *point)
    for extra in ((), ("--force",)):
        assert install(target, *extra) == 0
        out = capsys.readouterr().out
        if rel == UNIT_MD:
            assert f"note: kept {UNIT_MD}, which is {what}" in out
        assert os.lstat(target / rel).st_reparse_tag == point[0]
    proposed = target / ".apipe" / "pipeline.yaml.proposed"
    (target / ".apipe" / "pipeline.yaml").write_bytes(proposed.read_bytes())
    assert install(target) == 0
    capsys.readouterr()
    code = doctor(target)
    out = capsys.readouterr().out
    assert code == 0, out
    if rel == UNIT_MD:
        assert f"note: kept {UNIT_MD}, which is {what}" in out


@pytest.mark.skipif(os.name != "nt", reason="Windows reparse tags")
def test_a_reparse_tag_that_is_no_name_surrogate_stays_a_normal_file(target, monkeypatch, capsys):
    """A OneDrive placeholder needs a cloud filter to make, so its lstat result is simulated."""
    assert install(target) == 0
    (target / UNIT_MD).write_bytes(b"mine\n")
    real = os.lstat

    def lstat(path, *args, **kwargs):
        st = real(path, *args, **kwargs)
        if not Path(path).as_posix().endswith(UNIT_MD):
            return st
        return type("Placeholder", (), {"st_mode": st.st_mode,
                                        "st_reparse_tag": 0x9000001A})()  # IO_REPARSE_TAG_CLOUD

    monkeypatch.setattr(install_claude.os, "lstat", lstat)
    capsys.readouterr()
    assert install(target) == 0
    out = capsys.readouterr().out
    assert f"kept your own {UNIT}" in out and "which is a link" not in out


@pytest.mark.skipif(os.name != "nt", reason="WinError 1920")
def test_a_path_that_lstat_reads_and_stat_cannot_is_kept(target, monkeypatch, capsys):
    """A real APP_EXEC_LINK fails at lstat already, so the later failure is simulated."""
    assert install(target) == 0
    real = os.stat
    refused = (target.resolve() / UNIT_MD).as_posix()

    def refuse(path, *args, **kwargs):
        if (kwargs.get("follow_symlinks", True) and isinstance(path, (str, os.PathLike))
                and Path(path).as_posix() == refused):
            raise OSError(22, "The file cannot be accessed by the system", str(path), 1920)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os, "stat", refuse)
    capsys.readouterr()
    assert install(target) == 0
    assert f"note: kept {UNIT_MD}, which is not readable" in capsys.readouterr().out
    doctor(target)
    assert f"note: kept {UNIT_MD}, which is not readable" in capsys.readouterr().out
