"""`apipe install claude` delivers the first-party skills its roles and `apipe run` need (#335)."""

from __future__ import annotations

import importlib.util
import json
import re
import subprocess
from pathlib import Path

import pytest

from agentic_pipeline import agent_roles, guard_hook, install_claude, testing_contracts
from agentic_pipeline.cli import main

REPO = Path(__file__).resolve().parents[1]
SKILL = ".claude/skills/testing-unit/SKILL.md"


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


def with_manifest(target: Path) -> None:
    assert install(target) == 0
    proposed = target / ".apipe" / "pipeline.yaml.proposed"
    (target / ".apipe" / "pipeline.yaml").write_text(
        proposed.read_text(encoding="utf-8"), encoding="utf-8")


def snapshot(target: Path) -> dict[Path, bytes]:
    return {p: p.read_bytes() for p in target.rglob("*") if p.is_file() and ".git" not in p.parts}


def _kanban_only() -> frozenset[str]:
    spec = importlib.util.spec_from_file_location(
        "sync_claude_skills", REPO / "scripts" / "sync_claude_skills.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.KANBAN_ONLY


def _all_skills() -> set[str]:
    return {p.parent.name for p in (REPO / "skills").glob("*/SKILL.md")}


def _vendored() -> set[str]:
    return {p.parent.name for p in (REPO / "skills").glob("*/VENDORED.md")}


def _skills_named_by_roles() -> set[str]:
    """Skill folder names a rendered role writes as `name`, `/name ...` or skills/name."""
    text = "\n".join(agent_roles.render_all(optional=True).values())
    named = re.findall(r"`/?([a-z0-9-]+)[` ]|skills/([a-z0-9-]+)", text)
    return {a or b for a, b in named} & _all_skills()


#: First-party skills that are not fit for a target. A new one is listed here or shipped.
LEFT_OUT: set[str] = set()
#: The skills #766 cleaned and added to the list.
CLEANED = ("abstraction-and-evaluation", "clean-architecture", "doc-index",
           "frontend-inspiration-sources", "frontend-ux", "repo-graph", "systems-under-the-hood")


def test_every_first_party_skill_is_shipped_or_listed_as_left_out():
    """A new skills/ folder must be shipped, listed as left out, Kanban-only or vendored."""
    shipped = set(install_claude.FIRST_PARTY_SKILLS)
    assert shipped == {*install_claude.RUN_SKILLS, "pipeline-init", *CLEANED}
    assert list(install_claude.FIRST_PARTY_SKILLS) == sorted(shipped)
    assert not shipped & LEFT_OUT
    assert _all_skills() - _vendored() - _kanban_only() == shipped | LEFT_OUT


def unmet_references(skill: str, shipped: set[str], folder: Path | None = None) -> list[str]:
    """Skills, scripts and reference files the rendered text of `skill` sends the agent to
    that a plain install does not deliver, unless the sentence marks them optional."""
    folder = folder or REPO / ".claude" / "skills" / skill
    unmet = []
    for doc in sorted(folder.rglob("*.md")):
        text = doc.read_text(encoding="utf-8").replace("\r\n", "\n")
        text = re.sub(r"\A---\n.*?\n---\n|<!--.*?-->", "", text, flags=re.DOTALL)
        for block in text.split("\n\n"):
            for sentence in re.split(r"(?<=[.!?])\s+", " ".join(block.split())):
                if re.search(r"optional|if installed", sentence, re.I):
                    continue
                named = {n for n in re.findall(r"`/?([a-z0-9-]+)`", sentence) if n in _all_skills()}
                named |= set(re.findall(r"`([a-z0-9-]+)`(?:'s `| skill\b| pass\b)", sentence))
                named |= set(re.findall(
                    r"\b(?:[Uu]se|[Ll]oad|[Rr]un)\b[^.`]{0,20}`([a-z0-9]+(?:-[a-z0-9]+)+)`", sentence))
                unmet += sorted(named - shipped - {skill})
                sentence = re.sub(r"https?://\S+", "", sentence)  # a web page is not a file here
                unmet += [rel for rel in re.findall(r"\b(?:references|scripts|docs)/[\w./-]+\.\w+",
                                                    sentence) if not (folder / rel).is_file()]
    return unmet


@pytest.mark.parametrize("skill", install_claude.FIRST_PARTY_SKILLS)
def test_a_shipped_skill_only_sends_the_agent_to_what_is_shipped(skill):
    assert unmet_references(skill, set(install_claude.FIRST_PARTY_SKILLS)) == []


def test_the_reference_check_catches_a_skill_that_cannot_be_followed(tmp_path):
    (tmp_path / "SKILL.md").write_text(
        "Load `impeccable` for critique, run `web-ui-screenshots` and the `dogfood` pass.\n\n"
        "Run `scripts/check_contrast.py`. Use `frontend-polish`'s tooling.\n\n"
        "`gatekeeper` is optional.\n", encoding="utf-8")
    unmet = unmet_references("demo", set(install_claude.FIRST_PARTY_SKILLS), tmp_path)
    assert {"impeccable", "frontend-polish", "web-ui-screenshots", "dogfood",
            "scripts/check_contrast.py"} <= set(unmet)
    assert "gatekeeper" not in unmet


#: What works only under Hermes, its Kanban board or this repository (#766).
ONLY_THERE = re.compile(
    r"hermes|kanban|\bterminal\(|`terminal`|web_extract|@[a-z]+-worker\b"
    r"|\b(?:pipeline-worker|pipeline-intake|gatekeeper|completion_contract)\b"
    r"|(?<![\w./-])skills/[a-z]|\bdevops/|\bJanne\b|\bthis (?:host|card|profile)\b"
    r"|\bcard's\b|\btask card\b|\b(?:worker|live|across) profiles?\b"
    r"|\b(?:backend|frontend)-worker profile\b", re.IGNORECASE)


def only_there(folder: Path) -> list[str]:
    """Every banned word in the rendered files of one skill; the banner comment is not text."""
    found = []
    for doc in sorted(folder.rglob("*.md")):
        text = re.sub(r"<!--.*?-->", "", doc.read_text(encoding="utf-8"), flags=re.DOTALL)
        found += [f"{doc.name}: {m.group(0)}" for m in ONLY_THERE.finditer(text)]
    return found


@pytest.mark.parametrize("skill", install_claude.FIRST_PARTY_SKILLS)
def test_a_shipped_skill_has_no_hermes_or_kanban_words(skill):
    assert only_there(REPO / ".claude" / "skills" / skill) == []


@pytest.mark.parametrize("text", [
    "Run it with `terminal(command=\"ls\")`.", "Intake pins the Kanban card.",
    "Ask @backend-worker.", "Do not edit `skills/impeccable`.", "`pipeline-worker` owns it.",
    "See `devops/memory-limit-diagnostics`.", "Installed on the worker profiles.",
    "A Hermes tool.",
])
def test_the_word_check_refuses(tmp_path, text):
    (tmp_path / "SKILL.md").write_text(text, encoding="utf-8")
    assert only_there(tmp_path)


def test_the_cleaned_skills_are_installed_once_and_the_doctor_is_clean(target):
    assert install(target) == 0
    for name in CLEANED:
        assert (target / ".claude" / "skills" / name / "SKILL.md").is_file(), name
    before = snapshot(target)
    assert install(target) == 0
    assert snapshot(target) == before
    with_manifest(target)
    assert doctor(target) == 0


def test_shipped_skills_hold_nothing_that_only_this_repository_or_one_product_has():
    for name in install_claude.FIRST_PARTY_SKILLS:
        for doc in (REPO / "skills" / name).rglob("*.md"):
            text = doc.read_text(encoding="utf-8")
            for only_here in ("tests/v2", "55432", "P1 fixture", "pnpm acceptance"):
                assert only_here not in text, f"{name}: {only_here}"


def test_the_run_strategy_skills_are_in_the_list():
    need = {f"testing-{layer}" for layer in ("foundations", *testing_contracts.LAYERS)}
    assert need <= set(install_claude.FIRST_PARTY_SKILLS)


def test_skills_named_by_roles_and_the_run_exist_after_install(target):
    assert install(target) == 0
    named = _skills_named_by_roles()
    assert not named & _kanban_only(), "a role refers to a Kanban-only skill, which is never installed"
    need = named - _vendored()
    need |= {f"testing-{layer}" for layer in ("foundations", *testing_contracts.LAYERS)}
    need.add("pipeline-init")
    for name in sorted(need):
        assert (target / ".claude" / "skills" / name / "SKILL.md").is_file(), name
    assert (target / ".claude/skills/pipeline-init/references/graph.md").is_file()
    for name in _kanban_only() | _vendored():
        assert not (target / ".claude" / "skills" / name).exists(), name


def test_vendored_skills_named_by_roles_arrive_with_the_design_flag(target):
    named = _skills_named_by_roles() & _vendored()
    assert {"emil-design-eng", "animate", "impeccable"} <= named
    assert install(target, "--design") == 0
    for name in sorted(named):
        assert (target / ".claude" / "skills" / name / "SKILL.md").is_file(), name


def test_second_install_changes_nothing(target, capsys):
    assert install(target) == 0
    before = snapshot(target)
    capsys.readouterr()
    assert install(target) == 0
    assert "unchanged first-party skills" in capsys.readouterr().out
    assert snapshot(target) == before


def record(target: Path) -> dict:
    return json.loads((target / ".apipe" / "station.json").read_text(encoding="utf-8"))


OTHER = ".claude/skills/testing-security/SKILL.md"
MINE = b"my own testing-unit rules\n"
GRAPH = ".claude/skills/pipeline-init/references/graph.md"


def put(target: Path, rel: str, data: bytes) -> None:
    (target / rel).parent.mkdir(parents=True, exist_ok=True)
    (target / rel).write_bytes(data)


@pytest.mark.parametrize("extra", [(), ("--force",)])
def test_own_skill_with_a_shipped_name_is_kept_on_a_first_install(target, capsys, extra):
    put(target, ".claude/skills/pipeline-init/SKILL.md", MINE)
    assert install(target, *extra) == 0
    out = capsys.readouterr().out
    assert "kept your own .claude/skills/pipeline-init (SKILL.md)" in out
    assert "remove" in out and "apipe install claude" in out
    assert (target / ".claude/skills/pipeline-init/SKILL.md").read_bytes() == MINE
    # the folder is the user's as a whole: none of our references/ is mixed in
    assert not (target / ".claude/skills/pipeline-init/references").exists()
    assert (target / SKILL).is_file()
    assert not any("pipeline-init" in rel for rel in record(target)["skills"])


def test_an_edited_shipped_skill_survives_a_forced_upgrade_and_can_be_taken_back(target, capsys):
    assert install(target) == 0
    shipped = (target / GRAPH).read_bytes()
    put(target, GRAPH, MINE)
    (target / ".claude/skills/pipeline-init/references/ui.md").unlink()
    (target / SKILL).unlink()
    capsys.readouterr()
    assert install(target, "--force") == 0
    assert "kept your own .claude/skills/pipeline-init (references/graph.md)" in capsys.readouterr().out
    assert (target / GRAPH).read_bytes() == MINE
    assert not (target / ".claude/skills/pipeline-init/references/ui.md").exists()
    assert (target / SKILL).is_file()  # other folders are still restored
    (target / GRAPH).unlink()
    assert install(target) == 0
    assert (target / GRAPH).read_bytes() == shipped
    assert (target / ".claude/skills/pipeline-init/references/ui.md").is_file()


def test_an_untouched_older_shipped_version_is_updated(target, monkeypatch):
    current = install_claude.skill_files
    with monkeypatch.context() as m:
        m.setattr(install_claude, "skill_files",
                  lambda root=None: {**current(root), SKILL: (b"older shipped\n", True)})
        assert install(target) == 0
    put(target, SKILL, b"older shipped\r\n")  # a CRLF checkout of it is still untouched
    assert install(target) == 0
    assert (target / SKILL).read_bytes() == current(REPO)[SKILL][0]
    assert doctor_output_has_no_skill_finding(target)


def doctor_output_has_no_skill_finding(target: Path) -> bool:
    findings, _notes = install_claude._skill_findings(target, REPO)
    return not findings


def test_a_record_without_hashes_keeps_what_differs(target, capsys):
    """An older station wrote no hashes: a differing file cannot be told from the user's."""
    assert install(target) == 0
    old = record(target)
    del old["skills"]
    (target / ".apipe" / "station.json").write_text(json.dumps(old), encoding="utf-8")
    put(target, SKILL, MINE)
    (target / OTHER).unlink()
    assert install(target, "--force") == 0
    assert (target / SKILL).read_bytes() == MINE
    assert (target / OTHER).is_file()
    assert OTHER in record(target)["skills"] and SKILL not in record(target)["skills"]


@pytest.mark.parametrize("skills", ["junk", ["x"], {SKILL: 7}])
def test_a_malformed_hash_record_keeps_what_differs(target, skills):
    assert install(target) == 0
    old = record(target) | {"skills": skills}
    (target / ".apipe" / "station.json").write_text(json.dumps(old), encoding="utf-8")
    put(target, SKILL, MINE)
    assert install(target, "--force") == 0
    assert (target / SKILL).read_bytes() == MINE


def test_doctor_names_a_kept_skill_as_a_note_and_stays_green(target, capsys):
    with_manifest(target)
    put(target, SKILL, MINE)
    capsys.readouterr()
    assert doctor(target) == 0
    out = capsys.readouterr().out
    assert "note: kept your own .claude/skills/testing-unit (SKILL.md)" in out
    assert "finding:" not in out


def test_install_and_doctor_name_the_missing_design_skills_in_one_line(target, capsys):
    with_manifest(target)
    for run in (install, doctor):
        capsys.readouterr()
        assert run(target) == 0
        lines = [ln for ln in capsys.readouterr().out.splitlines() if "design skills not installed" in ln]
        assert len(lines) == 1 and "--design" in lines[0], lines
        for name in _vendored():
            assert name in lines[0]
    assert install(target, "--design") == 0
    for run in (install, doctor):
        capsys.readouterr()
        assert run(target) == 0
        assert "design skills not installed" not in capsys.readouterr().out


def test_install_points_at_the_pipeline_init_skill(target, capsys):
    assert install(target) == 0
    assert "`pipeline-init` skill" in capsys.readouterr().out


def test_dry_run_names_the_skills_and_writes_none(target, capsys):
    assert install(target, "--dry-run") == 0
    assert "would write first-party skills" in capsys.readouterr().out
    assert not (target / ".claude" / "skills").exists()


def test_doctor_reports_a_removed_skill_and_is_clean_after_reinstall(target, capsys):
    with_manifest(target)
    assert doctor(target) == 0
    (target / SKILL).unlink()
    capsys.readouterr()
    assert doctor(target) == 1
    out = capsys.readouterr().out
    assert f"skill file missing: {SKILL}; run `apipe install claude --repo " in out
    assert install(target) == 0
    assert doctor(target) == 0


def test_doctor_reports_an_outdated_skill_with_the_install_command(target, capsys):
    with_manifest(target)
    current = install_claude.skill_files(REPO)[SKILL][0]
    old = record(target)
    put(target, SKILL, b"older shipped\n")
    old["skills"][SKILL] = install_claude._skill_hash(b"older shipped\n")
    (target / ".apipe" / "station.json").write_text(json.dumps(old), encoding="utf-8")
    capsys.readouterr()
    assert doctor(target) == 1
    assert f"skill file outdated: {SKILL}; run `apipe install claude --repo " in capsys.readouterr().out
    assert install(target) == 0
    assert (target / SKILL).read_bytes() == current
    assert doctor(target) == 0


def test_crlf_skill_copies_are_not_drift(target, capsys):
    with_manifest(target)
    for path in (target / ".claude" / "skills").rglob("*.md"):
        path.write_bytes(path.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    assert doctor(target) == 0
    capsys.readouterr()
    assert install(target) == 0
    assert "unchanged first-party skills" in capsys.readouterr().out


def test_crlf_station_checkout_installs_lf(target, tmp_path):
    root = tmp_path / "station"
    for name in install_claude.FIRST_PARTY_SKILLS:
        path = root / ".claude" / "skills" / name / "SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"a\r\nb\r\n")
    files = install_claude.skill_files(root)
    assert files[SKILL] == (b"a\nb\n", True)


def test_a_missing_skill_source_fails_the_install_and_writes_nothing(target, monkeypatch, capsys):
    monkeypatch.setattr(install_claude, "FIRST_PARTY_SKILLS", ("no-such-skill",))
    assert install(target) == 2
    assert "no-such-skill" in capsys.readouterr().err
    assert not (target / ".claude").exists()


def test_doctor_reports_skills_it_cannot_check(target, monkeypatch, capsys):
    with_manifest(target)
    monkeypatch.setattr(install_claude, "FIRST_PARTY_SKILLS", ("no-such-skill",))
    capsys.readouterr()
    assert doctor(target) == 1
    assert "skills cannot be checked" in capsys.readouterr().out
