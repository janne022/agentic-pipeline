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
from agentic_pipeline.init import propose_manifest_yaml
from agentic_pipeline.manifest import DEFAULT_GATE_WHEEL_URL, GateSource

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


def test_a_linked_claude_folder_gets_no_skills(target, capsys):
    """Settings and roles go through a link that stays in the target; skills do not.
    One that leads outside is refused (test_install_links_outside)."""
    store = target / "store"
    store.mkdir()
    link(target / ".claude", store, folder=True)
    assert install(target) == 0
    assert "note: kept .claude, which is a link" in capsys.readouterr().out
    assert (store / "settings.json").is_file() and not (store / "skills").exists()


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
    real = os.replace

    def replace(src, dst) -> None:  # every file is written by a replace
        if Path(dst).as_posix().endswith(UNIT_MD):
            raise PermissionError(13, "locked by another program", str(src))
        real(src, dst)

    monkeypatch.setattr(os, "replace", replace)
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


# Directories the install needs: it stops before its first write when one cannot be used.
def snapshot(folder: Path) -> dict[str, object]:
    """Every entry below `folder`, links and reparse points not followed."""
    out: dict[str, object] = {}
    for base, dirs, files in os.walk(folder):
        for name in (*dirs, *files):
            path = Path(base) / name
            rel = path.relative_to(folder).as_posix()
            try:
                st = os.lstat(path)
            except OSError:
                out[rel] = "unreadable"
                continue
            tag = getattr(st, "st_reparse_tag", 0)
            plain = stat.S_ISREG(st.st_mode) and not tag
            out[rel] = path.read_bytes() if plain else (stat.S_IFMT(st.st_mode), tag)
    return out


def dangling_junction(path: Path, to: Path) -> None:
    to.mkdir()
    junction(path, to)
    to.rmdir()


def wsl_link(path: Path) -> None:
    if os.name != "nt":
        pytest.skip("Windows reparse points: a symlink WSL created")
    reparse_point(path, *LX_SYMLINK)


DIR_SHAPES = {
    "file": lambda p, o: file_at(p),
    "dangling-link": lambda p, o: link(p, o / "gone", folder=True),
    "link-to-a-file": lambda p, o: (file_at(o / "f"), link(p, o / "f")),
    "link-loop": lambda p, o: link(p, p, folder=True),
    "dangling-junction": lambda p, o: dangling_junction(p, o / "gone"),
    "wsl-symlink": lambda p, o: wsl_link(p),
}
AGENTS = install_claude.AGENTS_DIR
NEEDED = {
    "claude": os.path.dirname(AGENTS),
    "agents": AGENTS,
    "apipe": ".apipe",
    "ladder": ".apipe/pipeline",
    "github": ".github",
    "workflows": ".github/workflows",
}


def commit_a_manifest(target: Path, gate_source=None) -> None:
    """A workflow is written only for a target that has a manifest."""
    file_at(target / ".apipe" / "pipeline.yaml",
            propose_manifest_yaml(target, gate_source).encode("utf-8"))


@pytest.mark.parametrize("extra", [(), ("--force",), ("--design",), ("--dry-run",)],
                         ids=["plain", "force", "design", "dry-run"])
@pytest.mark.parametrize("shape", DIR_SHAPES)
@pytest.mark.parametrize("needed", NEEDED)
def test_an_unusable_needed_directory_stops_the_install_before_any_write(
        target, outside, capsys, needed, shape, extra):
    rel = NEEDED[needed]
    if needed == "workflows":
        commit_a_manifest(target)
    (target / rel).parent.mkdir(parents=True, exist_ok=True)
    DIR_SHAPES[shape](target / rel, outside)
    before, beyond = snapshot(target), snapshot(outside)
    assert install(target, *extra) == 2
    err = capsys.readouterr().err
    assert f"{target.resolve() / rel} is " in err and "nothing was written" in err
    assert snapshot(target) == before
    assert snapshot(outside) == beyond


def test_a_directory_the_install_does_not_need_does_not_stop_it(target, capsys):
    """No manifest means no workflow; release gates mean no vendored ladder."""
    file_at(target / NEEDED["workflows"])
    assert install(target) == 0
    (target / NEEDED["workflows"]).unlink()
    shutil.rmtree(target / ".apipe")
    commit_a_manifest(target, GateSource(mode="release", version="1.2.3", sha256="a" * 64,
                                         url=DEFAULT_GATE_WHEEL_URL.format(version="1.2.3")))
    file_at(target / NEEDED["ladder"])
    assert install(target) == 0, capsys.readouterr().err


# Design files: a link that works is followed; what cannot be used is kept and named.
DESIGN_POINTS = {
    "agent": f"{AGENTS}/designer.md",
    "vendored": VENDORED_MD,
    "parent": f"{SKILLS}/impeccable",
    "skill-md": f"{SKILLS}/impeccable/SKILL.md",
}
SCRIPT = f"{SKILLS}/impeccable/scripts/impeccable"
INCOMPLETE = "design workflow incomplete"
WSL_LINK = "a link that leads nowhere"


def accept_the_manifest(target: Path) -> None:
    proposed = target / ".apipe" / "pipeline.yaml.proposed"
    (target / ".apipe" / "pipeline.yaml").write_bytes(proposed.read_bytes())


def remove(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def assert_kept_and_clean(target: Path, capsys, named: str, what: str, tag: int) -> None:
    capsys.readouterr()
    for extra in ((), ("--force",)):
        assert install(target, "--design", *extra) == 0
        assert f"note: kept {named}, which is {what}; design files" in capsys.readouterr().out
        assert os.lstat(target / named).st_reparse_tag == tag
    code = doctor(target)
    out = capsys.readouterr().out
    assert f"note: kept {named}, which is {what}; design files" in out
    if SCRIPT.startswith(named + "/"):  # the hooks have nothing to run
        assert code == 1 and INCOMPLETE in out, out
    else:
        assert code == 0, out


@pytest.mark.skipif(os.name != "nt", reason="Windows reparse points")
@pytest.mark.parametrize("point_at", DESIGN_POINTS)
@pytest.mark.parametrize("point, what", [(LX_SYMLINK, WSL_LINK), (APP_EXEC_LINK, "not readable")],
                         ids=["wsl-symlink", "unreadable"])
def test_a_reparse_point_at_a_design_path_is_kept(target, capsys, point, what, point_at):
    """Before the first design install of a target."""
    rel = DESIGN_POINTS[point_at]
    reparse_point(target / rel, *point)
    if point_at == "parent" and point == APP_EXEC_LINK:
        what = "not a folder"  # lstat reads it, and as a parent its file mode is the reason
    assert install(target, "--design") == 0
    accept_the_manifest(target)
    assert_kept_and_clean(target, capsys, rel, what, point[0])


@pytest.mark.skipif(os.name != "nt", reason="Windows reparse points")
@pytest.mark.parametrize("point_at", DESIGN_POINTS)
def test_a_wsl_symlink_over_an_installed_design_file_is_kept(target, capsys, point_at):
    rel = DESIGN_POINTS[point_at]
    assert install(target, "--design") == 0
    accept_the_manifest(target)
    assert install(target, "--design") == 0
    remove(target / rel)
    reparse_point(target / rel, *LX_SYMLINK)
    assert_kept_and_clean(target, capsys, rel, WSL_LINK, LX_SYMLINK[0])


@pytest.mark.parametrize("make, rel, what", [
    (lambda p: p.mkdir(parents=True), VENDORED_MD, "not a file"),
    (file_at, f"{SKILLS}/impeccable", "not a folder"),
], ids=["folder-as-file", "file-as-folder"])
def test_a_design_path_that_cannot_be_written_is_kept(target, capsys, make, rel, what):
    make(target / rel)
    assert install(target, "--design") == 0
    assert f"note: kept {rel}, which is {what}; design files" in capsys.readouterr().out


def test_an_unreadable_design_file_is_kept(target, monkeypatch, capsys):
    """Readable by lstat and stat, refused on read (an ACL, a lock)."""
    assert install(target, "--design") == 0
    accept_the_manifest(target)
    assert install(target, "--design") == 0
    real = Path.read_bytes
    refused = (target.resolve() / VENDORED_MD).as_posix()

    def read(self: Path) -> bytes:
        if self.as_posix() == refused:
            raise PermissionError("locked")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read)
    capsys.readouterr()
    assert install(target, "--design") == 0
    assert f"note: kept {VENDORED_MD}, which is not readable; design" in capsys.readouterr().out
    code = doctor(target)
    out = capsys.readouterr().out
    assert code == 0, out
    assert f"note: kept {VENDORED_MD}, which is not readable; design" in out


# Design files behind a link that works: written, compared and checked through it, as before.
LINKED = {
    "claude": ".claude",
    "skills": SKILLS,
    "one-skill": f"{SKILLS}/impeccable",
}
STALE = f"{SKILLS}/impeccable/SKILL.md"


def has_impeccable_hooks(target: Path) -> bool:
    text = (target / ".claude" / "settings.json").read_text(encoding="utf-8")
    return install_claude.IMPECCABLE_MARK in text


@pytest.mark.parametrize("linker", [link, junction], ids=["symlink", "junction"])
@pytest.mark.parametrize("linked", LINKED)
def test_the_design_workflow_is_installed_and_updated_through_a_working_link(
        target, outside, capsys, linked, linker):
    at = target / LINKED[linked]
    if linked == "claude":  # one that leads outside the target is refused
        outside = target / "store"
        outside.mkdir()
    if linker is link:
        link(at, outside, folder=True)
    else:
        junction(at, outside)
    files = install_claude.design_files()

    assert install(target, "--design") == 0
    out = capsys.readouterr().out
    assert [r for r in files if not (target / r).is_file()] == []
    assert has_impeccable_hooks(target)
    assert "design files there" not in out and INCOMPLETE not in out

    accept_the_manifest(target)
    assert install(target, "--design") == 0
    capsys.readouterr()
    assert install(target, "--design") == 0
    assert "unchanged design workflow files" in capsys.readouterr().out
    assert doctor(target) == 0, capsys.readouterr().out

    shipped = (target / STALE).read_bytes()
    (target / STALE).write_bytes(b"stale\n")
    capsys.readouterr()
    assert doctor(target) == 1
    assert f"finding: design file differs: {STALE}" in capsys.readouterr().out
    assert install(target, "--design") == 1
    assert f"conflict: {STALE} differs" in capsys.readouterr().err
    assert install(target, "--design", "--force") == 0
    assert (target / STALE).read_bytes() == shipped
    assert doctor(target) == 0, capsys.readouterr().out


UNUSABLE = {
    "dangling-skill": (lambda t, o: link(t / SKILLS / "impeccable", o / "gone", folder=True),
                       f"{SKILLS}/impeccable"),
    "dangling-junction": (lambda t, o: dangling_junction(t / SKILLS / "impeccable", o / "gone"),
                          f"{SKILLS}/impeccable"),
    "dangling-script": (lambda t, o: link(t / SCRIPT, o / "created"), SCRIPT),
    "folder-as-script": (lambda t, o: (t / SCRIPT).mkdir(parents=True), SCRIPT),
    "file-as-scripts": (lambda t, o: file_at(t / os.path.dirname(SCRIPT)), os.path.dirname(SCRIPT)),
}


@pytest.mark.parametrize("shape", UNUSABLE)
def test_no_impeccable_hooks_without_their_script(target, outside, capsys, shape):
    make, named = UNUSABLE[shape]
    make(target, outside)
    before = tree(outside)
    for extra in ((), ("--force",)):
        assert install(target, "--design", *extra) == 0
        out = capsys.readouterr().out
        assert f"note: kept {named}, which is " in out
        assert INCOMPLETE in out and "impeccable hooks)" not in out
        assert not has_impeccable_hooks(target)
    accept_the_manifest(target)
    assert install(target, "--design") == 0
    capsys.readouterr()
    assert doctor(target) == 1
    findings = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("finding:")]
    assert len(findings) == 1 and INCOMPLETE in findings[0], findings
    assert tree(outside) == before


def test_installed_impeccable_hooks_stay_and_the_doctor_reports_a_lost_script(target, capsys):
    assert install(target, "--design") == 0
    accept_the_manifest(target)
    assert install(target, "--design") == 0
    remove(target / SCRIPT)
    (target / SCRIPT).mkdir()
    capsys.readouterr()
    assert doctor(target) == 1
    assert INCOMPLETE in capsys.readouterr().out
    assert install(target, "--design") == 0
    assert INCOMPLETE in capsys.readouterr().out
    assert has_impeccable_hooks(target)


def test_the_doctor_names_a_role_file_it_cannot_read(target, monkeypatch, capsys):
    assert install(target) == 0
    accept_the_manifest(target)
    assert install(target) == 0
    mine = target.resolve() / AGENTS / "mine.md"
    file_at(mine, b"---\ntools: mcp__gone__tool\n---\n")
    real = Path.read_bytes

    def read(self: Path) -> bytes:
        if self == mine:
            raise PermissionError("locked")
        return real(self)

    monkeypatch.setattr(Path, "read_bytes", read)
    capsys.readouterr()
    code = doctor(target)
    out = capsys.readouterr().out
    assert code == 0, out
    assert any(ln.startswith("note:") and "mine.md" in ln for ln in out.splitlines()), out
