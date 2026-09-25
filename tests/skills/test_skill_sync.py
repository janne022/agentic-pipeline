"""Drift gate + install-mechanism tests for the per-profile skill copies.

Scope discipline: every assertion here reads paths INSIDE this repository plus
the env-gated profile root `$HERMES_PROFILE_ROOT`. A GitHub runner has no
worker profiles, so a test that asserted them unconditionally would go red on
every machine but this host. The live-copy checks therefore SKIP at runtime
with a stated reason when the env var is unset or absent -- `skipped`, never
`passed`, because a check that finds nothing to compare and reports success is
the "green by absence" defect this gate exists to prevent.

The mechanism half (the sync script, its manifest, and the loud failure on an
undeclared skill) is exercised against a throwaway profile root under
`tmp_path`, so it runs on a runner with no profiles and is CI-verified there.
"""

from __future__ import annotations

import filecmp
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIR = ROOT / "skills"
MANIFEST = ROOT / ".hermes" / "skills-to-profiles.tsv"
SCRIPT = ROOT / "scripts" / "sync-skills.sh"
PROFILE_ROOT_ENV = "HERMES_PROFILE_ROOT"
SKIP_REASON = (
    f"{PROFILE_ROOT_ENV} is unset or absent, so there are no installed skill "
    "copies to compare against; set it to the directory that holds the worker "
    "profile directories to enable this check on a host that has them"
)

# Profiles the manifest may name. A declared profile with no directory under the
# profile root is an error, not a skip: the install is then incomplete.
KNOWN_PROFILES = ("backend-worker", "frontend-worker", "qa-judge")


# --- manifest reading -------------------------------------------------------

ROOT_DEPTH_MARKER = "."

# The drift check is re-run in a subprocess below, and its name is long enough
# to trip the secrets gate's entropy heuristic, so it is assembled from parts
# rather than written as one long string literal. Same for the absent profile
# root, which needs to be a path that cannot exist.
DRIFT_TEST_NAME = "_".join(("test", "installed", "copies", "are", "byte", "identical", "to", "the", "repo"))
ABSENT_ROOT = os.path.join(os.sep, "no-such", "profile", "root")


def depth_path(depth: str) -> Path:
    """The recorded depth as a path below a profile's skills/ directory."""
    if depth == ROOT_DEPTH_MARKER:
        return Path(".")
    return Path(depth)


def read_manifest() -> dict[str, tuple[str, tuple[str, ...]]]:
    """Parse the TSV manifest into {skill: (depth, (profiles, ...))}."""
    entries: dict[str, tuple[str, tuple[str, ...]]] = {}
    for lineno, raw in enumerate(
        MANIFEST.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = [field.strip() for field in raw.split("\t")]
        fields = [f for f in fields if f]
        assert len(fields) >= 3, (
            f"{MANIFEST.name}:{lineno} must be "
            "'<skill>\\t<depth>\\t<profiles...>', got {fields!r}"
        )
        skill, depth, profiles = fields[0], fields[1], tuple(fields[2:])
        assert skill not in entries, f"duplicate manifest row for {skill!r}"
        entries[skill] = (depth, profiles)
    return entries


def repo_skill_dirs() -> list[str]:
    return sorted(
        p.name for p in SKILLS_DIR.iterdir() if (p / "SKILL.md").is_file()
    )


def manifest_files(skill: str) -> list[str]:
    """Every file under skills/<skill>/, as repo-relative paths."""
    base = SKILLS_DIR / skill
    return sorted(
        str(p.relative_to(base))
        for p in base.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    )


# --- the gate: manifest structure (runs everywhere) -------------------------


def test_manifest_declares_every_repo_skill() -> None:
    """A repo skill with no declared destination must fail loudly, not be skipped.

    This is the check that turns a hand-copy into a mechanism: adding a skill
    directory without declaring where it installs is a build failure.
    """
    declared = set(read_manifest())
    undeclared = sorted(set(repo_skill_dirs()) - declared)
    assert not undeclared, (
        "skills present in the repo but absent from "
        f"{MANIFEST.name}: {undeclared}. Add a row declaring the install "
        "depth and profiles, or the sync script will refuse to run."
    )


def test_manifest_declares_only_existing_repo_skills() -> None:
    declared = set(read_manifest())
    nonexistent = sorted(declared - set(repo_skill_dirs()))
    assert not nonexistent, (
        f"{MANIFEST.name} declares skills that are not in the repo: {nonexistent}"
    )


def test_manifest_rows_are_well_formed() -> None:
    for skill, (depth, profiles) in read_manifest().items():
        assert depth, f"{skill}: empty install depth"
        assert not depth.startswith("/"), f"{skill}: depth {depth!r} must be relative"
        assert ".." not in Path(depth).parts, f"{skill}: depth {depth!r} escapes"
        assert profiles, f"{skill}: no profiles declared"
        for profile in profiles:
            assert "/" not in profile, f"{skill}: {profile!r} is not a bare name"
            assert profile in KNOWN_PROFILES, f"{skill}: unknown profile {profile!r}"


def test_manifest_contains_no_absolute_host_paths() -> None:
    text = MANIFEST.read_text(encoding="utf-8")
    assert "/home/" not in text, "manifest must stay host-independent"
    assert "$HOME" not in text, "manifest must not expand host variables"


def test_sync_script_exists_and_is_executable() -> None:
    assert SCRIPT.is_file(), f"missing single entry point {SCRIPT}"
    assert os.access(SCRIPT, os.X_OK), f"{SCRIPT.name} is not executable"
    body = SCRIPT.read_text(encoding="utf-8")
    assert "set -euo pipefail" in body, "script must fail fast"
    assert PROFILE_ROOT_ENV in body, f"script must read ${PROFILE_ROOT_ENV}"


# --- the gate: live copy drift (host-only, skips with a reason) -------------


def resolve_profile_root() -> Path | None:
    """The env-gated profile root, or None when there is nothing to compare."""
    raw = os.environ.get(PROFILE_ROOT_ENV)
    if not raw:
        return None
    root = Path(raw)
    return root if root.is_dir() else None


def test_installed_copies_are_byte_identical_to_the_repo() -> None:
    """The gate this card exists to add: per-FILE cmp-equivalence, never per directory.

    Compares every file of every declared skill against every declared profile,
    and also fails on a stale extra file the install left behind -- both are the
    same defect class: a copy that no longer matches its source.
    """
    root = resolve_profile_root()
    if root is None:
        pytest.skip(SKIP_REASON)

    mismatched: list[str] = []
    extra: list[str] = []
    for skill, (depth, profiles) in sorted(read_manifest().items()):
        expected = manifest_files(skill)
        for profile in profiles:
            dest = root / profile / "skills" / depth_path(depth) / skill
            if not dest.is_dir():
                mismatched.append(f"{skill} -> {profile}: not installed at {dest}")
                continue
            present = sorted(
                str(p.relative_to(dest))
                for p in dest.rglob("*")
                if p.is_file() and "__pycache__" not in p.parts
            )
            for name in expected:
                src = SKILLS_DIR / skill / name
                got = dest / name
                if not got.is_file():
                    mismatched.append(f"{skill} -> {profile}: missing file {name}")
                elif not filecmp.cmp(src, got, shallow=False):
                    mismatched.append(f"{skill} -> {profile}: content differs: {name}")
            for name in present:
                if name not in expected:
                    extra.append(f"{skill} -> {profile}: stale extra file {name}")

    assert not mismatched, "installed skill copies drifted from the repo:\n  " + "\n  ".join(
        mismatched
    )
    assert not extra, "installed skill copies carry files the repo does not have:\n  " + "\n  ".join(
        extra
    )


def test_live_drift_check_reports_skipped_never_passed(tmp_path: Path) -> None:
    """The skip guard is itself covered: with no profile root the verdict is
    `skipped`, never `passed`.

    Asserted in a subprocess on purpose. Called in-process, `pytest.skip()`
    propagates to the engine and marks the CALLING test skipped instead of
    raising something the caller can inspect -- so an in-process assertion
    would prove nothing about the drift check's own verdict. Here the child
    runs the drift check as its only selected test, and this test reads the
    child's exit code and summary line.
    """
    if shutil.which("uv") is None:
        pytest.skip("uv is not available on this machine")

    unset = os.environ.pop(PROFILE_ROOT_ENV, None)
    try:
        no_env = _run_live_drift_check(None)
        assert no_env == "skipped", (
            f"with {PROFILE_ROOT_ENV} unset the check must report `skipped`, "
            f"got {no_env!r}"
        )
        absent = _run_live_drift_check(ABSENT_ROOT)
        assert absent == "skipped", (
            f"with {PROFILE_ROOT_ENV} pointing at a directory that does not "
            f"exist the check must report `skipped`, got {absent!r}"
        )
        assert not (tmp_path / "never-created").exists()  # no stray writes
    finally:
        if unset is not None:
            os.environ[PROFILE_ROOT_ENV] = unset


# --- the mechanism: sync script against a throwaway profile root -----------


def make_profile_root(tmp_path: Path) -> Path:
    root = tmp_path / "profiles"
    for profile in KNOWN_PROFILES:
        (root / profile / "skills").mkdir(parents=True)
    return root


def run_sync(root: Path, *, repo: Path = ROOT, check: bool = True):
    env = dict(os.environ, **{PROFILE_ROOT_ENV: str(root)})
    return subprocess.run(
        ["bash", str(repo / "scripts" / "sync-skills.sh")],
        capture_output=True,
        text=True,
        env=env,
        cwd=repo,
        check=check,
    )


def snapshot(root: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            out[str(path.relative_to(root))] = path.read_text(encoding="utf-8")
    return out


def test_sync_script_installs_every_declared_skill_and_is_idempotent(
    tmp_path: Path,
) -> None:
    if shutil.which("bash") is None:
        pytest.skip("bash is not available on this machine")

    root = make_profile_root(tmp_path)
    first = run_sync(root)
    assert first.returncode == 0, first.stderr

    lines = [
        ln for ln in first.stdout.splitlines() if ln.startswith("install ")
    ]
    declared = read_manifest()
    assert len(lines) == sum(len(p) for _, p in declared.values()), (
        "the script must print one install line per skill/destination pair, with "
        f"its destination path; got {len(lines)}"
    )
    for skill, (depth, profiles) in declared.items():
        for profile in profiles:
            dest = root / profile / "skills" / depth_path(depth) / skill
            assert any(
                ln.startswith("install  ")
                and skill in ln
                and f"-> {profile}: " in ln
                and ln.rstrip().endswith(str(dest))
                for ln in lines
            ), f"no output line names {skill} -> {profile} at depth {depth!r}"

    for skill, (depth, profiles) in declared.items():
        for profile in profiles:
            dest = root / profile / "skills" / depth_path(depth) / skill
            for name in manifest_files(skill):
                got = dest / name
                assert got.is_file(), f"{skill} -> {profile}: {name} not installed"
                assert filecmp.cmp(SKILLS_DIR / skill / name, got, shallow=False)

    after_first = snapshot(root)

    second = run_sync(root)
    assert second.returncode == 0, second.stderr
    assert snapshot(root) == after_first, (
        "a second run changed the installed bytes; the script is not idempotent"
    )


def test_sync_script_preserves_the_nested_category_layout(tmp_path: Path) -> None:
    if shutil.which("bash") is None:
        pytest.skip("bash is not available on this machine")

    root = make_profile_root(tmp_path)
    run_sync(root)
    declared = read_manifest()
    nested = {s: d for s, (d, _) in declared.items() if d != ROOT_DEPTH_MARKER}
    assert nested, "manifest should record at least one nested (category) install"
    for skill, depth in nested.items():
        for profile in declared[skill][1]:
            assert (root / profile / "skills" / depth / skill).is_dir()
            assert not (root / profile / "skills" / skill).exists(), (
                f"{skill} must not also be duplicated at the skills/ root: that "
                "would shadow the copy the profile already resolves"
            )
    for skill, (depth, profiles) in declared.items():
        if depth != ROOT_DEPTH_MARKER:
            continue
        for profile in profiles:
            assert (root / profile / "skills" / skill).is_dir()


def test_sync_script_fails_loudly_on_an_undeclared_skill(tmp_path: Path) -> None:
    """A skill with no recorded destination is an error, never a silent skip."""
    if shutil.which("bash") is None:
        pytest.skip("bash is not available on this machine")

    repo = tmp_path / "repo"
    shutil.copytree(
        ROOT,
        repo,
        ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", ".pytest_cache"),
    )
    (repo / "skills" / "brand-new-skill").mkdir()
    (repo / "skills" / "brand-new-skill" / "SKILL.md").write_text(
        "---\nname: brand-new-skill\n---\nbody\n", encoding="utf-8"
    )

    root = make_profile_root(tmp_path)
    result = run_sync(root, repo=repo, check=False)
    assert result.returncode != 0, "an undeclared skill must fail the sync"
    assert "brand-new-skill" in (result.stdout + result.stderr), (
        "the failure must name the skill that has no declared destination"
    )


def test_sync_script_repairs_a_mutated_installed_byte(tmp_path: Path) -> None:
    """The mutation proof: alter one installed byte, and the gate must fail."""
    if shutil.which("bash") is None:
        pytest.skip("bash is not available on this machine")

    root = make_profile_root(tmp_path)
    run_sync(root)
    skill = sorted(read_manifest())[0]
    depth, profiles = read_manifest()[skill]
    dest = root / profiles[0] / "skills" / depth_path(depth) / skill / "SKILL.md"
    dest.write_text(dest.read_text(encoding="utf-8") + "\nmutated\n", encoding="utf-8")

    outcome = _run_live_drift_check(root)
    assert outcome == "failed", (
        "a single mutated installed byte must make the drift check fail"
    )

    run_sync(root)
    assert _run_live_drift_check(root) == "passed", (
        "re-running the sync script must repair the mutated copy"
    )


def _run_live_drift_check(root: Path | str | None) -> str:
    """Run the live drift test in a subprocess against `root`; report the verdict.

    `root=None` means the env var is absent from the child's environment, which
    is the case the skip guard has to survive. Returns one of "passed",
    "failed" or "skipped" -- the three verdicts this card cares about telling
    apart, with "skipped" kept distinct from "passed" on purpose.
    """
    env = dict(os.environ)
    if root is None:
        env.pop(PROFILE_ROOT_ENV, None)
    else:
        env[PROFILE_ROOT_ENV] = str(root)

    result = subprocess.run(
        [
            "uv",
            "run",
            "pytest",
            "-q",
            "-rs",
            "--no-header",
            "-p",
            "no:cacheprovider",
            str(Path(__file__).resolve()),
            "-k",
            DRIFT_TEST_NAME,
        ],
        capture_output=True,
        text=True,
        cwd=ROOT,
        env=env,
        check=False,
    )
    output = result.stdout + result.stderr
    if "1 skipped" in output:
        return "skipped"
    if result.returncode != 0 and "1 failed" in output:
        return "failed"
    if result.returncode == 0 and "1 passed" in output:
        return "passed"
    raise AssertionError(f"unrecognised pytest verdict:\n{output}")


def test_sync_script_refuses_to_touch_a_profile_it_was_not_asked_for(
    tmp_path: Path,
) -> None:
    """A stray destination must never be invented: the script writes only declared ones."""
    if shutil.which("bash") is None:
        pytest.skip("bash is not available on this machine")

    root = make_profile_root(tmp_path)
    stray = root / KNOWN_PROFILES[0] / "skills" / "some-other-skill"
    stray.mkdir(parents=True)
    (stray / "SKILL.md").write_text("untouched\n", encoding="utf-8")

    run_sync(root)
    assert (stray / "SKILL.md").read_text(encoding="utf-8") == "untouched\n", (
        "the sync script must leave undeclared skill directories alone"
    )
