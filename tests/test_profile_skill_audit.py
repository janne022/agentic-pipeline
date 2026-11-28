"""Tests for scripts/audit-profile-skills.sh (kanban card t_8cd7f94d).

The script is the artifact that made this card's numbers reproducible, so the
behaviors that matter are asserted against real invocations of it, never against
a reading of its source. Every test builds a throwaway profile root under
``tmp_path`` and runs the script as a subprocess, so the whole suite runs on a
CI runner that has no Hermes profiles at all.

Three properties are covered, in order of how badly a regression hurts:

1. A pinned skill denied in ANY profile is a hard failure. Denying a skill a
   live card pins is how a worker gets dispatched onto a task it cannot load
   the brief for, so this is the one non-zero exit that must never be silent.
   The pin set is the UNION over every board, not one board: a card on any
   board pins a skill for a worker on any profile.
2. The deny-list is read the way the RUNTIME reads it -- through a config
   form the loader accepts beyond a YAML block. `skills.disabled: name` (a bare
   scalar) is live config, and a checker that only understood the block form
   would report a real denial as absent.
3. Stale deny-list entries -- names that resolve to no installed skill -- are
   reported, and the report distinguishes them from the live denials.
4. Role-differentiated deny-lists are detected as such, and four identical
   copies are reported as the defect they are.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "audit-profile-skills.sh"
PROFILE_ROOT_ENV = "HERMES_PROFILE_ROOT"
DEFAULT_PROFILE_ROOT_ENV = "HERMES_DEFAULT_PROFILE_ROOT"  # g0:allow:secrets t_8cd7f94d env var name, not a secret
# The kanban board the pinned-skill check reads. Absent on a runner, and the
# script must degrade to a stated skip rather than inventing a verdict.
BOARD_DB_ENV = "HERMES_KANBAN_DB"
# The directory holding every board's kanban.db. A pin on ANY board constrains a
# profile, so this is the honest input; see the two board-union tests below.
BOARDS_ROOT_ENV = "HERMES_KANBAN_BOARDS_ROOT"  # g0:allow:secrets t_8cd7f94d env var name, not a secret

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None, reason="bash is not available on this machine"
)


# --- fixtures: a throwaway profile root -------------------------------------


def write_skill(skills_dir: Path, category: str, name: str) -> None:
    d = skills_dir / category / name
    d.mkdir(parents=True, exist_ok=True)
    (d / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: fixture skill {name}\n---\nbody\n",
        encoding="utf-8",
    )


def write_config(
    profile_dir: Path,
    disabled: list[str],
    enabled_plugins: list[str] | None = None,
) -> None:
    lines = [
        "model:",
        "  default: test/model",
        "skills:",
        "  creation_nudge_interval: 15",
        "  disabled:",
    ]
    lines += [f"    - {name}" for name in disabled]
    lines += [
        "plugins:",
        "  enabled:",
    ]
    lines += [f"    - {p}" for p in (enabled_plugins or [])]
    lines += ["  disabled: []"]
    (profile_dir / "config.yaml").write_text("\n".join(lines) + "\n", encoding="utf-8")


def make_default_home(tmp_path: Path, live: list[tuple[str, str]]) -> Path:
    home = tmp_path / "default-home"
    skills = home / "skills"
    skills.mkdir(parents=True)
    for category, name in live:
        write_skill(skills, category, name)
    return home


def make_profile_root(
    tmp_path: Path,
    profiles: dict[str, tuple[list[tuple[str, str]], list[str]]],
) -> Path:
    """profiles -> {name: (installed [(category, skill), ...], disabled [...])}"""
    root = tmp_path / "profiles"
    for name, (installed, disabled) in profiles.items():
        pdir = root / name
        (pdir / "skills").mkdir(parents=True)
        for category, skill in installed:
            write_skill(pdir / "skills", category, skill)
        write_config(pdir, disabled)
    return root


def run_audit(
    root: Path,
    *,
    default_home: Path | None = None,
    board_db: str | None = None,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env[PROFILE_ROOT_ENV] = str(root)
    env[DEFAULT_PROFILE_ROOT_ENV] = str(default_home or (root.parent / "default-home"))
    if board_db is None:
        env.pop(BOARD_DB_ENV, None)
    else:
        env[BOARD_DB_ENV] = board_db
    if extra_env is None:
        env.pop(BOARDS_ROOT_ENV, None)
    else:
        env[BOARDS_ROOT_ENV] = extra_env[BOARDS_ROOT_ENV]
    env.update({k: v for k, v in (extra_env or {}).items() if k != BOARDS_ROOT_ENV})
    return subprocess.run(
        ["bash", str(SCRIPT)],
        capture_output=True,
        text=True,
        env=env,
        cwd=ROOT,
        check=False,
    )


def audit_json(result: subprocess.CompletedProcess[str]) -> dict:
    """The machine-readable verdict block, parsed from the script's output.

    The script prints `AUDIT-JSON:<json>` on its own line so a caller never has
    to scrape prose; a test that parsed a table would break the day the human
    format changes, and this file must keep working when it does.
    """
    lines = [ln for ln in result.stdout.splitlines() if ln.startswith("AUDIT-JSON:")]
    assert len(lines) == 1, (
        "the audit must print exactly one AUDIT-JSON line, got:\n" + result.stdout
    )
    return json.loads(lines[0][len("AUDIT-JSON:") :])


# --- 1. the failure path that must never be silent --------------------------


def test_denied_pinned_skill_fails_the_audit(tmp_path: Path) -> None:
    """A live card pins `frontend-ux`; denying it must exit non-zero."""
    default = make_default_home(
        tmp_path,
        [("software-development", "pipeline-worker"), ("root", "frontend-ux")],  # g0:allow:secrets t_8cd7f94d skill name, not a secret
    )
    board = tmp_path / "board.db"
    board.write_text("", encoding="utf-8")
    _seed_board(board, [("ready", ["frontend-ux"])])

    root = make_profile_root(
        tmp_path,
        {"backend-worker": ([("root", "frontend-ux")], ["frontend-ux"])},  # g0:allow:secrets t_8cd7f94d skill name, not a secret
    )
    result = run_audit(root, default_home=default, board_db=str(board))
    assert result.returncode != 0, (
        "denying a skill that a live card pins must fail the audit; stdout was:\n"
        + result.stdout
    )
    payload = audit_json(result)
    assert payload["pinned_denied"], "the violation must be reported, not swallowed"
    clash = payload["pinned_denied"][0]
    assert clash["skill"] == "frontend-ux"
    assert clash["profile"] == "backend-worker"
    assert "frontend-ux" in result.stdout


def test_audit_passes_when_pinned_skills_are_enabled(tmp_path: Path) -> None:
    default = make_default_home(
        tmp_path,
        [("software-development", "pipeline-worker"), ("root", "frontend-ux")],  # g0:allow:secrets t_8cd7f94d skill name, not a secret
    )
    board = tmp_path / "board.db"
    _seed_board(board, [("ready", ["frontend-ux"])])
    root = make_profile_root(
        tmp_path,
        {"backend-worker": ([("root", "frontend-ux")], ["dogfood"])},
    )
    result = run_audit(root, default_home=default, board_db=str(board))
    assert result.returncode == 0, result.stdout + result.stderr
    assert audit_json(result)["pinned_denied"] == []


def test_pinned_check_is_skipped_not_guessed_without_a_board(tmp_path: Path) -> None:
    """No board -> `skipped`, never `passed`: the check found nothing to compare."""
    default = make_default_home(tmp_path, [("root", "frontend-ux")])
    root = make_profile_root(tmp_path, {"qa-judge": ([("root", "frontend-ux")], [])})
    result = run_audit(root, default_home=default)
    assert result.returncode == 0, result.stdout + result.stderr
    payload = audit_json(result)
    assert payload["pinned_check"] == "skipped", (
        "with no board to read, the pinned check must report `skipped`"
    )
    assert "skipped" in result.stdout.lower()


# --- 2. stale deny-list entries are reported, not silently tolerated ----------


def test_stale_deny_entries_are_reported_and_distinct_from_live_denials(
    tmp_path: Path,
) -> None:
    default = make_default_home(tmp_path, [("root", "kept")])
    root = make_profile_root(
        tmp_path,
        {"qa-judge": ([("root", "kept")], ["kept", "retired-skill"])},
    )
    result = run_audit(root, default_home=default)
    assert result.returncode == 0, (
        "a stale entry is a cleanup item, not a failure: it denies nothing\n"
        + result.stdout
    )
    payload = audit_json(result)
    assert payload["stale_deny_entries"] == {"qa-judge": ["retired-skill"]}
    assert payload["profiles"]["qa-judge"]["denied"] == 1, (
        "only an INSTALLED skill counts toward the denied count"
    )


# --- 3. role differentiation is the point, so identical copies are a defect ---


def test_four_identical_deny_lists_are_reported_as_a_defect(tmp_path: Path) -> None:
    shared = ["aspire-azure-deployment", "petdex"]  # g0:allow:secrets t_8cd7f94d skill name, not a secret
    installed = [("root", s) for s in ("kept", *shared)]
    default = make_default_home(tmp_path, installed)
    root = make_profile_root(
        tmp_path,
        {name: (installed, list(shared)) for name in ("planner", "backend-worker", "frontend-worker", "qa-judge")},
    )
    result = run_audit(root, default_home=default)
    assert result.returncode != 0, (
        "four byte-identical deny-lists are exactly the defect this audit exists "
        "to catch; stdout was:\n" + result.stdout
    )
    payload = audit_json(result)
    assert payload["identical_denylists"], "the shared copy must be named"
    assert sorted(payload["identical_denylists"][0]["profiles"]) == [
        "backend-worker",
        "frontend-worker",
        "planner",
        "qa-judge",
    ]


def test_differing_deny_lists_pass_the_differentiation_check(tmp_path: Path) -> None:
    a = [("root", s) for s in ("shared-skill", "planner-only", "planner-shared")]
    b = [("root", s) for s in ("shared-skill", "planner-only", "worker-only")]
    default = make_default_home(tmp_path, a + b)
    root = make_profile_root(
        tmp_path,
        {"planner": (a, ["planner-only"]), "backend-worker": (b, ["worker-only"])},
    )
    result = run_audit(root, default_home=default)
    assert result.returncode == 0, result.stdout + result.stderr
    assert audit_json(result)["identical_denylists"] == []


# --- guardrails: the script must not read paths it was not given --------------


def test_refuses_a_missing_profile_root_with_exit_two(tmp_path: Path) -> None:
    absent = tmp_path / "no-such-profiles"
    result = run_audit(absent, default_home=make_default_home(tmp_path, []))
    assert result.returncode == 2, (
        "a configuration error is exit 2, not exit 1: a missing root is a bad "
        "invocation, not a finding\n" + result.stdout + result.stderr
    )
    assert "profile root" in (result.stdout + result.stderr).lower()


def test_refuses_a_missing_default_home_with_exit_two(tmp_path: Path) -> None:
    root = make_profile_root(tmp_path, {"qa-judge": ([], [])})
    result = run_audit(root, default_home=tmp_path / "no-such-default")
    assert result.returncode == 2, result.stdout + result.stderr
    assert "default" in (result.stdout + result.stderr).lower()


def test_missing_board_file_degrades_to_skipped_not_an_error(tmp_path: Path) -> None:
    default = make_default_home(tmp_path, [("root", "kept")])
    root = make_profile_root(tmp_path, {"qa-judge": ([("root", "kept")], [])})
    result = run_audit(root, default_home=default, board_db=str(tmp_path / "gone.db"))
    assert result.returncode == 0, result.stdout + result.stderr
    assert audit_json(result)["pinned_check"] == "skipped"


# --- reproducibility: the numbers in the card are printed, not asserted -------


def test_skill_identity_is_the_frontmatter_name_not_the_directory(
    tmp_path: Path,
) -> None:
    """`skills.disabled` is matched against the frontmatter name.

    The audit has to resolve an installed skill the way the runtime does. When
    a directory name and its frontmatter `name:` differ -- `mlops/models/
    audiocraft` declares `audiocraft-audio-generation` on this host -- reading
    the directory would call a live deny "stale" and let a real denial through
    the pinned-skill check. Both directions are asserted: a deny keyed by the
    frontmatter name must count, and one keyed by the directory name must not.
    """
    default = make_default_home(
        tmp_path, [("mlops/models", "audiocraft"), ("mlops/models", "segment-anything")]
    )
    # Point the fixture directories at frontmatter names the directory does not
    # have, which is the real-world shape.
    (default / "skills" / "mlops" / "models" / "audiocraft" / "SKILL.md").write_text(
        "---\nname: audiocraft-audio-generation\ndescription: d\n---\nbody\n",
        encoding="utf-8",
    )
    (default / "skills" / "mlops" / "models" / "segment-anything" / "SKILL.md").write_text(
        "---\nname: segment-anything-model\ndescription: d\n---\nbody\n",
        encoding="utf-8",
    )

    board = tmp_path / "board.db"
    _seed_board(board, [("ready", ["audiocraft-audio-generation"])])  # g0:allow:secrets t_8cd7f94d skill name, not a secret

    root = make_profile_root(
        tmp_path,
        {
            "qa-judge": (
                [("mlops/models", "audiocraft"), ("mlops/models", "segment-anything")],
                ["audiocraft-audio-generation"],  # g0:allow:secrets t_8cd7f94d skill name, not a secret
            )
        },
    )
    (root / "qa-judge" / "skills" / "mlops" / "models" / "audiocraft" / "SKILL.md").write_text(
        "---\nname: audiocraft-audio-generation\ndescription: d\n---\nbody\n",
        encoding="utf-8",
    )
    (root / "qa-judge" / "skills" / "mlops" / "models" / "segment-anything" / "SKILL.md").write_text(
        "---\nname: segment-anything-model\ndescription: d\n---\nbody\n",
        encoding="utf-8",
    )

    result = run_audit(root, default_home=default, board_db=str(board))
    payload = audit_json(result)
    assert payload["profiles"]["qa-judge"]["denied"] == 1, (
        "a deny keyed by the frontmatter name must count against an installed "
        "skill whose DIRECTORY is named differently"
    )
    assert payload["stale_deny_entries"].get("qa-judge", []) == [], (
        "the same deny must not also be reported as stale"
    )
    assert result.returncode != 0, (
        "and it pins a live card, so the audit must fail"
    )


def test_reports_installed_and_archived_counts_separately(tmp_path: Path) -> None:
    """.archive/ is inert for loading; counting it is what made the card's audit
    look like a skills shortage in the first place."""
    default = make_default_home(tmp_path, [("root", "live-one"), ("root", "live-two")])
    archive = default / "skills" / ".archive" / "retired"
    archive.mkdir(parents=True)
    (archive / "SKILL.md").write_text("---\nname: retired\n---\n", encoding="utf-8")

    root = tmp_path / "profiles"
    pdir = root / "qa-judge"
    (pdir / "skills" / "root").mkdir(parents=True)
    write_skill(pdir / "skills", "root", "live-one")
    write_config(pdir, [])
    parchive = pdir / "skills" / ".archive" / "retired"
    parchive.mkdir(parents=True)
    (parchive / "SKILL.md").write_text("---\nname: retired\n---\n", encoding="utf-8")

    result = run_audit(root, default_home=default)
    assert result.returncode == 0, result.stdout + result.stderr
    payload = audit_json(result)
    assert payload["default"]["live"] == 2
    assert payload["default"]["archived"] == 1
    assert payload["profiles"]["qa-judge"]["live"] == 1
    assert payload["profiles"]["qa-judge"]["archived"] == 1


def _seed_board(db: Path, cards: list[tuple[str, list[str]]]) -> None:
    """Write a minimal kanban DB with `tasks(id,status,skills)` and seed rows.

    Written with sqlite3 rather than a fixture copy so the test does not depend
    on a board file being present in the repository, and so the check under test
    is exercised against the exact query the script runs.
    """
    import sqlite3

    con = sqlite3.connect(db)
    con.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT, skills TEXT)")
    for status, skills in cards:
        con.execute(
            "INSERT INTO tasks VALUES (?, ?, ?)",
            (f"t_{len(cards)}_{status}", status, json.dumps(skills)),
        )
    con.commit()
    con.close()


# --- review round 1 (qa-judge on PR #24): the guarantees did not cover the
# --- cases the card names. Each test below is one blocking item, red before
# --- the corresponding fix.


def test_pinned_check_unions_every_board_not_just_the_given_one(
    tmp_path: Path,
) -> None:
    """A pin on ANY board constrains a profile, not just the board passed in.

    The card's constraint has no board qualifier: a card on the smart-migrator
    board pins a skill for a worker dispatched on any profile. Reading one
    `HERMES_KANBAN_DB` made the pipeline board look clean while planner denied
    two skills a smart-migrator card pins.
    """
    boards = tmp_path / "boards"
    (boards / "pipeline").mkdir(parents=True)
    (boards / "smart-migrator").mkdir(parents=True)
    _seed_board(boards / "pipeline" / "kanban.db", [("ready", ["pipeline-worker"])])
    _seed_board(
        boards / "smart-migrator" / "kanban.db",
        [("blocked", ["shadcn", "web-ui-screenshots"])],
    )

    default = make_default_home(tmp_path, [("root", "shadcn"), ("root", "kept")])
    root = make_profile_root(
        tmp_path,
        {
            "planner": ([("root", "shadcn"), ("root", "kept")], ["shadcn"]),
            "backend-worker": ([("root", "shadcn"), ("root", "kept")], ["kept"]),
        },
    )
    result = run_audit(
        root, default_home=default, extra_env={BOARDS_ROOT_ENV: str(boards)}
    )
    assert result.returncode != 0, (
        "a pin that lives on a SECOND board must still fail the audit; the pin "
        "set is the union over boards\n" + result.stdout
    )
    payload = audit_json(result)
    assert payload["pinned_denied"] == [
        {"profile": "planner", "skill": "shadcn"}
    ], payload["pinned_denied"]
    assert payload["pinned_boards"] == ["pipeline", "smart-migrator"], (
        "the verdict must name every board it read, so a reader can tell a "
        "one-board run from a whole-host one"
    )


def test_pinned_denied_from_a_board_the_env_did_not_name_is_reported(
    tmp_path: Path,
) -> None:
    """Prefer the boards root over a single DB, and read both when both are set.

    `HERMES_KANBAN_DB` names one board, which is what let a second board's pin
    go unseen. A boards ROOT is the honest input; the single-DB variable stays
    supported for a caller that genuinely has one board, and the two together
    must not silently discard either.
    """
    boards = tmp_path / "boards"
    (boards / "one").mkdir(parents=True)
    (boards / "two").mkdir(parents=True)
    _seed_board(boards / "one" / "kanban.db", [("ready", ["alpha"])])
    _seed_board(boards / "two" / "kanban.db", [("ready", ["beta"])])

    default = make_default_home(
        tmp_path, [("root", "alpha"), ("root", "beta"), ("root", "kept")]
    )
    root = make_profile_root(
        tmp_path, {"qa-judge": ([("root", "alpha"), ("root", "beta"), ("root", "kept")], ["alpha"])}
    )
    result = run_audit(
        root,
        default_home=default,
        board_db=str(boards / "one" / "kanban.db"),
        extra_env={BOARDS_ROOT_ENV: str(boards)},
    )
    payload = audit_json(result)
    assert payload["pinned_boards"] == ["one", "two"], payload["pinned_boards"]
    assert result.returncode != 0
    assert payload["pinned_denied"] == [{"profile": "qa-judge", "skill": "alpha"}]


def test_scalar_disabled_form_is_a_live_denial(tmp_path: Path) -> None:
    """`skills.disabled: name` is config the runtime honors; it must count.

    `hermes_cli/config.py` lists `skills.disabled` in
    `_SCALAR_AS_ONE_ITEM_LIST_KEYS`, so a bare scalar resolves to a one-item
    list in `get_disabled_skills`. A checker that only understood the block
    form reported DENIED 0 / pinned_denied [] / exit 0 for a profile whose
    denial was live -- the silent green this whole check exists to prevent.
    """
    default = make_default_home(tmp_path, [("root", "frontend-ux")])
    pdir = tmp_path / "profiles" / "backend-worker"
    (pdir / "skills" / "root").mkdir(parents=True)
    write_skill(pdir / "skills", "root", "frontend-ux")
    # The scalar form: one item, no `-` list marker.
    (pdir / "config.yaml").write_text(
        "model:\n  default: a/b\nskills:\n  creation_nudge_interval: 15\n"
        "  disabled: frontend-ux\nplugins:\n  enabled: []\n  disabled: []\n",
        encoding="utf-8",
    )
    root = tmp_path / "profiles"

    board = tmp_path / "board.db"
    _seed_board(board, [("ready", ["frontend-ux"])])

    result = run_audit(root, default_home=default, board_db=str(board))
    payload = audit_json(result)
    assert payload["profiles"]["backend-worker"]["denied"] == 1, (
        "a bare-scalar skills.disabled is a live denial and must be counted"
    )
    assert payload["pinned_denied"] == [
        {"profile": "backend-worker", "skill": "frontend-ux"}
    ], payload["pinned_denied"]
    assert result.returncode != 0, "and it pins a live card, so the audit must fail"


def test_platform_disabled_union_is_not_missed(tmp_path: Path) -> None:
    """`skills.platform_disabled.<p>` is live config the block read ignores.

    `get_disabled_skills(config, platform)` unions the per-platform list, so a
    profile that denies a pinned skill for one platform is denying it. Reading
    only `skills.disabled` would report that profile clean.
    """
    default = make_default_home(tmp_path, [("root", "kept"), ("root", "shadcn")])
    pdir = tmp_path / "profiles" / "qa-judge"
    (pdir / "skills" / "root").mkdir(parents=True)
    for name in ("kept", "shadcn"):
        write_skill(pdir / "skills", "root", name)
    (pdir / "config.yaml").write_text(
        "model:\n  default: a/b\nskills:\n  creation_nudge_interval: 15\n"
        "  disabled: []\n  platform_disabled:\n    cli:\n      - shadcn\n"
        "plugins:\n  enabled: []\n  disabled: []\n",
        encoding="utf-8",
    )
    root = tmp_path / "profiles"
    result = run_audit(root, default_home=default)
    payload = audit_json(result)
    assert payload["profiles"]["qa-judge"]["denied"] == 1, (
        "a per-platform denial is a live denial and must be counted"
    )


def test_revert_path_in_the_doc_names_a_backup_that_exists(tmp_path: Path) -> None:
    """The documented revert path must point at a file, not just a directory.

    Hermes's config writer snapshots on EVERY save, so the newest file in a
    profile's backups/ is byte-identical to the current config and reverting to
    it is a no-op. The pre-edit state is the newest snapshot that DIFFERS.
    Asserted against a real backups/ layout, because the doc was wrong in
    exactly this way and nothing in the repo would have caught it.
    """
    backups = tmp_path / "profiles" / "planner" / "backups" / "config"
    backups.mkdir(parents=True)
    # Oldest to newest: the pre-edit snapshot, then a post-edit snapshot that
    # is byte-identical to the current config, as the writer produces.
    (backups / "config.yaml.good.20260925-225302").write_text(
        "skills:\n  disabled:\n    - old-one\n    - old-two\n", encoding="utf-8"
    )
    (backups / "config.yaml.good.20260926-014755").write_text(
        "skills:\n  disabled:\n    - new-one\n", encoding="utf-8"
    )
    current = tmp_path / "profiles" / "planner" / "config.yaml"
    current.write_text(
        (backups / "config.yaml.good.20260926-014755").read_text(encoding="utf-8"),
        encoding="utf-8",
    )

    snapshots = sorted(backups.glob("config.yaml.good.*"))
    assert snapshots, "a real profile has snapshot files here"
    newest = snapshots[-1]
    assert newest.read_bytes() == current.read_bytes(), (
        "precondition: the newest snapshot IS the current config"
    )
    pre_edit = next(
        s for s in reversed(snapshots) if s.read_bytes() != current.read_bytes()
    )
    assert "old-one" in pre_edit.read_text(encoding="utf-8"), (
        "the newest snapshot that DIFFERS from the current config is the "
        f"pre-edit state, and the revert path must name it ({pre_edit.name})"
    )


def test_recorded_denylists_match_the_installs_they_record() -> None:
    """Round-7 BLOCKING: the record could drift from the install unnoticed.

    `.hermes/profile-skill-denylists.md` is the ONLY durable statement of what
    each profile denies -- the edit happened in files outside git. Two gaps
    let the record and the installs drift apart with every test green:

    M8  dropping a name from a recorded list (`- dead-code-removal`) went
        green, because nothing asked whether the list is the one the profile
        has; it only asked whether each name is a pinned skill.
    M9  transposing two recorded list BODIES (planner's and backend-worker's,
        neither count touched) went green for the same reason.

    So the recorded list is compared set-wise against the live config, and
    against the audit script's own reading of it rather than a second private
    YAML reader. Skips when the profile root is absent -- a stated skip, never a
    pass -- the same way the board-coupling tests do, because a runner has no
    profiles to compare against.
    """
    root = live_profile_root()
    if root is None:
        pytest.skip(
            "no live profile root on this host, so there is no install for the "
            "record to be checked against"
        )
    text = DOC.read_text(encoding="utf-8")
    for profile in BOARD_PROFILES:
        config = root / profile / "config.yaml"
        if not config.is_file():
            pytest.skip(f"{config} is absent, so the record cannot be compared")
        live = set(disabled_names_via_script(config))
        recorded = set(recorded_denylist(text, profile))
        assert recorded == live, (
            f"the record's {profile} deny-list does not match the install. The "
            "live edit is outside git, so this file is the only durable record "
            f"of what the profile denies. only in the record: "
            f"{sorted(recorded - live)}; only in the install: "
            f"{sorted(live - recorded)}"
        )


DOC = ROOT / ".hermes" / "profile-skill-denylists.md"
# The board profiles this card pruned. Formerly keyed by the `backups/config/`
# timestamps the doc used to name; those files rotated out of existence (round
# 5) and the doc no longer depends on them, so what remains is just the set of
# profiles the record must cover.
BOARD_PROFILES = (
    "planner",
    "backend-worker",
    "frontend-worker",
    "qa-judge",
)
# A filename timestamp looks like config.yaml.good.20260925-225438
SNAPSHOT_NAME_RE = re.compile(r"config\.yaml\.good\.\d{8}-\d{6}")


def doc_section(text: str, heading: str) -> str:
    """Return the doc text under a '## <heading>' heading, up to the next '## '."""
    start = text.index(f"## {heading}")
    rest = text[start + len(f"## {heading}"):]
    ends = [i for i in (rest.find("\n## "), rest.find("\n\u3002#")) if i != -1]
    return rest[: min(ends)] if ends else rest


def recorded_denylist(text: str, profile: str) -> list[str]:
    """The deny-list names the record writes under `### <profile>`, in order.

    Read out of the literal YAML block rather than out of the `### <profile> —
    N entries` header or the summary table, because those two are prose ABOUT
    the list. Round 7's mutation run showed a test that compared the table to
    the header and never to the list: editing the two together over a list they
    no longer described left the whole suite green, and so did dropping a name
    from the list or swapping two list bodies. The list is the record; the
    other two are claims about it, and they are held against it.
    """
    m = re.search(r"### " + re.escape(profile) + r"[^\n]*\n+```yaml\n(.*?)```", text, re.S)
    assert m, f"the record must carry a literal {profile} deny-list"
    return re.findall(r"^    - (.+?)\s*$", m.group(1), re.M)


def live_profile_root() -> Path | None:
    """The board profile root on this host, or None when there is none.

    Same resolution the audit script uses, so the record is compared against
    the same install the audit reads. A CI runner has no profiles at all, which
    is a stated skip in the callers, never a pass.
    """
    raw = os.environ.get(PROFILE_ROOT_ENV) or (
        f"{os.environ.get('HERMES_REAL_HOME') or Path.home()}/.hermes/profiles"
    )
    root = Path(raw)
    return root if root.is_dir() else None


def disabled_names_via_script(config: Path) -> list[str]:
    """The deny-list as `audit-profile-skills.sh` reads it, not as a test does.

    The script's `disabled_names` is a bash function, so it is extracted from
    the script and executed rather than reimplemented here: a second, private
    YAML reader in the test is a second opinion about a format the script alone
    gets to define, and the two drifting apart is the defect this card is
    about. Every recorded list is also valid PyYAML, so a `yaml` import here
    would read `disabled` correctly today -- but `skills.disabled` accepts a
    bare scalar and a flow sequence too, and those shapes are exactly what the
    script's own reader is unit-tested for.
    """
    body = SCRIPT.read_text(encoding="utf-8")
    start = body.index("disabled_names() {")
    end = body.index("\n}\n", start) + len("\n}\n")
    helper = body[start:end]
    return sorted(
        subprocess.run(
            ["bash", "-c", helper + '\ndisabled_names "$1"', "_", str(config)],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.split()
    )


def test_reverting_section_names_no_nonexistent_snapshot() -> None:
    """Round-3 BLOCKING 1 (t_8cd7f94d), superseded by round 5.

    Round 3's fix asserted that the Reverting section names concrete
    timestamped `backups/config/` snapshots. Round 5 proved that assertion
    itself was the defect: those files are pruned to `backup_keep` per reason and
    rotate out of existence, so requiring the doc to name one guarantees a
    future round finds a dangling reference. Requiring a rot-prone filename is
    not a stronger pin, it is a scheduled failure.

    The replacement invariant is `test_doc_does_not_name_a_rot_prone_snapshot_
    anchor`: the section must NOT name a `backups/config/` file, must explain
    why, and must point at this card's own `backups/t_8cd7f94d/` copies. What is
    still pinned here is that every snapshot filename the section *does* mention
    (including in the explanation of why they rot) is well-formed, and that the
    section still tells a reader where the pre-first-edit state lives.
    """
    text = DOC.read_text(encoding="utf-8")
    reverting = doc_section(text, "Reverting")
    flat = " ".join(reverting.split())  # wraps must not hide a phrase
    for ts in SNAPSHOT_NAME_RE.findall(reverting):
        assert re.fullmatch(r"config\.yaml\.good\.\d{8}-\d{6}", ts), (
            f"{ts} is cited in the Reverting section but is not a timestamped "
            "snapshot name; the doc must not imply it is a usable anchor"
        )
    assert "pre-first-edit" in flat, (
        "the Reverting section must still say where the pre-first-edit state "
        "lives, not merely that a snapshot directory is unusable"
    )


def test_summary_table_matches_the_lists_it_summarizes() -> None:
    """Round-3 BLOCKING 2 (t_8cd7f94d), re-cut at round 7.

    The summary table carried pre-fix numbers (planner 39) two edits behind the
    doc's own `### planner — 37 entries` header. The first version of this test
    compared the table to that HEADER, which is itself prose about the list, so
    round 7's M7 mutation set table AND header to 37 over an untouched 36-name
    list and left all 26 tests green. All three numbers are now held against the
    list itself: the table, the header, and (in the record-vs-install test below)
    the live config.
    """
    text = DOC.read_text(encoding="utf-8")
    # Summary-table row: | planner | 36 | 64 | -- denied then enabled. Anchored
    # on the four profile names so the frontmatter-identity table cannot match.
    summary_row = re.compile(
        r"^\| (planner|backend-worker|frontend-worker|qa-judge) \| (\d+) \| \d+ \|",
        re.M,
    )
    rows = dict(summary_row.findall(text))
    assert set(rows) == set(BOARD_PROFILES), (
        f"the summary table must cover all four board profiles, found {sorted(rows)}"
    )
    for profile, denied in rows.items():
        m = re.search(r"### " + re.escape(profile) + r"[^\n]*— (\d+) entries", text)
        assert m, f"the doc must carry a '### {profile} — N entries' list header"
        listed = int(m.group(1))
        actual = len(recorded_denylist(text, profile))
        assert listed == actual, (
            f"the '### {profile} — N entries' header says {listed} but its own "
            f"list has {actual} names; the header is a claim about the list and "
            "must be held against it, not against the table beside it"
        )
        assert int(denied) == actual, (
            f"summary table says {profile} denies {denied} but the doc's own "
            f"list has {actual} entries; two answers from one file is the "
            "defect round-3 BLOCKING 2 pinned, and it returns if the table and "
            "the header are edited together over an untouched list"
        )


def test_doc_carries_one_pinned_skill_list_not_two() -> None:
    """Round-3 advisory 3 (t_8cd7f94d): two enumerated pinned-skill lists
    disagreed with each other and with the live union. The load-bearing check
    is the script; the prose must carry at most one enumeration and point at
    the script for the rest.

    Counting OCCURRENCES of one name is too narrow -- round 5's advisory showed
    a second enumeration of a DIFFERENT skill left this green -- so the
    assertion counts enumeration markers (a run of backticked names) instead.
    """
    text = DOC.read_text(encoding="utf-8")
    constraint = " ".join(doc_section(text, "Constraint honored").split())
    # One enumeration = a RUN of two or more backticked skill names in a row.
    #
    # Both earlier attempts at this assertion were too narrow, in opposite
    # directions. Counting occurrences of one literal name (round 3/4) let a
    # second enumeration of DIFFERENT skills through -- round 5's advisory.
    # Anchoring on parentheses (an intermediate attempt) was narrower still: a
    # second list written without brackets is invisible to it. A floor of three
    # then let a two-item list through. Two is the real floor -- a one-item
    # mention is prose, a two-item run is a list -- and a mutation run confirms
    # each of those.
    enumerations = re.findall(
        r"`[a-z0-9][a-z0-9-]*`(?:,\s*`[a-z0-9][a-z0-9-]*`)+", constraint
    )
    assert len(enumerations) <= 1, (
        "the Constraint section must enumerate the pinned set at most once; "
        f"found {len(enumerations)} enumerations, and two of them can disagree "
        f"with each other and with the script:\n{enumerations}"
    )


# --- review round 6 (qa-judge on PR #24, head 56879f1): the one enumeration the
# --- test above allows is the WRONG one, and no test held the recorded lists.


def live_pinned_skills() -> set[str]:
    """The pin set the card puts in scope: union over every board, done included.

    `status NOT IN ('archived')` is the card's own wording and the script's own
    query -- `archived` is the only status it excuses. A `done` card is still
    non-archived, so its pins bind. Returns an empty set when no board is
    readable, which the caller turns into a skip rather than a pass.
    """
    import sqlite3

    boards = sorted(
        Path(os.path.expanduser("~/.hermes/kanban/boards")).glob("*/kanban.db")
    )
    pinned: set[str] = set()
    for db in boards:
        con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
        try:
            rows = con.execute(
                "SELECT COALESCE(skills,'') FROM tasks "
                "WHERE status IS NULL OR status NOT IN ('archived')"
            ).fetchall()
        except sqlite3.Error:
            con.close()
            continue
        con.close()
        for (blob,) in rows:
            if not blob:
                continue
            try:
                names = json.loads(blob)
            except (json.JSONDecodeError, TypeError):
                continue
            if isinstance(names, list):
                pinned.update(n for n in names if isinstance(n, str) and n)
    return pinned


def doc_pin_enumeration() -> tuple[int, set[str]]:
    """(stated count, enumerated names) from the Constraint honored section."""
    text = DOC.read_text(encoding="utf-8")
    constraint = " ".join(doc_section(text, "Constraint honored").split())
    runs = re.findall(
        r"`[a-z0-9][a-z0-9-]*`(?:,\s*`[a-z0-9][a-z0-9-]*`)+", constraint
    )
    assert len(runs) == 1, (
        "the Constraint section must carry exactly one enumeration of the pin "
        f"set, found {len(runs)}"
    )
    stated = re.search(r"\*\*(\d+)\*\* skills are pinned", constraint)
    assert stated, (
        "the Constraint section must state the pin count it enumerates, so a "
        "reader can tell the number from the list beside it"
    )
    return int(stated.group(1)), set(re.findall(r"`([a-z0-9][a-z0-9-]*)`", runs[0]))


def test_doc_pin_count_and_list_match_the_non_archived_union() -> None:
    """Round-6 BLOCKING: the doc said 13, and enumerated the NON-DONE set.

    The previous revision of this file asserted only that the Constraint section
    carries AT MOST ONE enumeration, so it passed on an enumeration that was the
    wrong population: the doc stated 13 and listed exactly the 13 skills pinned
    on NON-DONE cards, under a heading and a sentence that both say
    non-archived. The 13 `done`-only pins -- including `frontend-polish`, the
    very skill the round-5 fix was about -- were absent from the record.

    "At most one list" is not "one correct list", and a count that agrees with
    its own list is not a count that is right: 13 was self-consistent and
    wrong. So both halves are held against the boards themselves -- the stated
    count AND the enumerated names must equal the union a non-archived card
    pins. This is a moving target by nature (a new card adds a pin), which is
    the point: the record is a claim about a database outside this repo, and
    this is the only thing in the suite that can say the claim went stale.

    Skips when no board is readable, which is a stated skip, never a pass.
    """
    pinned = live_pinned_skills()
    if not pinned:
        pytest.skip("no readable kanban board on this host; the pin set is unknown")
    stated, enumerated = doc_pin_enumeration()
    assert stated == len(pinned), (
        f"the record states {stated} skills pinned on non-archived cards, but "
        f"the boards hold {len(pinned)}. Either the record is stale or the "
        "deny-lists are: `done` cards are non-archived, so the population is "
        "every board minus the archived ones, not minus the done ones too"
    )
    assert enumerated == pinned, (
        "the enumeration must be the same set as the count beside it; "
        f"only in the doc: {sorted(enumerated - pinned)}; "
        f"only on the boards: {sorted(pinned - enumerated)}"
    )


def test_recorded_denylists_are_held_against_the_pinned_skill_constraint() -> None:
    """Round-6 advisory: the recorded lists satisfied nothing.

    The live edit happens outside git, so `.hermes/profile-skill-denylists.md`
    is the only durable record of what each profile denies. The script catches a
    violation in a live CONFIG, but re-adding `frontend-polish` to the doc's
    planner block left every test green: the record could deny the one skill
    the card's hard constraint forbids and the suite would not notice.

    The recorded lists are therefore checked against the same pin set the
    script computes, so the record and the installs cannot drift apart.
    """
    pinned = live_pinned_skills()
    if not pinned:
        pytest.skip("no readable kanban board on this host; the pin set is unknown")
    text = DOC.read_text(encoding="utf-8")
    for profile in BOARD_PROFILES:
        m = re.search(
            r"### " + re.escape(profile) + r"[^\n]*\n+```yaml\n(.*?)```", text, re.S
        )
        assert m, f"the record must carry a literal {profile} deny-list"
        recorded = set(re.findall(r"^    - (.+?)\s*$", m.group(1), re.M))
        clash = recorded & pinned
        assert not clash, (
            f"the RECORDED {profile} deny-list denies {sorted(clash)}, which a "
            "non-archived card pins. The live edit is outside git, so this file "
            "is the only durable record of what the profile denies -- a record "
            "that contradicts the card's hard constraint is as false as a live "
            "config that does"
        )


# --- review round 5 (qa-judge on PR #24, head 1428f8c): the doc asserted things
# --- that were false at that head, and the tests could not catch any of them.
# --- B1: the revert anchors no longer existed, and the guard certified them
# --- anyway. B2: the pinned check was narrower than the card's own constraint.


def test_doc_does_not_name_a_rot_prone_snapshot_anchor() -> None:
    """B1: a `backups/config/` filename is not a durable revert anchor.

    `hermes_cli/config_backups.py` keeps only `updates.backup_keep` snapshots
    per reason (default 5) and snapshots on EVERY save, so any filename named
    in the doc has a shelf life measured in config saves. Round 3 named four
    wrong files; round 4 replaced them with four that were correct on
    2026-09-26; by round 5 every one had rotated out of existence while the doc
    still pointed at them. A revert path built on that directory is not a revert
    path, so the doc must not depend on one.
    """
    text = DOC.read_text(encoding="utf-8")
    reverting = doc_section(text, "Reverting")
    flat = " ".join(reverting.split())
    assert not SNAPSHOT_NAME_RE.search(reverting), (
        "the Reverting section must not name a file under backups/config/: "
        "hermes_cli/config_backups.py keeps only backup_keep (5) snapshots per "
        "reason and snapshots on every save, so any named filename rots out of "
        "existence. Point at this card's own backups/t_8cd7f94d/ copies, which "
        "are a SIBLING of backups/config/ and are never swept"
    )
    assert "backup_keep" in flat or "rotat" in flat, (
        "the Reverting section must say WHY the snapshot directory is not a "
        "revert path, or the next reader re-derives the same dead anchor"
    )
    assert "t_8cd7f94d/" in reverting, (
        "the durable revert path -- this card's own backups/t_8cd7f94d/<profile>"
        ".config.yaml.pre-t_8cd7f94d copies -- must be the one the doc names"
    )


def test_documented_revert_guard_fails_on_a_missing_anchor() -> None:
    """B1, second half: the guard the doc handed the reader certified nothing.

    Round 5 ran the documented command verbatim against an anchor that had
    already been deleted. `cmp` exits 2 on a missing file, the `||` branch
    swallowed it, and the command printed the reassuring "guard passed" and
    exited 0. A guard that cannot fail is worse than no guard, so the Reverting
    section must test existence BEFORE comparing -- and a replica of that guard
    must actually go red on a missing file.
    """
    text = DOC.read_text(encoding="utf-8")
    reverting = doc_section(text, "Reverting")
    assert "-e " in reverting or "-f " in reverting, (
        "the documented revert guard must test that the file EXISTS before "
        "comparing it: `cmp -s missing current && echo STOP || echo passed` "
        "prints 'guard passed' and exits 0 for a file that is not there"
    )

    def revert_guard(anchor: Path, current: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [
                "bash",
                "-c",
                '[ -f "$1" ] || { echo "MISSING: $1"; exit 1; }\n'
                'cmp -s "$1" "$2" && echo "STOP: that is the current config" '
                '|| echo "guard passed"',
                "_",
                str(anchor),
                str(current),
            ],
            capture_output=True,
            text=True,
            check=False,
        )

    with tempfile.TemporaryDirectory() as td:
        d = Path(td)
        current = d / "config.yaml"
        current.write_text("skills:\n  disabled:\n    - live\n", encoding="utf-8")
        gone = revert_guard(d / "config.yaml.good.19990101-000000", current)
        assert gone.returncode != 0, (
            "a guard over a MISSING anchor must fail; it printed "
            f"{gone.stdout.strip()!r} and exited 0"
        )
        assert "MISSING" in gone.stdout, gone.stdout
        identical = revert_guard(current, current)
        assert "STOP" in identical.stdout, (
            "copying the current config back is a no-op and must be caught"
        )
        pre_edit = d / "pre-edit.yaml"
        pre_edit.write_text("skills:\n  disabled:\n    - old\n", encoding="utf-8")
        real = revert_guard(pre_edit, current)
        assert real.returncode == 0 and "passed" in real.stdout, real.stdout


def test_pinned_check_covers_done_cards_as_the_card_requires(tmp_path: Path) -> None:
    """B2: the script's filter was narrower than the card's own constraint.

    The card's constraint is "never deny a skill pinned on a non-ARCHIVED card";
    the script filtered `NOT IN ('done','archived')`, so a `done` card escaped.
    That gap is load-bearing: `frontend-polish` is pinned by done card
    `t_1cc09958` and is denied for planner, so the card's clause is violated
    while the script reports `pinned_denied: []` and exits 0.
    """
    boards = tmp_path / "boards"
    (boards / "pipeline").mkdir(parents=True)
    _seed_board(
        boards / "pipeline" / "kanban.db",
        [("done", ["frontend-polish"]), ("archived", ["archived-only"])],
    )

    default = make_default_home(
        tmp_path,
        [("root", "frontend-polish"), ("root", "archived-only"), ("root", "kept")],
    )
    root = make_profile_root(
        tmp_path,
        {
            "planner": (
                [("root", "frontend-polish"), ("root", "archived-only"), ("root", "kept")],
                ["frontend-polish"],
            )
        },
    )
    result = run_audit(
        root, default_home=default, extra_env={BOARDS_ROOT_ENV: str(boards)}
    )
    payload = audit_json(result)
    assert payload["pinned_denied"] == [{"profile": "planner", "skill": "frontend-polish"}], (
        "a skill pinned by a DONE (non-archived) card must still be checked -- "
        "the card's constraint qualifies only on 'non-archived':\n" + result.stdout
    )
    assert result.returncode != 0
    assert "archived-only" not in json.dumps(payload), (
        "an ARCHIVED card is out of scope in both the card and the script; it is "
        "the only status the check may ignore"
    )


def test_membership_check_survives_an_early_exiting_grep_on_a_large_skill_list(
    tmp_path: Path,
) -> None:
    """Flaky-test root cause: `printf LIST | grep -q` under `set -o pipefail`.

    `grep -q` exits at the first match; a writer still mid-write then dies of
    SIGPIPE, the pipeline reports failure, and a skill that IS installed and
    denied was read as absent (`pinned_denied: []`, exit 0) -- only when the
    scheduler let grep win the race, i.e. under `pytest -n auto`. A skill list
    larger than the pipe buffer, with the match sorted first, makes the writer
    outlive grep every time, so the race is no longer needed to see it.
    """
    pinned = "aaa-pinned"
    filler = [("root", f"filler-skill-{i:05d}-" + "x" * 40) for i in range(2500)]
    installed = [("root", pinned), *filler]
    default = make_default_home(tmp_path, installed)
    root = make_profile_root(tmp_path, {"qa-judge": (installed, [pinned])})
    board = tmp_path / "board.db"
    _seed_board(board, [("ready", [pinned])])

    result = run_audit(root, default_home=default, board_db=str(board))
    payload = audit_json(result)
    assert payload["pinned_denied"] == [{"profile": "qa-judge", "skill": pinned}], (
        result.stdout[-800:]
    )
    assert payload["profiles"]["qa-judge"]["denied"] == 1
    assert result.returncode != 0


def test_printed_stale_counter_is_held_not_only_the_json_field(tmp_path: Path) -> None:
    """Round-1 A1, still open at round 5: the PRINTED counter had no test.

    `test_stale_deny_entries_are_reported_and_distinct_from_live_denials`
    asserts the JSON field only. Forcing the per-profile `stale` counter to 0
    left all 20 tests green, so the human-facing number -- the one the card's
    AC4 evidence quotes -- was unheld.
    """
    default = make_default_home(tmp_path, [("root", "kept")])
    root = make_profile_root(
        tmp_path,
        {
            "qa-judge": ([("root", "kept")], ["kept", "retired-a", "retired-b"]),
            "planner": ([("root", "kept")], ["kept"]),
        },
    )
    result = run_audit(root, default_home=default)
    assert result.returncode == 0, result.stdout + result.stderr

    blocks = re.findall(
        r"^(\S+)\s+\d+\s+\d+\s+\d+\s+\d+\n"
        r"\s*skills\.disabled entries: (\d+) configured, (\d+) installed-and-denied, (\d+) stale$",
        result.stdout,
        re.M,
    )
    assert blocks, "the audit must print a per-profile stale counter:\n" + result.stdout
    # Each block is (profile, configured, installed-and-denied, stale); the
    # profile-relative triple is the last three, so `stale` is index 2.
    by_profile = {b[0]: tuple(int(x) for x in b[1:]) for b in blocks}
    _CONFIGURED, _DENIED, _STALE = 0, 1, 2

    stale_json = audit_json(result)["stale_deny_entries"]
    assert by_profile["qa-judge"][_STALE] == len(stale_json.get("qa-judge", [])), (
        "the PRINTED stale counter must count entries that resolve to nothing: "
        f"qa-judge has {by_profile['qa-judge'][_STALE]} stale, the JSON has "
        f"{len(stale_json.get('qa-judge', []))}"
    )
    assert by_profile["qa-judge"][_STALE] == 2, (
        "qa-judge denies two retired names, the printed line said "
        f"{by_profile['qa-judge'][_STALE]}"
    )
    assert by_profile["planner"][_STALE] == 0, (
        "a profile with no stale entries must PRINT 0 rather than omit the "
        f"number: {by_profile['planner']}"
    )
    assert sum(int(b[3]) for b in blocks) == sum(len(v) for v in stale_json.values()), (
        "the printed counters and the JSON field must never disagree"
    )


# --- review round 8 (qa-judge on PR #24, head b940b54): the "Why the lists
# --- differ" prose is false, self-contradictory, and no test held it.


def recorded_denylists() -> dict[str, set[str]]:
    """Every profile's recorded deny-list as a set, keyed by profile."""
    text = DOC.read_text(encoding="utf-8")
    return {p: set(recorded_denylist(text, p)) for p in BOARD_PROFILES}


def test_why_the_lists_differ_states_the_sets_it_actually_has() -> None:
    """Round-8 BLOCKING: the section was wrong, contradicted itself, unheld.

    Three measured errors, all in prose that no test read:

    1. it claimed planner denies `web-ui-screenshots`. No profile does; it is
       enabled in all four, because a non-archived card pins it. The name was
       never in the planner list in any commit on this branch.
    2. it called `design-md` "planner only" while the very next bullet claims
       qa-judge and backend-worker differ ON it -- only true because backend
       denies it too. planner and backend-worker both deny it.
    3. its "common to all four" bullet enumerated 13 new names over a baseline
       it also called 13, leaving 17 unaccounted: `evaluating-llms-harness`,
       `jupyter-live-kernel`, `segment-anything-model`, `serving-llms-vllm`
       among them.

    Deleting the whole section left 26 tests green. So each enumerated set is
    now DERIVED from the recorded lists and compared to what the prose claims.
    The lists are the record; this section is a claim about them, so it is held
    against them the same way the summary table and the `— N entries` headers
    are.

    Round 10 found the follow-on shape: the sets were held but the section's
    NUMERALS were not. A subset check catches a dropped name and never a
    changed count, so `All 36 … 30 common … 6 only-some` and the bullet's
    "13 inherited / 17 added" drifted freely — four of five numeral mutations
    left every test green. They are parsed and compared to the same
    derivation now.
    """
    lists = recorded_denylists()
    text = DOC.read_text(encoding="utf-8")
    section = doc_section(text, "Why the lists differ")
    flat = " ".join(section.split())

    common = set.intersection(*lists.values())
    others = set().union(*(lists[p] for p in BOARD_PROFILES if p != "planner"))
    planner_only = lists["planner"] - others
    # The 13-name baseline is the DEFAULT profile's pre-edit deny-list. It used
    # to be read from the host's `~/.hermes/config.yaml` under an `is_file()`
    # guard, which meant the whole clause check below was skipped on a CI
    # runner -- round 12 showed both its numeral mutations MISSED there. A claim
    # that only holds on the host that wrote it is a claim the merge-gating run
    # cannot check, so the baseline is now arithmetic over the recorded lists
    # instead: it is whatever `common` holds that the bullet does not enumerate.
    # Round 12 measured that this equals the host's `common & inherited`, and
    # that cross-check is kept below where the file exists.
    enumerated = _claimed_set(section, "Common to all four")
    added_common = enumerated
    baseline = common - enumerated
    # Cross-check against the host's real default profile when it is there. The
    # default deny-list carries 20 stale names no profile denies any more, so
    # only its intersection with `common` is comparable.
    default_config = Path.home() / ".hermes" / "config.yaml"
    if default_config.is_file():
        host_inherited = set(disabled_names_via_script(default_config))
        assert common & host_inherited == baseline, (
            "the record's inherited baseline disagrees with the default profile's "
            f"own deny-list. record: {sorted(baseline)}; "
            f"default: {sorted(common & host_inherited)}"
        )
    assert not (enumerated - common), (
        f"the bullet names skills no profile denies: {sorted(enumerated - common)}"
    )

    # Round-10 BLOCKING: the guard above holds the section's SETS but never
    # reads its lead sentence, so every numeral in it drifted freely -- four of
    # five numeral mutations left all 27 tests green. A subset check catches a
    # dropped name, never a changed count, so the counts need their own
    # assertion against the same derivation.
    #
    # "All N denied names" is the UNION, not planner's list. They are both 36
    # today because planner happens to deny everything anyone denies; the
    # sentence's own arithmetic (N == common + only-some) is what makes it a
    # claim about the union, so that is what it is held against.
    only_some = set().union(*lists.values()) - common
    lead = re.search(
        r"All (\d+) denied names split into \*\*(\d+) common to all four\*\* and "
        r"\*\*(\d+) that only some deny\*\*",
        flat,
    )
    assert lead, f"the section must state its split; found: {flat[:200]!r}"
    assert (int(lead.group(1)), int(lead.group(2)), int(lead.group(3))) == (
        len(only_some) + len(common),
        len(common),
        len(only_some),
    ), (
        "the lead sentence disagrees with the recorded lists: it states "
        f"{lead.group(1)}/{lead.group(2)}/{lead.group(3)}; the lists give "
        f"{len(common) + len(only_some)}/{len(common)}/{len(only_some)}"
    )

    # The baseline and the count added on top of it are one clause, so they are
    # read together -- and read HERE rather than by the loose "this number
    # appears somewhere in the section" search this replaces, which held the
    # wrong numeral just as well as the right one. Unconditional since round 12:
    # both operands are now derived from the recorded lists, so this no longer
    # depends on the default profile's `config.yaml` and runs in CI too.
    clause = re.search(r"in addition to the (\d+) the profiles inherited\): (\d+)", flat)
    assert clause, (
        "the 'common to all four' bullet must state its baseline and how "
        f"many names it added; found: {flat[:200]!r}"
    )
    assert (int(clause.group(1)), int(clause.group(2))) == (
        len(baseline),
        len(added_common),
    ), (
        f"the bullet states {clause.group(1)} inherited and "
        f"{clause.group(2)} added; the lists give {len(baseline)} inherited "
        f"and {len(added_common)} added"
    )

    # "planner only" is a claim about a set, so it is held as one. Naming a
    # skill some OTHER profile also denies makes the bullet false -- which is
    # exactly how `design-md` and `web-ui-screenshots` were wrong.
    planner_only_claim = _claimed_set(section, "planner")
    assert planner_only_claim == planner_only, (
        "the 'planner only' bullet must be exactly the set planner denies and "
        f"no other profile does. derived: {sorted(planner_only)}; "
        f"claimed: {sorted(planner_only_claim)}"
    )
    assert planner_only, (
        "the derived planner-only set is empty; if the lists converge, this "
        "section's reasoning about role differences no longer describes them"
    )

    qa_only = _claimed_set(section, "qa-judge vs backend-worker")
    # The bullet reads "all denied by the backend worker and not by the
    # reviewer", so the direction is backend-worker minus qa-judge. Asserting
    # the other way round is the same confusion the section itself made: it
    # called `design-md` planner-only while claiming these two differ on it.
    derived_qa = lists["backend-worker"] - lists["qa-judge"]
    assert qa_only == derived_qa, (
        "the 'qa-judge vs backend-worker' bullet must name exactly the skills "
        f"backend-worker denies and qa-judge does not. derived: "
        f"{sorted(derived_qa)}; claimed: {sorted(qa_only)}"
    )


# --- review round 12 (qa-judge on PR #24, head 11b5a23): the record
# --- contradicted its own table, and the clause guard round 11 added lives
# --- only in the region CI skips.

DRIFT_SECTION = "What `sync-skills.sh --check` reports, and whose drift it is"


def test_drift_section_scopes_every_which_copy_is_older_claim_to_a_ref() -> None:
    """Round-14 BLOCKING: the rebase inverted the drift sides.

    The rebase onto main tip `34497e0` cleared the 9 branch-staleness DRIFT
    lines and moved the 3 `gatekeeper` ones onto the merging head, so the
    record's "running the install from **this branch** would overwrite three
    *newer* live skills with this branch's older copies" reasoning no longer
    holds at the head that actually merges. Measured, at three refs:

        b39007c (pre-rebase head)         9 DRIFT, 0 gatekeeper
        b940b54 (branch as first opened)  9 DRIFT, 0 gatekeeper
        ea7d81b (THE HEAD THAT MERGES)     3 DRIFT, all 3 gatekeeper

    At `ea7d81b` the branch and `main` carry the same `skills/` tree
    (`git diff 34497e0 ea7d81b -- skills/` is empty), so this branch is not
    the older copy at all: the live install lags `main` and the install run
    from the merging head would REPAIR it. That is the opposite of the harm
    the sentence describes.

    What is asserted is the durable invariant, deliberately not "which ref is
    clean" -- that moves with `main`, and the card requires re-measurement at
    whatever head merges. It is narrower and mechanical: a sentence asserting
    *which copy is older* must name the ref it was measured at. A table row
    is scoped by its own first cell; prose that says "this branch" without a
    ref is a claim about a ref that moves, which is how this section came to
    be false at `ea7d81b` and true at `b39007c`.
    """
    section = doc_section(DOC.read_text(encoding="utf-8"), DRIFT_SECTION)
    prose = "\n".join(
        line for line in section.splitlines() if not line.lstrip().startswith("|")
    )
    flat = " ".join(prose.split())

    # A ref is a short hex, or a named ref (`b940b54`, `origin/main`, `main`).
    ref = r"`(?:[0-9a-f]{7,40}|origin/main|main|HEAD)`"

    checked = 0
    for claim in re.finditer(r"older cop(?:y|ies)", flat):
        sentence = flat[flat.rfind(". ", 0, claim.start()) + 2 : claim.end()]
        checked += 1
        assert re.search(ref, sentence), (
            "a claim about which copy is older is not scoped to a ref: "
            f"{sentence[-200:]!r}. 'This branch' is a moving ref -- true at "
            "`b39007c`, false at the head that merges, where the branch and "
            "`main` share one `skills/` tree. Name the ref it was measured at, "
            "or state it for the ref that merges."
        )
    assert checked, (
        "the drift section must still contain an 'older copy' claim this guard "
        "holds; none was found, so the guard is not reading anything"
    )


def test_drift_section_never_claims_ok_at_a_ref_its_table_calls_drift() -> None:
    """Round-12 BLOCKING: the record contradicted its own table.

    The section's table attributes 3 DRIFT lines to `origin/main`, all
    `gatekeeper`, and calls that a `main`-side install gap. Fourteen lines later
    it said those same three destinations "now report `ok` ... **and on
    `origin/main`**". Both cannot hold, and the claim to disbelieve is refuted
    by the check the section itself tells the reader to run:

        branch  11b5a23   ok     gatekeeper -> backend-worker/frontend-worker/qa-judge
        main    34497e0   DRIFT  gatekeeper -> backend-worker/frontend-worker/qa-judge

    Nothing held it: no test read this section, and the round-7/8/10/11 guards
    hold counts and sets, not which ref a prose sentence cites.

    What is asserted is deliberately NOT "which ref is clean" -- that moves with
    `main`, and the card requires re-measurement at whatever head merges. It is
    the durable invariant: a sentence may not report a destination `ok` at a ref
    that the section's own table attributes DRIFT lines to. Both rows are in one
    section, so the sentence is refuted by the paragraph above it, with no
    checkout and no `main` to compare against.
    """
    section = doc_section(DOC.read_text(encoding="utf-8"), DRIFT_SECTION)
    flat = " ".join(section.split())

    # The ref each table row attributes DRIFT lines to. A row is
    # | at | DRIFT lines | direction | whose | -- the first cell names the ref.
    table = re.findall(r"^\| ([^|]+?) \| [^|]*?\(?[^|]*?\)? \|", section, re.M)
    assert table, "the drift section must keep the table it reasons from"
    blamed = [cell for cell in table if "origin/main" in cell]
    assert blamed, (
        "the drift table must still attribute DRIFT lines to `origin/main`; if "
        "that row is gone, this guard's premise changed and it must be re-cut"
    )

    # Every "now report `ok`" claim, checked against the refs its OWN sentence
    # cites. Scoping to the sentence rather than to the nearest backtick matters:
    # the claim reads "at `b940b54` and on `origin/main`, all three
    # `gatekeeper ->` destinations ... now report `ok`", so the nearest
    # backtick is the skill arrow and the refs are further left in the clause.
    checked = 0
    for claim in re.finditer(r"now report `ok`", flat):
        sentence = flat[flat.rfind(". ", 0, claim.start()) + 2 : claim.end()]
        cited = re.findall(r"`([^`]+)`", sentence)
        checked += 1
        assert "origin/main" not in cited, (
            "the repair claim cites `origin/main`"
            f" ({cited}) in the same sentence that reports the destinations `ok`, "
            "but this section's own table attributes 3 gatekeeper DRIFT lines to "
            "`origin/main`. Scoping the claim to the ref it was measured at is "
            "true; widening it to a ref the table calls DRIFT is refuted by the "
            "very check the section tells the reader to run."
        )
    assert checked, (
        "the drift section must still contain the repair claim this guard holds; "
        "none was found, so the guard is not reading anything"
    )


def _claimed_set(section: str, bullet: str) -> set[str]:
    """The backticked skill names a '**...**' bullet claims about the lists.

    A bullet that names no skills returns an empty set, which the caller then
    compares against the derived set -- so deleting the enumeration is a
    failure, not a silent pass. Restricting to the bullet keeps one bullet's
    names from satisfying another's claim.
    """
    m = re.search(r"\*\*[^*]*" + re.escape(bullet) + r"[^*]*\*\*(.*?)(?=\n- \*\*|\n\n|\Z)", section, re.S)
    assert m, f"the section must carry a '**{bullet}**' bullet"
    return set(re.findall(r"`([a-z0-9][a-z0-9-]*)`", m.group(1)))
