"""The shadow must be gone after a run, not merely reported.

The card's acceptance item is that every profile's installed copy is
byte-identical to the repo after the run. A stray copy at a second depth is not
byte-identical to the repo in any sense a reader cares about: the profile
resolves one of them, and which one is not a question the manifest answers.

The positive control matters as much as the assertion: add a skill the script
does not declare and prove the prune did NOT touch it, or "it pruned the right
thing" is indistinguishable from "it pruned everything".
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "sync-skills.sh"
PROFILE_ROOT_ENV = "HERMES_PROFILE_ROOT"
PLANNER = "planner"
DOC_INDEX = "doc-index"

pytestmark = pytest.mark.skipif(
    shutil.which("bash") is None, reason="bash is not available on this machine"
)


def _make_root(tmp_path: Path) -> Path:
    root = tmp_path / "profiles"
    for profile in ("backend-worker", "frontend-worker", PLANNER, "qa-judge"):
        (root / profile / "skills").mkdir(parents=True)
    return root


def _run(root: Path, *args: str):
    return subprocess.run(
        ["bash", "./scripts/sync-skills.sh", *args],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=dict(os.environ, **{PROFILE_ROOT_ENV: str(root)}),
        check=False,
    )


def test_install_prunes_a_shadowing_copy_at_another_depth(tmp_path: Path) -> None:
    """planner resolves doc-index at research/; the row installs it at the root.

    Without the prune the profile holds two copies of one skill after the run,
    and `--check` reports clean -- the green-by-absence shape this card exists
    to remove.
    """
    root = _make_root(tmp_path)
    stray = root / PLANNER / "skills" / "research" / DOC_INDEX
    stray.mkdir(parents=True)
    (stray / "SKILL.md").write_text("planner's own older copy\n", encoding="utf-8")

    result = _run(root)
    assert result.returncode == 0, result.stdout + result.stderr
    assert not stray.exists(), (
        "the hand-placed copy at a depth the row does not use must be removed; "
        "two copies of one skill shadow each other"
    )
    installed = root / PLANNER / "skills" / DOC_INDEX / "SKILL.md"
    assert installed.is_file(), "the declared destination must exist after the run"
    assert installed.read_text(encoding="utf-8") == (
        (ROOT / "skills" / DOC_INDEX / "SKILL.md").read_text(encoding="utf-8")
    ), "the surviving copy must be the repo's bytes, not the profile's older ones"


def test_prune_does_not_touch_a_skill_the_row_does_not_name(tmp_path: Path) -> None:
    """The positive control: pruning is scoped to the installed skill alone.

    A prune that removed every stray directory would satisfy the assertion
    above while destroying the profile's unrelated state, and the two failures
    look identical from the destination path alone.
    """
    root = _make_root(tmp_path)
    stranger = root / PLANNER / "skills" / "research" / "some-other-skill"
    stranger.mkdir(parents=True)
    (stranger / "SKILL.md").write_text("not ours\n", encoding="utf-8")

    result = _run(root)
    assert result.returncode == 0, result.stdout + result.stderr
    assert (stranger / "SKILL.md").read_text(encoding="utf-8") == "not ours\n", (
        "the script must not touch a skill directory it was not asked to install"
    )


def test_prune_leaves_the_other_profiles_alone(tmp_path: Path) -> None:
    """Only the profile being installed to is pruned.

    backend-worker resolving nothing at research/ is not this script's business,
    and pruning across profiles would let one row's install delete another
    profile's deliberate layout.
    """
    root = _make_root(tmp_path)
    stranger = root / "backend-worker" / "skills" / "research" / "keepme"
    stranger.mkdir(parents=True)
    (stranger / "SKILL.md").write_text("keep\n", encoding="utf-8")

    assert _run(root).returncode == 0
    assert (stranger / "SKILL.md").is_file()


def test_prune_does_not_delete_the_destination_it_just_installed(
    tmp_path: Path,
) -> None:
    """The regression this card shipped and caught: a nested skill vanishing.

    `pipeline-worker` and `pipeline-intake` install at
    `software-development/<skill>`, which is TWO segments below `skills/` -- the
    same depth as a shadowing stray. A prune that excluded only `rel == skill`
    therefore matched the copy the run had just made, deleted it, and the
    install silently delivered nothing: `install` lines printed, exit 0, and
    `--check` then reported the freshly-installed destination as DRIFT.

    Asserted per declared skill rather than once, so a future depth change that
    reintroduces this fails here with the skill named.
    """
    root = _make_root(tmp_path)
    result = _run(root)
    assert result.returncode == 0, result.stdout + result.stderr

    declared: dict[str, tuple[str, ...]] = {}
    for manifest in (
        ROOT / ".hermes" / "skills-to-profiles.tsv",
        ROOT / "plugins-to-profiles.tsv",
    ):
        if not manifest.is_file():
            continue
        for raw in manifest.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            fields = [f for f in raw.split("\t") if f.strip()]
            # A `plugins/<name>` row is a plugin destination, not a skill: the
            # row's prefix decides its tree, not the file it sits in, and this
            # test asserts only the skills tree.
            if fields[0].startswith("plugins/"):
                continue
            declared[fields[0]] = (
                fields[1].strip(),
                *[f.strip() for f in fields[2:]],
            )

    assert declared, "the manifest must declare at least one skill"
    for skill, (depth, *profiles) in declared.items():
        sub = "" if depth == "." else f"{depth}/"
        for profile in profiles:
            installed = root / profile / "skills" / f"{sub}{skill}" / "SKILL.md"
            assert installed.is_file(), (
                f"{skill} -> {profile}: nothing was installed at {installed}. "
                "The prune removed the destination it had just written."
            )
            assert installed.read_bytes() == (
                ROOT / "skills" / skill / "SKILL.md"
            ).read_bytes(), f"{skill} -> {profile}: installed bytes are not the repo's"

    check = _run(root, "--check")
    assert check.returncode == 0, (
        "--check must be clean immediately after a run that installed every "
        f"declared skill:\n{check.stdout}{check.stderr}"
    )


def test_check_still_passes_after_a_pruning_run(tmp_path: Path) -> None:
    """A prune must not leave --check reporting drift on a clean install."""
    root = _make_root(tmp_path)
    stray = root / PLANNER / "skills" / "research" / DOC_INDEX
    stray.mkdir(parents=True)
    (stray / "SKILL.md").write_text("older\n", encoding="utf-8")

    assert _run(root).returncode == 0
    check = _run(root, "--check")
    assert check.returncode == 0, (
        "after a run that pruned the shadow, --check must be clean:\n"
        + check.stdout + check.stderr
    )


def test_second_run_is_idempotent_with_a_stray_reintroduced(tmp_path: Path) -> None:
    """Re-running must converge, not flip between states."""
    root = _make_root(tmp_path)
    stray = root / PLANNER / "skills" / "research" / DOC_INDEX
    stray.mkdir(parents=True)
    (stray / "SKILL.md").write_text("older\n", encoding="utf-8")

    assert _run(root).returncode == 0
    first = sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file())
    # The prune removed the stray but left its now-empty parent category dir,
    # so recreate the stray with exist_ok rather than assuming a clean slate.
    stray.mkdir(parents=True, exist_ok=True)
    (stray / "SKILL.md").write_text("older again\n", encoding="utf-8")

    second = _run(root)
    assert second.returncode == 0
    assert not stray.exists()
    assert sorted(str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()) == first
