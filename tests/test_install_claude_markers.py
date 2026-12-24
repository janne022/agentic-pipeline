"""One rules block, a doctor that names the damage, read-only files (ticket 861-doctor-markers)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import agent_render, guard_hook, install_claude
from agentic_pipeline.agent_render import atomic_write
from agentic_pipeline.cli import main

BEGIN, END = install_claude.BLOCK_BEGIN, install_claude.BLOCK_END
BLOCK = install_claude.rules_block()
LINES = BLOCK.count("\n")  # the begin marker is the block's line 1, the end marker its last
STALE = BLOCK.replace("## Pipeline rules (Claude Code mode)\n",
                      "## Pipeline rules (Claude Code mode)\nan older sentence\n")
ROOT = os.name != "nt" and os.geteuid() == 0


@pytest.fixture
def target(tmp_path: Path) -> Path:
    repo = tmp_path / "target"
    repo.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    return repo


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


def _indent(marker: str) -> str:
    return BLOCK.replace(marker, "  " + marker)


#: name -> (AGENTS.md text, the line numbers the message names); "# Mine" and a blank line lead
DAMAGED = {
    "indented-begin": (_indent(BEGIN), (3, LINES + 2)),
    "indented-end": (_indent(END), (3, LINES + 2)),
    "both-indented": (_indent(BEGIN).replace(END, "\t" + END), (3, LINES + 2)),
    "between-stray-fences": (f"```\nsome notes\n\n{BLOCK}\nmore notes\n```\n",
                             (6, LINES + 5)),
    "stale-between-stray-fences": (f"~~~\n{STALE}~~~\n", (4, LINES + 4)),
}


def damaged(name: str, eol: str = "\n") -> tuple[bytes, str]:
    body, lines = DAMAGED[name]
    return (f"# Mine\n\n{body}tail\n".replace("\n", eol).encode("utf-8"),
            f"on lines {lines[0]}, {lines[1]}")


# --- requirement 1: no second block -------------------------------------------------------


@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("extra", [(), ("--force",)], ids=["plain", "force"])
@pytest.mark.parametrize("name", DAMAGED)
def test_markers_that_do_not_count_stop_the_install(target, capsys, name, extra, eol):
    data, says = damaged(name, eol)
    (target / "AGENTS.md").write_bytes(data)
    before = tree(target)
    assert install(target, *extra) == 1
    err = capsys.readouterr().err
    assert "AGENTS.md: " in err and says in err and "fix by hand" in err, err
    assert tree(target) == before


@pytest.mark.parametrize("extra", [(), ("--force",)], ids=["plain", "force"])
def test_an_indented_block_in_claude_md_is_not_moved(target, capsys, extra):
    data, says = damaged("both-indented")
    (target / "CLAUDE.md").write_bytes(data)
    before = tree(target)
    assert install(target, *extra) == 1
    err = capsys.readouterr().err
    assert "CLAUDE.md: " in err and says in err, err
    assert tree(target) == before


@pytest.mark.parametrize("quote", [
    f"```\n{BLOCK}```\n",
    f"    {BEGIN}\n    example\n    {END}\n",
    f"- like this:\n\n  {BEGIN}\n",
], ids=["fenced-full-copy", "indented-code", "in-a-list"])
def test_a_quote_beside_one_good_block_is_left_alone(target, capsys, quote):
    path = target / "AGENTS.md"
    data = f"# Mine\n\n{quote}\n{BLOCK}tail\n".encode("utf-8")
    path.write_bytes(data)
    assert install(target) == 0, capsys.readouterr().err
    assert path.read_bytes() == data
    capsys.readouterr()
    doctor(target)  # 1: no manifest yet
    assert not [ln for ln in capsys.readouterr().out.splitlines()
                if ln.startswith("finding:") and "AGENTS.md" in ln]


def test_a_second_install_changes_nothing(target):
    assert install(target) == 0
    before = tree(target)
    assert install(target) == 0
    assert tree(target) == before


# --- requirement 2: the doctor names the damage --------------------------------------------


def agents_findings(target: Path, capsys, text: str) -> list[str]:
    assert install(target) == 0
    (target / "AGENTS.md").write_bytes(text.encode("utf-8"))
    capsys.readouterr()
    assert doctor(target) == 1
    return [ln for ln in capsys.readouterr().out.splitlines()
            if ln.startswith("finding:") and "AGENTS.md" in ln and "CLAUDE.md" not in ln]


@pytest.mark.parametrize("text,says", [
    (BLOCK + "mine\n" + BLOCK, f"repeated on lines 1, {LINES}, {LINES + 2}, {2 * LINES + 1}"),
    (f"mine\n{END}\n", "unbalanced managed-block markers on lines 2"),
    (f"{BEGIN}\nmine\n", "unbalanced managed-block markers on lines 1"),
    (f"{END}\nmine\n{BEGIN}\n", "unbalanced managed-block markers on lines 1, 3"),
    *[(damaged(n)[0].decode("utf-8"), damaged(n)[1]) for n in DAMAGED],
], ids=["two-blocks", "end-only", "begin-only", "reversed", *DAMAGED])
def test_the_doctor_names_damaged_markers_with_their_lines(target, capsys, text, says):
    (line,) = agents_findings(target, capsys, text)
    assert says in line and "fix by hand" in line and "missing" not in line, line


@pytest.mark.parametrize("eol", ["\n", "\r\n"], ids=["lf", "crlf"])
def test_a_fenced_copy_does_not_hide_a_stale_block(target, capsys, eol):
    text = f"```\n{BLOCK}```\n\n{STALE}".replace("\n", eol)
    assert agents_findings(target, capsys, text) == [
        "finding: AGENTS.md rules block differs from this version"]


# --- requirement 3: read-only files -------------------------------------------------------


@pytest.fixture
def read_only():
    """Make files read-only and give them back, so the temporary folder can be removed."""
    made: list[Path] = []

    def make(path: Path) -> Path:
        path.chmod(0o444)
        made.append(path)
        return path

    yield make
    for path in made:
        if path.exists():
            path.chmod(0o644)


def test_a_read_only_opencode_config_is_renewed(tmp_path, read_only):
    path = tmp_path / "opencode.json"
    path.write_bytes(b"{}\n")
    read_only(path)
    written, conflicts = agent_render.init("opencode", tmp_path)
    assert written and not conflicts
    assert b"planner" in path.read_bytes() and not path.stat().st_mode & 0o222
    assert [p.name for p in tmp_path.iterdir()] == ["opencode.json"]


def test_a_failed_replace_leaves_a_read_only_file_and_no_temp_file(tmp_path, monkeypatch,
                                                                   read_only):
    path = tmp_path / "f"
    path.write_bytes(b"old")
    read_only(path)

    def refuse(src, dst):
        raise PermissionError(13, "Permission denied", str(src))

    monkeypatch.setattr(os, "replace", refuse)
    with pytest.raises(PermissionError) as raised:
        atomic_write(path, b"new", over_read_only=True)
    assert raised.value.filename == str(path)
    assert path.read_bytes() == b"old" and not path.stat().st_mode & 0o222
    assert [p.name for p in tmp_path.iterdir()] == ["f"]


@pytest.mark.skipif(ROOT, reason="root writes everything")
def test_a_read_only_role_file_is_refused_before_the_first_write(tmp_path, capsys, read_only):
    assert agent_render.init("claude", tmp_path)[0]
    folder = tmp_path / ".claude" / "agents"
    roles = sorted(folder.glob("*.md"))
    for path in roles:
        path.write_bytes(b"old\n")
    last = read_only(folder / Path(agent_render.init("claude", tmp_path)[1][-1]).name)
    before = tree(tmp_path)
    assert main(["agent", "init", "--harness", "claude", "--repo", str(tmp_path),
                 "--force"]) == 2
    err = capsys.readouterr().err
    assert f"{last} is read-only; nothing was written" in err, err
    assert tree(tmp_path) == before


# --- requirement 4: the folder is named ----------------------------------------------------


@pytest.mark.skipif(ROOT or os.name == "nt",
                    reason="root ignores permissions, and Windows cannot take access to a "
                           "folder away with chmod")
@pytest.mark.parametrize("extra", [("--no-graph",), ()], ids=["no-graph", "graph"])
@pytest.mark.parametrize("mode", [0o000, 0o600], ids=["no-access", "no-enter"])
def test_an_apipe_folder_that_cannot_be_entered_is_named(target, capsys, mode, extra):
    folder = target / ".apipe"
    folder.mkdir()
    folder.chmod(mode)
    try:
        code = install(target, *extra)
    finally:
        folder.chmod(0o755)
    err = capsys.readouterr().err
    assert code == 2, err
    assert f"{folder.resolve()} is not readable; nothing was written" in err, err
    assert [p.name for p in target.iterdir() if p.name != ".git"] == [".apipe"]
