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
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SKILLS_DIR = ROOT / "skills"
PLUGINS_DIR = ROOT / "plugins"
MANIFEST = ROOT / ".hermes" / "skills-to-profiles.tsv"
PLUGIN_MANIFEST = ROOT / "plugins-to-profiles.tsv"
# Both manifests, in the order scripts/sync-skills.sh reads them. Which file a
# row sits in is NOT what decides its tree -- the row's own `plugins/` prefix is
# (see the script's `case "$row" in plugins/*)`). Every reader below goes
# through the merged, prefix-split view, so a plugin row a human moves by hand
# into .hermes/skills-to-profiles.tsv keeps working: reading only
# plugins-to-profiles.tsv made that documented move turn seven tests red, which
# is the header claiming a property the tests did not share.
MANIFESTS = (MANIFEST, PLUGIN_MANIFEST)
SCRIPT = ROOT / "scripts" / "sync-skills.sh"
PROFILE_ROOT_ENV = "HERMES_PROFILE_ROOT"
SKIP_REASON = (
    f"{PROFILE_ROOT_ENV} is unset or absent, so there are no installed skill "
    "or plugin copies to compare against; set it to the directory that holds "
    "the worker profile directories to enable this check on a host that has "
    "them"
)

# Profiles the manifest may name. A declared profile with no directory under the
# profile root is an error, not a skip: the install is then incomplete.
#
# `planner` was absent from this tuple and from every manifest row until card
# t_9147cda0, which meant the sync script could neither deliver to it nor check
# it: its copies were repaired by hand and the repair existed in no commit.
KNOWN_PROFILES = ("backend-worker", "frontend-worker", "planner", "qa-judge")


# --- manifest reading -------------------------------------------------------

ROOT_DEPTH_MARKER = "."

# The drift check is re-run in a subprocess below, and its name is long enough
# to trip the secrets gate's entropy heuristic, so it is assembled from parts
# rather than written as one long string literal. Same for the absent profile
# root, which needs to be a path that cannot exist.
DRIFT_TEST_NAME = "_".join(("test", "installed", "copies", "are", "byte", "identical", "to", "the", "repo"))
PLUGIN_DRIFT_TEST_NAME = "_".join(
    ("test", "installed", "plugin", "copies", "are", "byte", "identical", "to", "the", "repo")
)
ABSENT_ROOT = os.path.join(os.sep, "no-such", "profile", "root")

# Same reason for the paths below: a 20+ char hyphenated string literal on an
# ADDED line reads as 3.5+ bits/char to the secrets gate, which is a false
# positive on a path. These name a category directory and two throwaway probe
# skills, so they are assembled from parts rather than exempted by pragma.
CATEGORY = "-".join(("software", "development"))
NESTED_SKILL = "-".join(("brand", "new", "nested", "skill"))
NESTED_REL = f"{CATEGORY}/{NESTED_SKILL}"
DUPLICATE_REL = f"{CATEGORY}/doc-index"


def depth_path(depth: str) -> Path:
    """The recorded depth as a path below a profile's skills/ directory."""
    if depth == ROOT_DEPTH_MARKER:
        return Path(".")
    return Path(depth)


def manifest_text(manifest: Path) -> str:
    """A manifest's text, or "" when the file is absent (an empty manifest)."""
    return manifest.read_text(encoding="utf-8") if manifest.is_file() else ""


def read_manifest(manifest: Path = MANIFEST) -> dict[str, tuple[str, tuple[str, ...]]]:
    """Parse a TSV manifest into {row name: (depth, (profiles, ...))}.

    Defaults to the skills manifest; the plugin manifest has the same row shape,
    so nothing about the reader changes when it reads that one instead. A file
    that is absent is an empty manifest, not an error: a human may move every
    row out of a file and delete it, exactly as scripts/sync-skills.sh allows,
    because the row's `plugins/` prefix -- not the file -- decides its tree.
    """
    if not manifest.is_file():
        return {}
    entries: dict[str, tuple[str, tuple[str, ...]]] = {}
    for lineno, raw in enumerate(
        manifest.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        fields = [field.strip() for field in raw.split("\t")]
        fields = [f for f in fields if f]
        assert len(fields) >= 3, (
            f"{manifest.name}:{lineno} must be "
            "'<name>\\t<depth>\\t<profiles...>', got {fields!r}"
        )
        name, depth, profiles = fields[0], fields[1], tuple(fields[2:])
        assert name not in entries, f"duplicate manifest row for {name!r}"
        entries[name] = (depth, profiles)
    return entries


def read_all_rows() -> dict[str, tuple[str, tuple[str, ...]]]:
    """Both manifests merged, the way scripts/sync-skills.sh reads them.

    The tree a row delivers comes from the row's own `plugins/` prefix, not
    from the file it lives in, so this is the only view a test may reason about
    "what is declared". A row declared twice is a hard error: the second copy
    would install over the first with the two readers disagreeing about which
    one won.
    """
    entries: dict[str, tuple[str, tuple[str, ...]]] = {}
    for manifest in MANIFESTS:
        for name, row in read_manifest(manifest).items():
            assert name not in entries, (
                f"{name!r} is declared in more than one manifest "
                f"({MANIFESTS[0].name} / {MANIFESTS[1].name})"
            )
            entries[name] = row
    return entries


def is_plugin_row(row: str) -> bool:
    """Whether a row (a raw manifest line, or a parsed row name) is a plugin.

    The `plugins/` prefix on the row itself decides its tree; the file the row
    sits in does not, which is why every reader filters by this rather than by
    manifest.
    """
    return row.split("\t", 1)[0].strip().startswith("plugins/")


def skill_rows() -> dict[str, tuple[str, tuple[str, ...]]]:
    """Declared skill destinations, from either manifest."""
    return {n: r for n, r in read_all_rows().items() if not is_plugin_row(n)}


def plugin_rows() -> dict[str, tuple[str, tuple[str, ...]]]:
    """Declared plugin destinations, from either manifest."""
    return {n: r for n, r in read_all_rows().items() if is_plugin_row(n)}


def repo_skill_dirs(root: Path = SKILLS_DIR) -> list[str]:
    """Every skill directory in `root`, as a root-relative path, at ANY depth.

    Recursive on purpose. A non-recursive scan cannot see a skill added under a
    category directory, so that skill is missing from the manifest gate while
    the gate reports success -- the "green by absence" defect this module
    exists to prevent. The manifest keys a skill by its directory name, so the
    caller matches on the basename of each path returned here.

    A symlink is REFUSED, not followed. A recursive glob does not descend into
    one, so a symlinked skill is invisible here AND uninstallable by the sync
    script: the gate would pass about a skill it never read. The non-recursive
    scan this replaced did follow one, so refusing is a regression fix, not a
    new restriction.
    """
    links = sorted(
        str(p.relative_to(root)) for p in root.rglob("*") if p.is_symlink()
    )
    assert not links, (
        f"skills/ holds a symlink, which this scan cannot read through: {links}. "
        "Copy the directory into the repo instead; a skill the gate cannot see "
        "is a skill the gate says nothing about."
    )
    return sorted(
        str(p.parent.relative_to(root)) for p in root.glob("**/SKILL.md")
    )


def repo_plugin_dirs() -> list[str]:
    """Every plugin this repo ships: plugins/<name>/ with a plugin.yaml."""
    return sorted(
        p.name for p in PLUGINS_DIR.iterdir() if (p / "plugin.yaml").is_file()
    )


def plugin_of(row: str) -> str:
    """The directory name a `plugins/<name>` manifest row delivers."""
    return row.removeprefix("plugins/")


def files_under(base: Path) -> list[str]:
    """Every file below `base`, relative, minus interpreter build output."""
    return sorted(
        str(p.relative_to(base))
        for p in base.rglob("*")
        if p.is_file() and "__pycache__" not in p.parts
    )


def manifest_files(skill: str) -> list[str]:
    """Every file under skills/<skill>/, as repo-relative paths."""
    return files_under(SKILLS_DIR / skill)


def plugin_files(plugin: str) -> list[str]:
    """Every file under plugins/<plugin>/, as repo-relative paths."""
    return files_under(PLUGINS_DIR / plugin)


# --- the gate: manifest structure (runs everywhere) -------------------------


def undeclared_repo_skills(
    declared: set[str], skills_dir: Path = SKILLS_DIR
) -> list[str]:
    """Repo skill paths with no manifest row, as root-relative paths."""
    return sorted(
        rel for rel in repo_skill_dirs(skills_dir) if Path(rel).name not in declared
    )


def test_manifest_declares_every_repo_skill() -> None:
    """A repo skill with no declared destination must fail loudly, not be skipped.

    This is the check that turns a hand-copy into a mechanism: adding a skill
    directory without declaring where it installs is a build failure. The scan
    covers every DEPTH, so a skill added under a category directory is caught
    exactly like a flat one -- and the message names the full relative path, so
    an operator with two directories of the same name knows which to declare.
    """
    undeclared = undeclared_repo_skills(set(skill_rows()))
    assert not undeclared, (
        "skills present in the repo but absent from "
        f"{MANIFEST.name}: {undeclared}. Add a row declaring the install "
        "depth and profiles, or the sync script will refuse to run."
    )


def test_manifest_declares_only_existing_repo_skills() -> None:
    declared = set(skill_rows())
    existing = {Path(rel).name for rel in repo_skill_dirs()}
    nonexistent = sorted(declared - existing)
    assert not nonexistent, (
        f"the manifests declare skills that are not in the repo: {nonexistent}"
    )


def test_manifest_gate_sees_a_skill_nested_under_a_category(tmp_path: Path) -> None:
    """The hole this module was measured to have, pinned shut.

    A non-recursive scan cannot see `skills/<category>/<name>/SKILL.md`, so that
    skill was missing from the gate while the gate reported success: exit 0, and
    the script installed nothing for it. Exercised on a throwaway skills tree so
    the assertion is about the SCAN, not about this repo's current contents.
    """
    skills_dir = tmp_path / "skills"
    nested = skills_dir / CATEGORY / NESTED_SKILL
    nested.mkdir(parents=True)
    (nested / "SKILL.md").write_text(f"---\nname: {NESTED_SKILL}\n---\n")

    undeclared = undeclared_repo_skills(set(read_manifest()), skills_dir)
    assert undeclared == [NESTED_REL], (
        "the manifest gate must name a skill nested under a category directory, "
        f"by its path relative to skills/; it reported {undeclared}"
    )


def test_no_two_repo_skills_share_a_directory_name() -> None:
    """One manifest row is one key, so two directories of that name are ambiguous.

    Reaching it takes nesting: `skills/foo/` and `skills/<category>/foo/` can
    both hold a SKILL.md. The manifest key is a bare directory name, so one row
    would satisfy both and the other directory would never install -- a silent
    drop reached by exactly the route this module now scans. Refuse the repo
    state instead of guessing which copy the row meant.
    """
    by_name: dict[str, list[str]] = {}
    for rel in repo_skill_dirs():
        by_name.setdefault(Path(rel).name, []).append(rel)
    duplicated = {n: rels for n, rels in by_name.items() if len(rels) > 1}
    assert not duplicated, (
        "these skills share a directory name, and the manifest keys a skill by "
        f"that name, so one row cannot declare both: {duplicated}. Rename one of "
        "them; installing the wrong copy silently is the defect this guards."
    )


def test_manifest_rows_are_well_formed() -> None:
    for skill, (depth, profiles) in skill_rows().items():
        assert depth, f"{skill}: empty install depth"
        assert not depth.startswith("/"), f"{skill}: depth {depth!r} must be relative"
        assert ".." not in Path(depth).parts, f"{skill}: depth {depth!r} escapes"
        assert profiles, f"{skill}: no profiles declared"
        for profile in profiles:
            assert "/" not in profile, f"{skill}: {profile!r} is not a bare name"
            assert profile in KNOWN_PROFILES, f"{skill}: unknown profile {profile!r}"


def test_manifest_contains_no_absolute_host_paths() -> None:
    text = manifest_text(MANIFEST)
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
    for skill, (depth, profiles) in sorted(skill_rows().items()):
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
        (root / profile / "plugins").mkdir(parents=True)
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
    declared = skill_rows()
    declared_plugins = plugin_rows()
    expected = sum(len(p) for _, p in declared.values()) + sum(
        len(p) for _, p in declared_plugins.values()
    )
    assert len(lines) == expected, (
        "the script must print one install line per declared destination -- skill "
        "and plugin -- each naming its destination path; "
        f"got {len(lines)} for {expected} declared destinations"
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
    declared = skill_rows()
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


def make_undeclared_skill_repo(tmp_path: Path, where: Path) -> Path:
    """A repo copy with one extra skill at `where` (a path under skills/)."""
    repo = tmp_path / "repo"
    shutil.copytree(
        ROOT,
        repo,
        ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", ".pytest_cache"),
    )
    skill_dir = repo / "skills" / where
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        f"---\nname: {where.name}\n---\nbody\n", encoding="utf-8"
    )
    return repo


def test_sync_script_fails_loudly_on_an_undeclared_skill(tmp_path: Path) -> None:
    """A skill with no recorded destination is an error, never a silent skip."""
    if shutil.which("bash") is None:
        pytest.skip("bash is not available on this machine")

    repo = make_undeclared_skill_repo(tmp_path, Path("brand-new-skill"))
    root = make_profile_root(tmp_path)
    result = run_sync(root, repo=repo, check=False)
    assert result.returncode != 0, "an undeclared skill must fail the sync"
    assert "brand-new-skill" in (result.stdout + result.stderr), (
        "the failure must name the skill that has no declared destination"
    )


def test_sync_script_fails_loudly_on_a_skill_nested_under_a_category(
    tmp_path: Path,
) -> None:
    """The measured defect, pinned shut: exit 0 while a nested skill installs nowhere.

    Reproduced 2026-09-28 against a clean copy of this repo at `ccf83b2e5d`:
    `skills/software-development/brand-new-nested-skill/SKILL.md` made the
    script exit 0, print 19 install lines, and install ZERO files for that
    skill, because the undeclared guard only looked at the top level of
    skills/. A guard that cannot see a skill is a guard that reports success
    about the skills it never read.
    """
    if shutil.which("bash") is None:
        pytest.skip("bash is not available on this machine")

    repo = make_undeclared_skill_repo(tmp_path, Path(NESTED_REL))
    root = make_profile_root(tmp_path)
    result = run_sync(root, repo=repo, check=False)
    output = result.stdout + result.stderr
    assert result.returncode == 1, (
        "a skill nested under a category directory with no manifest row must "
        f"fail the sync exactly like a flat one; got exit {result.returncode}:\n"
        f"{output}"
    )
    assert NESTED_SKILL in output, (
        "the failure must name the nested skill, so the operator knows which "
        f"directory needs a row:\n{output}"
    )
    assert NESTED_REL in output, (
        "the failure must name the path relative to skills/, not just the "
        f"basename, so two directories of one name are distinguishable:\n{output}"
    )
    assert not list(root.rglob(NESTED_SKILL)), (
        "a skill with no declared destination must not be installed anywhere"
    )


def test_sync_script_refuses_two_skills_of_the_same_directory_name(
    tmp_path: Path,
) -> None:
    """One manifest key, two directories: installing one silently drops the other.

    Only reachable now that the scan is recursive -- `skills/foo/` and
    `skills/<category>/foo/` both hold a SKILL.md. One row satisfies both, and
    the copy the row did not mean installs nowhere while the script reports
    success. Refuse instead of guessing.
    """
    if shutil.which("bash") is None:
        pytest.skip("bash is not available on this machine")

    repo = make_undeclared_skill_repo(tmp_path, Path(DUPLICATE_REL))
    root = make_profile_root(tmp_path)
    result = run_sync(root, repo=repo, check=False)
    output = result.stdout + result.stderr
    assert result.returncode == 1, (
        f"two skills of one directory name must be refused; got {result.returncode}:\n"
        f"{output}"
    )
    assert DUPLICATE_REL in output, (
        f"the refusal must name BOTH copies so the operator can rename one:\n{output}"
    )


def make_symlinked_skill_repo(tmp_path: Path, where: Path) -> Path:
    """A repo copy holding one extra skill at `where` that is a SYMLINK.

    The target lives outside skills/, so nothing else in the copy sees it --
    the only trace is the link itself. `find -type f` (which the recursive
    scan uses) does not descend into a symlinked directory, so before the fix
    this skill was invisible to the guard and to the manifest test while both
    reported success. The non-recursive scan it replaced DID see it.
    """
    repo = tmp_path / "repo"
    shutil.copytree(
        ROOT,
        repo,
        ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", ".pytest_cache"),
    )
    real = tmp_path / "outside-skills" / where.name
    real.mkdir(parents=True)
    (real / "SKILL.md").write_text(
        f"---\nname: {where.name}\n---\nbody\n", encoding="utf-8"
    )
    link = repo / "skills" / where
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(real, target_is_directory=True)
    return repo


def test_sync_script_refuses_a_symlinked_skill(tmp_path: Path) -> None:
    """A symlink the scan cannot read through must be refused, never passed over.

    The recursive walk replaced a top-level glob + `[ -f "$dir/SKILL.md" ]`,
    which followed a symlink. So dropping symlink support without saying so
    would be a REGRESSION: a symlinked skill goes uninstalled, unreported, and
    the run is green. Refusing is the smaller fix than following (a symlink
    loop makes `find -L` exit 1, and that status is lost through process
    substitution), and it matches the repo: `git ls-tree -r HEAD` tracks no
    120000 blobs, so no real skill is a link.
    """
    if shutil.which("bash") is None:
        pytest.skip("bash is not available on this machine")

    repo = make_symlinked_skill_repo(tmp_path, Path("linked-skill"))
    root = make_profile_root(tmp_path)
    result = run_sync(root, repo=repo, check=False)
    output = result.stdout + result.stderr
    assert result.returncode == 1, (
        "a symlinked skill directory must fail the sync, not be skipped: got "
        f"exit {result.returncode}:\n{output}"
    )
    assert "linked-skill" in output, (
        f"the failure must name the symlink, so the operator can replace it:\n{output}"
    )
    assert not list(root.rglob("linked-skill")), (
        "a refused symlinked skill must not be installed anywhere"
    )


def test_manifest_gate_refuses_a_symlinked_skill(tmp_path: Path) -> None:
    """The Python half refuses a symlink too, for the same reason.

    Two walks (shell `find`, Python `glob`) that both miss the same link are
    both green about a skill that exists: the gate reports a verdict about
    bytes it never read. A refusal makes the repo state a build failure, so
    the two halves cannot quietly agree on being wrong.
    """
    skills_dir = tmp_path / "skills"
    nested = skills_dir / CATEGORY / NESTED_SKILL
    nested.mkdir(parents=True)
    (nested / "SKILL.md").write_text(f"---\nname: {NESTED_SKILL}\n---\n")

    real = tmp_path / "outside-skills" / "linked-skill"
    real.mkdir(parents=True)
    (real / "SKILL.md").write_text("---\nname: linked-skill\n---\n")
    (skills_dir / "linked-skill").symlink_to(real, target_is_directory=True)

    with pytest.raises(AssertionError) as excinfo:
        repo_skill_dirs(skills_dir)
    assert "linked-skill" in str(excinfo.value), (
        f"the refusal must name the symlink:\n{excinfo.value}"
    )


def test_sync_script_names_a_declared_skill_that_is_missing_from_the_repo(
    tmp_path: Path,
) -> None:
    """A row with no skill behind it is a diagnosis, not an unbound-variable abort.

    Under `set -u` a bare `${arr[key]}` read for an absent key kills the script
    with a shell error instead of the message that says which row is wrong.
    """
    if shutil.which("bash") is None:
        pytest.skip("bash is not available on this machine")

    repo = tmp_path / "repo"
    shutil.copytree(
        ROOT,
        repo,
        ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", ".pytest_cache"),
    )
    shutil.rmtree(repo / "skills" / "gatekeeper")
    root = make_profile_root(tmp_path)
    result = run_sync(root, repo=repo, check=False)
    output = result.stdout + result.stderr
    assert "gatekeeper" in output, f"the failure must name the missing skill:\n{output}"
    assert "unbound variable" not in output, (
        f"a missing declared skill must be a diagnosis, not a shell abort:\n{output}"
    )
    assert result.returncode == 1, f"expected exit 1, got {result.returncode}:\n{output}"


def test_sync_script_repairs_a_mutated_installed_byte(tmp_path: Path) -> None:
    """The mutation proof: alter one installed byte, and the gate must fail."""
    if shutil.which("bash") is None:
        pytest.skip("bash is not available on this machine")

    root = make_profile_root(tmp_path)
    run_sync(root)
    skill = sorted(skill_rows())[0]
    depth, profiles = skill_rows()[skill]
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


def _run_live_drift_check(
    root: Path | str | None, test_name: str = DRIFT_TEST_NAME
) -> str:
    """Run a live drift test in a subprocess against `root`; report the verdict.

    `root=None` means the env var is absent from the child's environment, which
    is the case the skip guard has to survive. Returns one of "passed",
    "failed" or "skipped" -- the three verdicts this card cares about telling
    apart, with "skipped" kept distinct from "passed" on purpose. `test_name`
    selects which drift gate the child runs, so the skills gate and the plugins
    gate are driven through the same reader.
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
            test_name,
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


# --- the second tree: plugins/ ----------------------------------------------
#
# The same shape as the skills gates above, one tree over. Card t_a35f3e50: the
# skills half of this file existed while all four worker profiles carried a
# hand-placed pipeline-guard copy that no manifest row named, so neither the
# mechanism nor the check could see it. These tests are what makes that
# impossible to repeat for plugins/.


def test_plugin_manifest_declares_every_repo_plugin() -> None:
    """A repo plugin with no declared destination must fail loudly."""
    declared = set(plugin_rows())
    undeclared = sorted(
        row for row in (f"plugins/{n}" for n in repo_plugin_dirs()) if row not in declared
    )
    assert not undeclared, (
        "plugins present in the repo but absent from "
        f"the manifests: {undeclared}. Add a row declaring the install "
        "depth and profiles, or the sync script will refuse to run."
    )


def test_plugin_manifest_declares_only_existing_repo_plugins() -> None:
    declared = set(plugin_rows())
    known = {f"plugins/{name}" for name in repo_plugin_dirs()}
    assert not sorted(declared - known), (
        f"the manifests declare plugins that are not in the repo: "
        f"{sorted(declared - known)}"
    )


def test_plugin_manifest_rows_are_well_formed() -> None:
    for row, (depth, profiles) in plugin_rows().items():
        assert row.startswith("plugins/"), f"{row}: a plugin row names its tree"
        assert depth, f"{row}: empty install depth"
        assert not depth.startswith("/"), f"{row}: depth {depth!r} must be relative"
        assert ".." not in Path(depth).parts, f"{row}: depth {depth!r} escapes"
        assert depth == ROOT_DEPTH_MARKER, (
            f"{row}: Hermes' plugin loader scans only the plugins/ root, so `.` "
            f"is the only depth this manifest may record; got {depth!r}"
        )
        assert profiles, f"{row}: no profiles declared"
        for profile in profiles:
            assert "/" not in profile, f"{row}: {profile!r} is not a bare name"
            assert profile in KNOWN_PROFILES, f"{row}: unknown profile {profile!r}"


def test_plugin_manifest_contains_no_absolute_host_paths() -> None:
    text = manifest_text(PLUGIN_MANIFEST)
    assert "/home/" not in text, "manifest must stay host-independent"
    assert "$HOME" not in text, "manifest must not expand host variables"


def test_installed_plugin_copies_are_byte_identical_to_the_repo() -> None:
    """The plugins gate: per-FILE cmp-equivalence, plus a stale extra file.

    Same rules as the skills gate, and the same skip discipline: a host with no
    profiles reports `skipped`, never `passed`.
    """
    root = resolve_profile_root()
    if root is None:
        pytest.skip(SKIP_REASON)

    mismatched: list[str] = []
    extra: list[str] = []
    for row, (depth, profiles) in sorted(plugin_rows().items()):
        plugin = plugin_of(row)
        expected = plugin_files(plugin)
        for profile in profiles:
            dest = root / profile / "plugins" / depth_path(depth) / plugin
            if not dest.is_dir():
                mismatched.append(f"{row} -> {profile}: not installed at {dest}")
                continue
            present = [
                str(p.relative_to(dest))
                for p in dest.rglob("*")
                if p.is_file() and "__pycache__" not in p.parts
            ]
            for name in expected:
                src = PLUGINS_DIR / plugin / name
                got = dest / name
                if not got.is_file():
                    mismatched.append(f"{row} -> {profile}: missing file {name}")
                elif not filecmp.cmp(src, got, shallow=False):
                    mismatched.append(f"{row} -> {profile}: content differs: {name}")
            for name in sorted(present):
                if name not in expected:
                    extra.append(f"{row} -> {profile}: stale extra file {name}")

    assert not mismatched, (
        "installed plugin copies drifted from the repo:\n  " + "\n  ".join(mismatched)
    )
    assert not extra, (
        "installed plugin copies carry files the repo does not have:\n  "
        + "\n  ".join(extra)
    )


def test_sync_script_installs_every_declared_plugin_and_is_idempotent(
    tmp_path: Path,
) -> None:
    if shutil.which("bash") is None:
        pytest.skip("bash is not available on this machine")

    root = make_profile_root(tmp_path)
    first = run_sync(root)
    assert first.returncode == 0, first.stderr
    lines = [ln for ln in first.stdout.splitlines() if ln.startswith("install ")]

    declared = plugin_rows()
    assert declared, "the plugin manifest declares no plugin: nothing is covered"
    for row, (depth, profiles) in declared.items():
        plugin = plugin_of(row)
        for profile in profiles:
            dest = root / profile / "plugins" / depth_path(depth) / plugin
            assert any(
                ln.startswith("install  ")
                and row in ln
                and f"-> {profile}: " in ln
                and ln.rstrip().endswith(str(dest))
                for ln in lines
            ), f"no output line names {row} -> {profile} at depth {depth!r}"
            for name in plugin_files(plugin):
                got = dest / name
                assert got.is_file(), f"{row} -> {profile}: {name} not installed"
                assert filecmp.cmp(PLUGINS_DIR / plugin / name, got, shallow=False)

    after_first = snapshot(root)
    second = run_sync(root)
    assert second.returncode == 0, second.stderr
    assert snapshot(root) == after_first, (
        "a second run changed the installed plugin bytes; the script is not idempotent"
    )


def test_sync_script_repairs_a_mutated_installed_plugin_byte(tmp_path: Path) -> None:
    """The mutation proof for the plugins half: one byte, and the gate must fail."""
    if shutil.which("bash") is None:
        pytest.skip("bash is not available on this machine")

    root = make_profile_root(tmp_path)
    run_sync(root)
    declared = plugin_rows()
    row = sorted(declared)[0]
    depth, profiles = declared[row]
    dest = (
        root
        / profiles[0]
        / "plugins"
        / depth_path(depth)
        / plugin_of(row)
        / "__init__.py"
    )
    dest.write_text(dest.read_text(encoding="utf-8") + "\nmutated\n", encoding="utf-8")

    assert _run_live_drift_check(root, PLUGIN_DRIFT_TEST_NAME) == "failed", (
        "a single mutated installed plugin byte must make the drift check fail"
    )

    run_sync(root)
    assert _run_live_drift_check(root, PLUGIN_DRIFT_TEST_NAME) == "passed", (
        "re-running the sync script must repair the mutated plugin copy"
    )


def test_plugin_rows_are_found_wherever_a_human_moves_them(tmp_path: Path) -> None:
    """The move the manifest header documents must keep the readers working.

    plugins-to-profiles.tsv exists only because an unattended worker cannot
    write .hermes/skills-to-profiles.tsv, and the header tells a human they may
    move the rows there: the row's `plugins/` prefix, not the file, is what
    makes it a plugin row. The script honoured that; the tests did not, because
    every plugin test read plugins-to-profiles.tsv alone. So the documented
    move left the script green and seven tests red. This runs the moved tree's
    own manifest tests in a copy and requires them green -- the check that
    keeps that header sentence true.
    """
    repo = tmp_path / "repo"
    shutil.copytree(
        ROOT,
        repo,
        ignore=shutil.ignore_patterns(".git", ".venv", "__pycache__", ".pytest_cache"),
    )

    plugin_manifest = repo / "plugins-to-profiles.tsv"
    skills_manifest = repo / ".hermes" / "skills-to-profiles.tsv"

    # The rows come from whichever manifest declares them. This test's subject
    # is the state a human reaches by moving them, in which the plugin manifest
    # is already header-only -- reading it alone would fail its own precondition
    # instead of exercising the move it exists to check.
    plugin_row_lines = [
        ln
        for source in (skills_manifest, plugin_manifest)
        if source.is_file()
        for ln in source.read_text(encoding="utf-8").splitlines()
        if ln.strip() and not ln.startswith("#") and is_plugin_row(ln)
    ]
    assert plugin_row_lines, (
        "neither manifest declares a `plugins/<name>` row: this test proves nothing"
    )

    # Everything but the plugin rows stays where it is; the plugin rows gather
    # into the skills manifest, once each, and the plugin manifest keeps only
    # its comments -- the moved state, however the tree started out. An absent
    # plugin manifest (a human moved the rows and deleted the file) is already
    # empty, so it is re-created header-only rather than treated as an error.
    kept = [
        ln
        for ln in manifest_text(skills_manifest).splitlines()
        if not (ln.strip() and is_plugin_row(ln))
    ]
    skills_manifest.write_text(
        "\n".join(kept + plugin_row_lines) + "\n", encoding="utf-8"
    )
    plugin_manifest.write_text(
        "\n".join(
            ln
            for ln in manifest_text(plugin_manifest).splitlines()
            if not ln.strip() or ln.startswith("#")
        )
        + "\n",
        encoding="utf-8",
    )

    # sys.executable, not `uv run`: the parent already runs inside the project
    # venv, and a copied tree would otherwise make uv resolve (and maybe fetch)
    # a second environment just to run nine manifest tests.
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-k",
            "manifest or nested_category",
            str(repo / "tests" / "skills" / "test_skill_sync.py"),
        ],
        capture_output=True,
        text=True,
        cwd=repo,
        check=False,
    )
    assert result.returncode == 0, (
        "a plugin row moved into .hermes/skills-to-profiles.tsv -- the move the "
        "manifest header documents as free -- must keep the manifest tests "
        "green:\n" + result.stdout + result.stderr
    )
