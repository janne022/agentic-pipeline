"""The install stops before its first write, keeps line endings, and the doctor's
workflow and impeccable messages (ticket 773-install-errors; #773, #766, #475)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import agent_render, guard_hook, install_claude
from agentic_pipeline.agent_render import atomic_write
from agentic_pipeline.cli import main
from agentic_pipeline.init import propose_manifest_yaml

SKILLS = install_claude.SKILLS_DIR
AGENTS = install_claude.AGENTS_DIR
SCRIPT = install_claude.IMPECCABLE_SCRIPT
WORKFLOW = ".github/workflows/pipeline.yml"
BEGIN, END = install_claude.BLOCK_BEGIN, install_claude.BLOCK_END
OLD_BLOCK = f"{BEGIN}\nold rules\n{END}\n"
ROOT = os.name != "nt" and os.geteuid() == 0

needs_permissions = pytest.mark.skipif(ROOT, reason="root reads and writes everything")
needs_folder_permissions = pytest.mark.skipif(
    ROOT or os.name == "nt",
    reason="root ignores permissions, and Windows cannot take read or write access to a "
           "folder away with chmod")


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


def commit_a_manifest(target: Path) -> None:
    path = target / ".apipe" / "pipeline.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(propose_manifest_yaml(target).encode("utf-8"))


def stopped(target: Path, capsys, rel: str, mode: int, *extra: str) -> str:
    """Run the install with `rel` at `mode`; it exits 2, names `rel` and changes nothing."""
    before = tree(target)
    path = target / rel
    old = path.stat().st_mode
    path.chmod(mode)
    try:
        code = install(target, *extra)
    finally:
        path.chmod(old)
    err = capsys.readouterr().err
    assert code == 2, err
    assert f"{target.resolve() / rel} is " in err and "nothing was written" in err, err
    assert tree(target) == before
    return err


# --- requirement 1: every target is checked before the first write ----------------------


@needs_folder_permissions
@pytest.mark.parametrize("extra", [(), ("--force",), ("--dry-run",)],
                         ids=["plain", "force", "dry-run"])
@pytest.mark.parametrize("mode,what", [(0o000, "not readable"), (0o333, "not readable"),
                                       (0o555, "read-only")],
                         ids=["no-access", "no-read", "no-write"])
@pytest.mark.parametrize("rel", [".apipe", ".apipe/pipeline", ".github", ".github/workflows"])
def test_a_needed_folder_without_permission_stops_the_install(target, capsys, rel, mode, what,
                                                              extra):
    if rel == ".github/workflows":
        commit_a_manifest(target)
    (target / rel).mkdir(parents=True, exist_ok=True)
    assert f"is {what};" in stopped(target, capsys, rel, mode, *extra)


@needs_folder_permissions
def test_an_up_to_date_target_with_read_only_folders_is_not_stopped(target, capsys):
    """Only what will be written has to be writable."""
    assert install(target) == 0
    commit_a_manifest(target)
    assert install(target) == 0
    folders = [target / r for r in (".apipe/pipeline", ".apipe", ".github/workflows", ".github")]
    old = [f.stat().st_mode for f in folders]
    for folder in folders:
        folder.chmod(0o555)
    try:
        assert install(target) == 0, capsys.readouterr().err
    finally:
        for folder, mode in zip(folders, old, strict=True):
            folder.chmod(mode)


@needs_permissions
@pytest.mark.parametrize("extra", [(), ("--force",)], ids=["plain", "force"])
@pytest.mark.parametrize("rel", [f"{AGENTS}/designer.md", f"{SKILLS}/impeccable/SKILL.md"])
def test_a_read_only_design_file_stops_the_install(target, capsys, rel, extra):
    assert install(target, "--design") == 0
    (target / rel).write_bytes(b"stale\n")
    capsys.readouterr()
    assert "is read-only;" in stopped(target, capsys, rel, 0o444, "--design", *extra)


@needs_folder_permissions
@pytest.mark.parametrize("extra", [(), ("--force",)], ids=["plain", "force"])
@pytest.mark.parametrize("rel", [f"{SKILLS}/impeccable", f"{SKILLS}/impeccable/scripts"])
def test_a_design_folder_that_cannot_be_written_stops_the_install(target, capsys, rel, extra):
    (target / rel).mkdir(parents=True)
    assert "is read-only;" in stopped(target, capsys, rel, 0o555, "--design", *extra)


@needs_permissions
@pytest.mark.parametrize("rel", [".claude/settings.json", ".mcp.json", "AGENTS.md", ".gitignore",
                                 ".apipe/pipeline/run_gate.py", ".apipe/station.json"])
def test_a_read_only_file_that_would_change_stops_the_install(target, capsys, rel):
    assert install(target) == 0
    content = {".claude/settings.json": b"{}\n", ".mcp.json": b"{}\n", "AGENTS.md": b"# mine\n",
               ".gitignore": b"x\n", ".apipe/pipeline/run_gate.py": b"# old\n",
               ".apipe/station.json": b"{}\n"}
    (target / rel).write_bytes(content[rel])
    capsys.readouterr()
    stopped(target, capsys, rel, 0o444, "--force")


@needs_permissions
def test_one_stale_gate_file_is_renewed_beside_a_read_only_current_one(target, capsys):
    assert install(target) == 0
    stale = target / ".apipe" / "pipeline" / "g0.py"
    current = target / ".apipe" / "pipeline" / "run_gate.py"
    shipped, kept = stale.read_bytes(), current.read_bytes()
    stale.write_bytes(b"# old\n")
    old = current.stat().st_mode
    current.chmod(0o444)
    try:
        assert install(target, "--force") == 0, capsys.readouterr().err
    finally:
        current.chmod(old)
    assert stale.read_bytes() == shipped and current.read_bytes() == kept


@needs_permissions
def test_an_unusable_target_is_reported_before_a_conflict(target, capsys):
    assert install(target) == 0
    (target / ".apipe" / "pipeline" / "run_gate.py").write_bytes(b"# mine\n")
    assert install(target) == 1
    capsys.readouterr()
    stopped(target, capsys, ".apipe/pipeline/run_gate.py", 0o444)


def files(target: Path) -> dict[str, bytes]:
    return {rel: data for rel, data in tree(target).items()
            if (target / rel).is_file() and not rel.startswith(".git/")}


def planned_and_changed(target: Path, monkeypatch, *extra: str) -> tuple[set[str], set[str]]:
    """(what the preflight was given, what the install changed), first-party skills aside:
    those are kept and named instead of checked."""
    real, seen = install_claude._preflight, []

    def preflight(where, writes=()):
        seen.append(set(writes))
        return real(where, writes)

    monkeypatch.setattr(install_claude, "_preflight", preflight)
    before = files(target)
    assert install(target, *extra) == 0
    after = files(target)
    monkeypatch.setattr(install_claude, "_preflight", real)
    changed = {rel for rel in before.keys() | after.keys() if before.get(rel) != after.get(rel)}
    skills = set(install_claude.skill_files(guard_hook.pipeline_root()))
    return seen[-1], changed - skills


def installed(target: Path, *extra: str) -> None:
    assert install(target, *extra) == 0
    commit_a_manifest(target)


def stale(target: Path) -> None:
    """A design install with a manifest, then every kind of file it writes made stale."""
    installed(target, "--design")
    assert install(target, "--design") == 0
    old = {".claude/settings.json": b"{}\n", ".mcp.json": b"{}\n",
           "AGENTS.md": OLD_BLOCK.encode(), "CLAUDE.md": b"mine\n",
           f"{AGENTS}/planner.md": b"old\n", f"{AGENTS}/designer.md": b"old\n",
           f"{SKILLS}/impeccable/SKILL.md": b"old\n", ".apipe/pipeline/g0.py": b"# old\n",
           ".gitignore": b"x\n", ".gitattributes": b"x\n", WORKFLOW: b"name: old\n",
           ".apipe/station.json": b"{}\n"}
    for rel, data in old.items():
        (target / rel).write_bytes(data)
    for rel in (".apipe/pipeline/run_gate.py", ".github/pull_request_template.md"):
        (target / rel).unlink()
    commit_a_manifest(target)  # without the `vendored:` list again


def stale_proposal(target: Path) -> None:
    assert install(target) == 0
    (target / ".apipe" / "pipeline.yaml.proposed").write_bytes(b"mine\n")


PLANS = {
    "fresh": (lambda t: None, ()),
    "repeated": (lambda t: install(t), ()),
    "design": (lambda t: None, ("--design",)),
    "manifest": (installed, ()),
    "design-with-manifest": (installed, ("--design",)),
    "force-over-stale": (stale, ("--design", "--force")),
    "force-over-an-edited-proposal": (stale_proposal, ("--force",)),
}


@pytest.mark.parametrize("name", PLANS)
def test_the_preflight_checks_exactly_the_files_the_install_changes(target, monkeypatch, name):
    prepare, extra = PLANS[name]
    prepare(target)
    planned, changed = planned_and_changed(target, monkeypatch, *extra)
    assert planned == changed
    assert bool(changed) == (name != "repeated")


@pytest.mark.parametrize("name", PLANS)
def test_a_dry_run_writes_nothing_and_plans_what_the_install_changes(target, monkeypatch, name):
    prepare, extra = PLANS[name]
    prepare(target)
    before = tree(target)
    dry, changed = planned_and_changed(target, monkeypatch, *extra, "--dry-run")
    assert changed == set() and tree(target) == before
    assert planned_and_changed(target, monkeypatch, *extra) == (dry, dry)


@needs_permissions
@pytest.mark.parametrize("extra", [(), ("--force",)], ids=["plain", "force"])
def test_an_installed_target_with_every_file_read_only_installs_again(target, capsys, extra):
    installed(target, "--design")
    assert install(target, "--design") == 0
    paths = [target / rel for rel in files(target)]
    old = [p.stat().st_mode for p in paths]
    for path in paths:
        path.chmod(0o444)
    try:
        before = tree(target)
        assert install(target, "--design", *extra) == 0, capsys.readouterr().err
        assert install(target, *extra) == 0, capsys.readouterr().err
        assert tree(target) == before
    finally:
        for path, mode in zip(paths, old, strict=True):
            path.chmod(mode)


# --- requirement 2: a write that fails halfway ------------------------------------------


def fail_replace(monkeypatch, name: str) -> None:
    """The last step of every write fails for files called `name`."""
    real = os.replace

    def replace(src, dst):
        if Path(dst).name == name:
            raise PermissionError(13, "Permission denied", str(src))
        return real(src, dst)

    monkeypatch.setattr(os, "replace", replace)


@pytest.mark.parametrize("rel", ["AGENTS.md", ".apipe/pipeline/run_gate.py",
                                 f"{AGENTS}/planner.md"])
def test_a_failed_write_leaves_the_old_bytes(target, capsys, monkeypatch, rel):
    assert install(target) == 0
    path = target / rel
    path.write_bytes(b"# mine\n")
    fail_replace(monkeypatch, path.name)
    capsys.readouterr()
    assert install(target, "--force") == 2
    assert f"{target.resolve() / rel}: Permission denied" in capsys.readouterr().err
    assert path.read_bytes() == b"# mine\n" and not list(target.rglob("*.tmp"))


@pytest.mark.skipif(os.name != "nt", reason="Windows refuses to replace a file held open")
def test_a_file_held_open_is_a_clean_refusal(target, capsys):
    path = target / "AGENTS.md"
    path.write_bytes(b"# mine\n")
    with path.open("rb"):
        assert install(target) == 2
    err = capsys.readouterr().err
    assert str(path.resolve()) in err and "Traceback" not in err
    assert path.read_bytes() == b"# mine\n" and not list(target.rglob("*.tmp"))
    assert install(target) == 0


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX modes and symlinks")
def test_a_replaced_file_keeps_its_mode_and_a_link_stays_a_link(target):
    real = target / "docs-agents.md"
    real.write_bytes(b"# mine\n")
    real.chmod(0o750)
    (target / "AGENTS.md").symlink_to(real.name)
    assert install(target) == 0
    assert (target / "AGENTS.md").is_symlink()
    assert real.stat().st_mode & 0o777 == 0o750
    assert BEGIN.encode() in real.read_bytes()


@pytest.mark.skipif(os.name == "nt", reason="needs POSIX symlinks")
def test_a_file_in_a_linked_folder_is_written_in_the_real_folder(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to("real", target_is_directory=True)
    atomic_write(tmp_path / "link" / "f", b"new")
    assert (tmp_path / "link").is_symlink()
    assert [p.name for p in (tmp_path / "real").iterdir()] == ["f"]
    assert (tmp_path / "real" / "f").read_bytes() == b"new"


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot replace a read-only file")
def test_opencode_init_still_renews_a_read_only_config(tmp_path):
    path = tmp_path / "opencode.json"
    path.write_bytes(b"{}\n")
    path.chmod(0o444)
    written, conflicts = agent_render.init("opencode", tmp_path)
    assert written and not conflicts
    assert path.stat().st_mode & 0o777 == 0o444 and b"planner" in path.read_bytes()


@needs_permissions
def test_the_writer_refuses_a_read_only_file(tmp_path):
    path = tmp_path / "f"
    path.write_bytes(b"old")
    path.chmod(0o444)
    try:
        with pytest.raises(PermissionError) as raised:
            atomic_write(path, b"new")
    finally:
        path.chmod(0o644)
    assert raised.value.filename == str(path)
    assert path.read_bytes() == b"old" and list(tmp_path.iterdir()) == [path]


# --- the block markers count only as whole lines ----------------------------------------

QUOTED = {
    "in-prose": f"The block starts with `{BEGIN}` and ends with {END} here.\nkeep\n\n",
    "in-a-sentence-start": f"{BEGIN} is the marker.\nkeep\n\n",
    "in-a-fence": f"```md\n{BEGIN}\nexample\n{END}\n```\nkeep\n\n",
    "in-a-long-fence": f"~~~~\n~~~\n{BEGIN}\n~~~~\nkeep\n\n",
    "after-a-stray-fence": "```\nkeep\n\n",
}


@pytest.mark.parametrize("head", QUOTED.values(), ids=QUOTED)
def test_force_keeps_a_quoted_marker_and_the_text_after_it(target, head):
    path = target / "AGENTS.md"
    path.write_bytes((head + OLD_BLOCK + "tail\n").encode("utf-8"))
    assert install(target, "--force") == 0
    assert path.read_bytes() == head.encode("utf-8") + block("\n") + b"tail\n"
    assert install(target) == 0


@pytest.mark.parametrize("name", ["in-prose", "in-a-fence"])
def test_a_quoted_marker_alone_is_not_a_block(target, name):
    path = target / "AGENTS.md"
    path.write_bytes(QUOTED[name].encode("utf-8"))
    assert install(target, "--force") == 0
    assert path.read_bytes().startswith(QUOTED[name].encode("utf-8"))
    assert path.read_bytes().endswith(block("\n"))


@pytest.mark.parametrize("text,says", [
    (OLD_BLOCK + "mine\n" + OLD_BLOCK, "repeated on lines 1, 3, 5, 7"),
    (f"mine\n{END}\n", "unbalanced"),
    (f"{BEGIN}\nmine\n", "unbalanced"),
    (f"{END}\nmine\n{BEGIN}\n", "unbalanced"),
], ids=["two-blocks", "end-without-begin", "begin-without-end", "reversed"])
@pytest.mark.parametrize("name", ["AGENTS.md", "CLAUDE.md"])
@pytest.mark.parametrize("extra", [(), ("--force",)], ids=["plain", "force"])
def test_untrustworthy_markers_stop_the_install(target, capsys, name, text, says, extra):
    (target / name).write_bytes(text.encode("utf-8"))
    before = tree(target)
    assert install(target, *extra) == 1
    err = capsys.readouterr().err
    assert f"{name}: " in err and says in err and "fix by hand" in err, err
    assert tree(target) == before


@pytest.mark.parametrize("fails,done,not_done", [
    ("CLAUDE.md", [".claude/settings.json", ".mcp.json", "AGENTS.md"], ".apipe/station.json"),
    ("run_gate.py", ["AGENTS.md", ".claude/agents/"], ".apipe/station.json"),
], ids=["a-single-file", "in-the-gate-ladder"])
def test_a_write_that_fails_halfway_names_the_path_and_what_was_written(
        target, capsys, monkeypatch, fails, done, not_done):
    if fails == "CLAUDE.md":  # written only when the target has one to migrate
        (target / fails).write_bytes(OLD_BLOCK.encode())
    real = os.replace
    fail_replace(monkeypatch, fails)
    assert install(target) == 2
    err = capsys.readouterr().err
    assert f"{fails}: Permission denied" in err and "Traceback" not in err
    written = err.split("already written: ", 1)[1]
    for rel in done:
        assert rel in written
    assert not_done not in written
    assert not (target / not_done).exists()
    assert not list(target.rglob("*.tmp"))
    monkeypatch.setattr(os, "replace", real)
    assert install(target) == 0, capsys.readouterr().err  # no partial file is in the way


def test_the_failure_message_does_not_name_a_file_that_was_kept(target, capsys, monkeypatch):
    proposal = target / ".apipe" / "pipeline.yaml.proposed"
    proposal.parent.mkdir()
    proposal.write_bytes(b"mine\n")
    fail_replace(monkeypatch, "station.json")
    assert install(target) == 2
    written = capsys.readouterr().err.split("already written: ", 1)[1]
    assert "AGENTS.md" in written and "pipeline.yaml.proposed" not in written
    assert proposal.read_bytes() == b"mine\n"


# --- requirement 3: line endings --------------------------------------------------------

def block(eol: str) -> bytes:
    return install_claude.rules_block().replace("\n", eol).encode("utf-8")


@pytest.mark.parametrize("head,eol,tail", [
    ("# Mine\n\nkeep \n\n", "\n", "\n## Later\nand this\n"),
    ("# Mine\r\n\r\nkeep \r\n\r\n", "\r\n", "\r\n## Later\r\nand this\r\n"),
    ("\ufeff# Mine\r\nunix\nwindows\r\n\n", "\r\n", "a\nb\r\nno newline at the end"),
    ("# Mine\r\nunix\nwindows\r\n\n", "\n", "a\r\nb\n\n\n"),
], ids=["lf", "crlf", "mixed-crlf-block", "mixed-lf-block"])
def test_force_replaces_only_the_block_byte_for_byte(target, head, eol, tail):
    path = target / "AGENTS.md"
    old = OLD_BLOCK.replace("\n", eol)
    path.write_bytes((head + old + tail).encode("utf-8"))
    assert install(target) == 1
    assert install(target, "--force") == 0
    assert path.read_bytes() == head.encode("utf-8") + block(eol) + tail.encode("utf-8")
    assert install(target) == 0


@pytest.mark.parametrize("before,added", [
    (b"# Mine\n", block("\n")),
    (b"# Mine\r\n", b"\r\n" + block("\r\n")),
    (b"a\n# Mine\r\nlast", b"\r\n\r\n" + block("\r\n")),
], ids=["lf", "crlf", "mixed"])
def test_a_new_block_is_appended_after_the_users_bytes(target, before, added):
    (target / "AGENTS.md").write_bytes(before)
    assert install(target) == 0
    have = (target / "AGENTS.md").read_bytes()
    assert have.startswith(before) and have.endswith(added), have[:80]


def test_an_up_to_date_crlf_agents_md_is_left_alone(target, capsys):
    data = b"# Mine\r\n\r\n" + block("\r\n")
    (target / "AGENTS.md").write_bytes(data)
    assert install(target) == 0
    assert "unchanged AGENTS.md rules block" in capsys.readouterr().out
    assert (target / "AGENTS.md").read_bytes() == data


def test_moved_claude_md_text_uses_the_line_ending_of_agents_md(target):
    (target / "AGENTS.md").write_bytes(b"# Mine\r\n" + OLD_BLOCK.replace("\n", "\r\n").encode())
    (target / "CLAUDE.md").write_bytes(b"from claude\nsecond\n")
    assert install(target, "--force") == 0
    data = (target / "AGENTS.md").read_bytes()
    assert b"from claude\r\nsecond\r\n\r\n" + BEGIN.encode() in data
    assert data.count(b"\n") == data.count(b"\r\n")


@pytest.mark.parametrize("data,eol", [
    (b"a -text\nb -text\n", "\n"),
    (b"a -text\r\nb -text\r\n", "\r\n"),
    (b"a -text\r\nb -text\n", "\n"),
    (b"a -text\nb -text\r\n", "\r\n"),
    (b"a -text", "\n"),
    (b"a -text\r\nb -text", "\r\n"),
], ids=["lf", "crlf", "mixed-ending-lf", "mixed-ending-crlf", "no-newline", "crlf-no-newline"])
def test_the_users_bytes_stay_and_a_second_install_changes_nothing(target, capsys, data, eol):
    """AGENTS.md and .gitattributes: what is added follows the last line ending."""
    agents, attrs = target / "AGENTS.md", target / ".gitattributes"
    agents.write_bytes(data)
    attrs.write_bytes(data)
    assert install(target, "--design") == 0
    end = eol.encode()
    closed = data if data.endswith(b"\n") else data + end
    assert agents.read_bytes() == closed + end + block(eol)
    dirs = install_claude.design_vendored_dirs(
        install_claude.design_files(guard_hook.pipeline_root()))
    added = [install_claude.GITATTRIBUTES_COMMENT, *(f"{d}/** -text" for d in dirs)]
    assert attrs.read_bytes() == closed + "".join(line + eol for line in added).encode()
    before = tree(target)
    assert install(target, "--design") == 0
    assert tree(target) == before
    capsys.readouterr()
    doctor(target)
    findings = [ln for ln in capsys.readouterr().out.splitlines() if ln.startswith("finding:")]
    assert findings and not [ln for ln in findings if "AGENTS.md" in ln], findings


# --- requirement 4: the impeccable script is only missing -------------------------------


def test_doctor_says_to_install_again_when_the_impeccable_script_is_only_missing(target, capsys):
    assert install(target, "--design") == 0
    (target / SCRIPT).unlink()
    capsys.readouterr()
    assert doctor(target) == 1
    line = next(ln for ln in capsys.readouterr().out.splitlines()
                if "design workflow incomplete" in ln)
    assert "is missing" in line and f"apipe install claude --design --repo {target.resolve()}" in line
    assert "replace" not in line


def test_doctor_says_to_replace_a_path_the_impeccable_script_cannot_be_written_at(target, capsys):
    assert install(target, "--design") == 0
    (target / SCRIPT).unlink()
    (target / SCRIPT).mkdir()
    capsys.readouterr()
    assert doctor(target) == 1
    assert "replace that path" in capsys.readouterr().out


# --- requirement 5: the doctor compares the generated workflow --------------------------


def installed_with_manifest(target: Path) -> Path:
    assert install(target) == 0
    commit_a_manifest(target)
    assert install(target) == 0
    return target / WORKFLOW


def workflow_warnings(target: Path, capsys, code: int = 0) -> list[str]:
    capsys.readouterr()
    have = doctor(target)
    out = capsys.readouterr().out
    assert have == code, out
    return [ln for ln in out.splitlines() if ln.startswith("warning:") and WORKFLOW in ln]


def test_doctor_is_silent_about_the_generated_workflow_also_with_crlf(target, capsys):
    path = installed_with_manifest(target)
    assert workflow_warnings(target, capsys) == []
    path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert workflow_warnings(target, capsys) == []


@pytest.mark.parametrize("change,says", [
    (lambda p: p.write_text("name: other\non: push\njobs: {}\n", encoding="utf-8"), "differs"),
    (lambda p: p.write_bytes(p.read_bytes() + b"# mine\n"), "differs"),
    (lambda p: p.write_bytes(b"\xff\xfe"), "cannot be compared"),
    (lambda p: p.unlink(), "is missing"),
], ids=["replaced", "edited", "unreadable", "removed"])
def test_doctor_warns_but_passes_when_the_workflow_differs(target, capsys, change, says):
    """A deliberate change cannot be told apart from damage, so this never fails."""
    change(installed_with_manifest(target))
    (line,) = workflow_warnings(target, capsys)
    assert says in line


def test_doctor_does_not_judge_the_workflow_without_a_manifest(target, capsys):
    assert install(target) == 0
    (target / WORKFLOW).parent.mkdir(parents=True)
    (target / WORKFLOW).write_text("name: mine\n", encoding="utf-8")
    assert workflow_warnings(target, capsys, code=1) == []  # 1: no manifest yet


def test_an_invalid_manifest_stops_the_doctor_before_the_workflow_comparison(target, capsys):
    """The roles check reads the manifest first (exit 2); the comparison does not crash either."""
    installed_with_manifest(target)
    (target / ".apipe" / "pipeline.yaml").write_text("version: 1\ngates: 3\n", encoding="utf-8")
    capsys.readouterr()
    assert doctor(target) == 2
    assert "gates: must be a mapping" in capsys.readouterr().err
    (line,) = install_claude._workflow_warnings(target.resolve())
    assert line.startswith(f"warning: {WORKFLOW} cannot be compared")


# --- upgrade and the shipped sentence ---------------------------------------------------

ENFORCEMENT = "The guard hook (where active) and the gates (in CI) enforce the rules."


def test_the_rules_block_says_where_the_rules_are_enforced():
    assert ENFORCEMENT in " ".join(install_claude.RULES_BODY.split())


def test_an_upgrade_of_an_unchanged_older_install_passes_the_doctor(target, capsys):
    installed_with_manifest(target)
    path = target / "AGENTS.md"
    data = path.read_bytes()
    start, stop = data.index(BEGIN.encode()), data.index(END.encode())
    path.write_bytes(data[:start] + f"{BEGIN}\nolder rules\n".encode() + data[stop:])
    (target / WORKFLOW).write_bytes((target / WORKFLOW).read_bytes() + b"# older generator\n")
    assert install(target) == 1  # as before: a block of another version needs --force
    assert install(target, "--force") == 0
    assert workflow_warnings(target, capsys) == []
