"""A linked folder in the target must not lead `install claude` or `init` outside it (#861)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from test_install_claude_skill_paths import (commit_a_manifest, dangling_junction, junction,
                                             link, snapshot)
from test_station_update import station, synced, work  # noqa: F401  (fixtures of one test)

from agentic_pipeline import folder_links, guard_hook, install_claude
from agentic_pipeline import station_update as su
from agentic_pipeline.cli import main
from agentic_pipeline.manifest import DEFAULT_GATE_WHEEL_URL, GateSource

REFUSED_FOLDERS = (".apipe", ".apipe/pipeline", ".apipe/graph", ".github", ".github/workflows")
#: People share these between repositories: a link here is followed, also one leading outside.
CLAUDE_FOLDERS = (".claude", ".claude/agents")
ALL_FOLDERS = (*REFUSED_FOLDERS, *CLAUDE_FOLDERS)
INIT_FOLDERS = (".apipe", ".apipe/pipeline", ".github")  # the ones `init` writes in
NOT_INIT_FOLDERS = tuple(f for f in ALL_FOLDERS if f not in INIT_FOLDERS)
ROLES = sorted(f"{role}.md" for role in ("backend-worker", "frontend-worker", "planner",
                                         "qa-judge", "researcher", "spec-verifier"))

# name -> (make the link at `path`, leading to `goal`; is the goal there)
LINKS = {
    "symlink": (lambda path, goal: link(path, goal, folder=True), True),
    "junction": (junction, True),
    "dangling-symlink": (lambda path, goal: link(path, goal, folder=True), False),
    "dangling-junction": (dangling_junction, False),
}
WORKING = ("symlink", "junction")
RELEASE = GateSource(mode="release", version="1.2.3", sha256="a" * 64,
                     url=DEFAULT_GATE_WHEEL_URL.format(version="1.2.3"))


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


def build_graph(target: Path) -> None:
    """Writes where the real build writes, without its minutes."""
    (target / ".apipe" / "graph").mkdir(parents=True, exist_ok=True)
    (target / ".apipe" / "graph" / "repo.duckdb").write_bytes(b"graph")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(install_claude, "build_snapshot", build_graph)
    monkeypatch.setattr(install_claude.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setenv("APIPE_HOME", str(guard_hook.pipeline_root()))


def install(target: Path, *extra: str) -> int:
    return main(["install", "claude", "--repo", str(target), *extra])


def init(target: Path, *extra: str) -> int:
    return main(["init", "--repo", str(target), *extra])


def linked(target: Path, outside: Path, folder: str, kind: str) -> str:
    """`folder` of the target as a `kind` of link to a place outside; where it leads."""
    make, there = LINKS[kind]
    goal = outside / "goal"
    if there:
        goal.mkdir()
        (goal / "keep.txt").write_bytes(b"theirs\n")
    (target / folder).parent.mkdir(parents=True, exist_ok=True)
    make(target / folder, goal)
    return os.path.realpath(outside / "goal")


def assert_refused(run, target: Path, outside: Path, capsys, folder: str, goal: str) -> None:
    before, beyond = snapshot(target), snapshot(outside)
    capsys.readouterr()
    code = run()
    assert snapshot(outside) == beyond
    assert snapshot(target) == before
    err = capsys.readouterr().err
    assert code == 2, err
    named = f"{target.resolve() / folder} is a link that leads outside the target, to "
    assert named in err and "nothing was written" in err and "remove or replace it" in err, err
    assert goal.lower() in err.lower(), err


@pytest.mark.parametrize("extra", [(), ("--force",), ("--dry-run",), ("--design",)],
                         ids=["plain", "force", "dry-run", "design"])
@pytest.mark.parametrize("kind", LINKS)
@pytest.mark.parametrize("folder", REFUSED_FOLDERS)
def test_install_refuses_a_folder_that_leads_outside(target, outside, capsys, folder, kind,
                                                     extra):
    if folder == ".github/workflows":
        commit_a_manifest(target)
    goal = linked(target, outside, folder, kind)
    assert_refused(lambda: install(target, *extra), target, outside, capsys, folder, goal)


@pytest.mark.parametrize("extra", [(), ("--force",)], ids=["plain", "force"])
@pytest.mark.parametrize("kind", LINKS)
@pytest.mark.parametrize("folder", INIT_FOLDERS)
def test_init_refuses_a_folder_that_leads_outside(target, outside, capsys, folder, kind, extra):
    goal = linked(target, outside, folder, kind)
    assert_refused(lambda: init(target, *extra), target, outside, capsys, folder, goal)


@pytest.mark.parametrize("kind", LINKS)
@pytest.mark.parametrize("folder", NOT_INIT_FOLDERS)
def test_init_runs_beside_a_link_it_writes_nothing_through(target, outside, folder, kind):
    linked(target, outside, folder, kind)
    beyond = snapshot(outside)
    assert init(target) == 0
    assert snapshot(outside) == beyond


def files_in(folder: Path) -> list[str]:
    return sorted(p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file())


@pytest.mark.parametrize("extra", [(), ("--force",)], ids=["plain", "force"])
@pytest.mark.parametrize("kind", WORKING)
def test_a_claude_folder_linked_outside_gets_settings_and_roles(target, outside, capsys, kind,
                                                               extra):
    linked(target, outside, ".claude", kind)
    assert install(target, *extra) == 0, capsys.readouterr().err
    assert "note: kept .claude, which is a link" in capsys.readouterr().out
    assert files_in(outside / "goal") == sorted(
        ["keep.txt", "settings.json", *(f"agents/{name}" for name in ROLES)])


@pytest.mark.parametrize("kind", WORKING)
def test_an_agents_folder_linked_outside_gets_the_roles(target, outside, capsys, kind):
    linked(target, outside, CLAUDE_FOLDERS[1], kind)
    assert install(target) == 0, capsys.readouterr().err
    assert files_in(outside / "goal") == sorted(["keep.txt", *ROLES])
    assert (target / ".claude" / "settings.json").is_file()
    assert (target / ".claude" / "skills" / "testing-unit" / "SKILL.md").is_file()


@pytest.mark.parametrize("kind", WORKING)
@pytest.mark.parametrize("folder", CLAUDE_FOLDERS)
def test_the_design_files_go_through_a_claude_link_outside(target, outside, capsys, folder, kind):
    linked(target, outside, folder, kind)
    assert install(target, "--design") == 0, capsys.readouterr().err
    agents = "agents/" if folder == ".claude" else ""
    written = files_in(outside / "goal")
    assert f"{agents}planner.md" in written
    assert any(name.startswith(f"{agents}impeccable-") for name in written), written
    if folder == ".claude":
        assert "skills/impeccable/SKILL.md" in written
        assert not (outside / "goal" / "skills" / "testing-unit").exists()


@pytest.mark.parametrize("extra", [(), ("--force",), ("--dry-run",), ("--design",)],
                         ids=["plain", "force", "dry-run", "design"])
@pytest.mark.parametrize("kind", [kind for kind in LINKS if kind not in WORKING])
@pytest.mark.parametrize("folder", CLAUDE_FOLDERS)
def test_a_dangling_claude_link_stops_the_install(target, outside, capsys, folder, kind, extra):
    linked(target, outside, folder, kind)
    before, beyond = snapshot(target), snapshot(outside)
    capsys.readouterr()
    assert install(target, *extra) == 2
    err = capsys.readouterr().err
    assert f"{target.resolve() / folder} is a link that leads nowhere" in err, err
    assert (snapshot(target), snapshot(outside)) == (before, beyond)


@pytest.mark.parametrize("kind", WORKING)
def test_without_the_graph_step_its_folder_is_not_looked_at(target, outside, kind):
    linked(target, outside, ".apipe/graph", kind)
    beyond = snapshot(outside)
    assert install(target, "--no-graph") == 0
    assert snapshot(outside) == beyond


@pytest.mark.parametrize("kind", WORKING)
def test_release_gates_write_no_ladder_so_its_link_does_not_matter(target, outside, kind):
    commit_a_manifest(target, RELEASE)
    linked(target, outside, ".apipe/pipeline", kind)
    beyond = snapshot(outside)
    assert install(target) == 0
    assert snapshot(outside) == beyond


@pytest.mark.parametrize("kind", WORKING)
def test_a_link_further_down_than_a_link_that_stays_inside(target, outside, capsys, kind):
    store = target / "store"
    store.mkdir()
    LINKS[kind][0](target / ".apipe", store)
    goal = linked(target, outside, ".apipe/pipeline", kind)
    for run in (lambda: install(target), lambda: init(target)):
        assert_refused(run, target, outside, capsys, ".apipe/pipeline", goal)


@pytest.mark.parametrize("kind", WORKING)
@pytest.mark.parametrize("folder", ALL_FOLDERS)
def test_a_link_that_stays_inside_the_target_keeps_working(target, folder, kind, capsys):
    manifest = folder == ".github/workflows"
    if manifest:
        commit_a_manifest(target)
    goal = target / "elsewhere"
    goal.mkdir()
    (target / folder).parent.mkdir(parents=True, exist_ok=True)
    LINKS[kind][0](target / folder, goal)
    assert install(target) == 0, capsys.readouterr().err
    assert list(goal.iterdir())
    assert folder_links.is_link(os.lstat(target / folder))
    assert init(target) == 0, capsys.readouterr().err


@pytest.mark.parametrize("kind", WORKING)
def test_a_target_reached_through_a_link(target, tmp_path, kind, capsys):
    door = tmp_path / "door"
    LINKS[kind][0](door, target)
    assert install(door) == 0, capsys.readouterr().err
    assert init(door) == 0, capsys.readouterr().err
    assert (target / ".claude" / "settings.json").is_file()


@pytest.mark.parametrize("name", ["AGENTS.md", ".claude/settings.json", ".apipe/station.json"])
def test_a_linked_file_keeps_working(target, outside, capsys, name):
    real = outside / "real"
    real.write_bytes(b"{}\n" if name.endswith(".json") else b"# mine\n")
    link(target / name, real)
    assert install(target) == 0, capsys.readouterr().err
    assert (target / name).is_symlink() and len(real.read_bytes()) > 10


@pytest.mark.parametrize("run", [install, init], ids=["install", "init"])
def test_a_link_python_cannot_follow_is_refused(target, monkeypatch, capsys, run):
    (target / "inside").mkdir()
    link(target / ".github", target / "inside", folder=True)

    def refuse(_path):
        raise OSError("not a symbolic link")

    monkeypatch.setattr(folder_links.os, "readlink", refuse)
    before = snapshot(target)
    assert run(target) == 2
    assert f"{target.resolve() / '.github'} is a link that leads nowhere" in capsys.readouterr().err
    assert snapshot(target) == before


@pytest.mark.parametrize("run", [install, init], ids=["install", "init"])
def test_a_folder_that_cannot_be_looked_at_is_refused(target, monkeypatch, capsys, run):
    real = os.lstat
    refused = str(target.resolve() / ".apipe")

    def lstat(path, *a, **kw):
        if str(path) == refused:
            raise PermissionError("locked")
        return real(path, *a, **kw)

    monkeypatch.setattr(folder_links.os, "lstat", lstat)
    assert run(target) == 2
    assert f"{refused} is not readable; nothing was written" in capsys.readouterr().err
    monkeypatch.undo()
    assert not (target / ".apipe").exists() and not (target / ".github").exists()


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0,
                    reason="needs a folder that chmod keeps from being listed")
def test_a_folder_that_cannot_be_listed_but_written_is_accepted(target, capsys):
    folder = target / ".github"
    folder.mkdir()
    folder.chmod(0o300)
    try:
        assert init(target) == 0, capsys.readouterr().err
    finally:
        folder.chmod(0o755)
    assert (folder / "pull_request_template.md").is_file()


def test_a_folder_that_cannot_be_entered_is_the_one_named(target, monkeypatch):
    closed = target / ".apipe"
    (closed / "graph").mkdir(parents=True)
    real_lstat, real_access = os.lstat, os.access

    def lstat(path, *a, **kw):
        if Path(path).parent == closed:
            raise PermissionError("locked")
        return real_lstat(path, *a, **kw)

    def access(path, mode, **kw):
        return Path(path) != closed and real_access(path, mode, **kw)

    monkeypatch.setattr(folder_links.os, "lstat", lstat)
    monkeypatch.setattr(folder_links.os, "access", access)
    found = folder_links.leading_outside(target, [".apipe/graph/_"])
    monkeypatch.undo()
    assert found == (".apipe", "not readable")


@pytest.mark.parametrize("long, short", [
    ("\\\\?\\UNC\\server\\share\\repo", "\\\\server\\share\\repo"),
    ("\\\\?\\C:\\repo", "C:\\repo"),
], ids=["share", "drive"])
def test_the_long_path_prefix_does_not_count(long, short):
    assert folder_links._plain(long) == folder_links._plain(short)


@pytest.mark.parametrize("kind", WORKING)
def test_doctor_reads_through_a_link_outside_and_writes_nothing(target, outside, capsys, kind):
    """Unchanged: doctor only reads; the install is what refuses."""
    assert install(target) == 0
    os.replace(target / ".github", outside / "github")
    LINKS[kind][0](target / ".github", outside / "github")
    before, beyond = snapshot(target), snapshot(outside)
    capsys.readouterr()
    assert main(["install", "doctor", "--harness", "claude", "--repo", str(target)]) == 1
    findings = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("finding:")]
    assert findings == [
        "finding: .apipe/pipeline.yaml missing (review .apipe/pipeline.yaml.proposed)"]
    assert (snapshot(target), snapshot(outside)) == (before, beyond)


def test_update_apply_hands_back_the_refusal(station, target, outside, monkeypatch,  # noqa: F811
                                             capsys):
    """`apipe update --apply` runs `install claude --force`, which `--force` does not get past."""
    goal = linked(target, outside, ".github", "symlink")
    real_run = subprocess.run

    def run(argv, *a, **kw):
        if list(argv[:2]) != ["uv", "run"]:
            return real_run(argv, *a, **kw)
        return subprocess.CompletedProcess(argv, main(list(argv[argv.index("apipe") + 1:])))

    monkeypatch.setattr(su.subprocess, "run", run)
    assert_refused(lambda: main(["update", "--station", str(station), "--target", str(target),
                                 "--apply"]),
                   target, outside, capsys, ".github", goal)
