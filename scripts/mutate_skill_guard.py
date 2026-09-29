"""Mutation proofs for rule G-D.

Three attacks, because they catch different failures:
  1. restore the old literal (drop the rule from dispatch) -> tests must fail
  2. mutate the source of truth (the profile-skill path pattern) -> the
     follow-the-value property must hold
  3. for the refusal message, assert it was watched refuse AND name what
     it says

Run as: uv run python scripts/mutate_skill_guard.py
Exits 0 only if every mutation was actually caught.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "pipeline-guard" / "__init__.py"
TEST = ROOT / "tests" / "test_skill_write_guard.py"
ORIGINAL = PLUGIN.read_text(encoding="utf-8")


def write_guard(text: str) -> None:
    """Write the guard source and drop its bytecode cache.

    A timestamp pyc is validated on (integer source mtime, source size), and one
    attack below swaps `plugins/<name>` for `something else` -- same byte length.
    A restore landing in the same second as that mutation leaves python loading
    MUTATED bytecode, and the run then reports the restored, unmutated rule as
    broken. Measured, not theorised: the final check and the next baseline both
    came back red with the correct source on disk. Dropping the cache makes
    every run read the source that was just written.
    """
    PLUGIN.write_text(text, encoding="utf-8")
    shutil.rmtree(PLUGIN.parent / "__pycache__", ignore_errors=True)


def run_tests() -> tuple[int, str]:
    result = subprocess.run(
        ["uv", "run", "pytest", "-q", "--no-header", str(TEST)],
        capture_output=True,
        text=True,
        cwd=ROOT,
        check=False,
    )
    return result.returncode, result.stdout + result.stderr


def restore() -> None:
    write_guard(ORIGINAL)


def main() -> int:
    failures: list[str] = []

    # Baseline: the suite is green on the unmutated rule, or nothing below means
    # anything. restore() first, so a run interrupted mid-attack cannot leave
    # poisoned bytecode that makes this baseline lie.
    restore()
    code, out = run_tests()
    baseline = re.search(r"(\d+) passed", out)
    print(f"[baseline] exit={code} {baseline.group(0) if baseline else out[-200:]}")
    if code != 0:
        print("FAIL: baseline is not green; the proofs below would be vacuous")
        return 1

    # --- Attack 1: remove the rule from dispatch entirely -------------------
    for old, new, label in [
        (
            "                or _check_profile_skill_write(command=command)\n",
            "",
            "G-D dropped from the terminal chain",
        ),
        (
            "        if tool_name in _SKILL_WRITE_TOOLS:\n"
            "            return _check_profile_skill_write(path=arguments.get(\"path\"))\n",
            "",
            "G-D dropped from the write-tool chain",
        ),
    ]:
        assert old in ORIGINAL, f"mutation anchor missing: {label}"
        restore()
        write_guard(ORIGINAL.replace(old, new, 1))
        code, out = run_tests()
        n = re.search(r"(\d+) failed", out)
        print(f"[attack 1] {label}: exit={code} {n.group(0) if n else 'NO FAILURES'}")
        if code == 0:
            failures.append(f"{label} was not caught: the suite stayed green")
    restore()

    # --- Attack 2: mutate the source of truth, the path pattern ------------
    # If the pattern stops matching a real install shape, the count of failing
    # tests must move with it. A narrower pattern must fail MORE, not fewer.
    old_pattern = 'r"(?<![\\w-])profiles/[^/\\s]+/(?:skills|plugins)(?:/|$)"'
    assert old_pattern in ORIGINAL, "path-pattern anchor missing"
    mutations = [
        (
            old_pattern,
            'r"(?<![\\w-])profiles/never-matches-this/(?:skills|plugins)(?:/|$)"',
            "pattern matches no install",
        ),
        (
            old_pattern,
            'r"(?<![\\w-])profiles/[^/\\s]+/(?:skills|plugins)/WORKER-ONLY-SENTINEL(?:/|$)"',
            "pattern matches only an unnameable depth",
        ),
        # The scope widening has to be load bearing: narrowing it back to the
        # skills tree alone must turn the plugins tests red, not leave them
        # green because they were never routed through this pattern.
        (
            old_pattern,
            'r"(?<![\\w-])profiles/[^/\\s]+/skills(?:/|$)"',
            "plugins dropped from the widened scope",
        ),
    ]
    for old, new, label in mutations:
        restore()
        write_guard(ORIGINAL.replace(old, new, 1))
        code, out = run_tests()
        n = re.search(r"(\d+) failed", out)
        print(f"[attack 2] {label}: exit={code} {n.group(0) if n else 'NO FAILURES'}")
        if code == 0:
            failures.append(f"{label} was not caught: the suite stayed green")
    restore()

    # --- Attack 2b: the one carve-out must stay anchored --------------------
    # The widened scope exempts a plugin's own cache/, and it is anchored to the
    # profile's plugin tree. Softening it to a substring is exactly the shape
    # that exempts a real install (or a plugin directory literally named cache),
    # so the anchored tests have to notice.
    anchored = (
        'r"(?<![\\w-])profiles/[^/\\s]+/plugins/[^/\\s]+/(?:[^/\\s]+/)*cache(?:/|$)"'
    )
    assert anchored in ORIGINAL, "cache carve-out anchor missing"
    for new, label in [
        ('r"cache"', "carve-out softened to any path containing cache"),
        ('r"cache/"', "carve-out softened to any path containing cache/"),
    ]:
        restore()
        write_guard(ORIGINAL.replace(anchored, new, 1))
        code, out = run_tests()
        n = re.search(r"(\d+) failed", out)
        print(f"[attack 2b] {label}: exit={code} {n.group(0) if n else 'NO FAILURES'}")
        if code == 0:
            failures.append(f"{label} was not caught: the suite stayed green")
    restore()

    # --- Attack 3: soften the refusal message ------------------------------
    # The card requires the refusal to NAME the mechanism. Strip both named
    # pointers and the message-content tests must fail.
    for needle, label in [
        ("`bash scripts/sync-skills.sh`", "the run command"),
        (".hermes/skills-to-profiles.tsv", "the manifest"),
        ("plugins/<name>", "the plugin tree the rule also covers"),
    ]:
        assert needle in ORIGINAL, f"refusal anchor missing: {needle}"
        restore()
        write_guard(ORIGINAL.replace(needle, "something else", 1))
        code, out = run_tests()
        n = re.search(r"(\d+) failed", out)
        print(f"[attack 3] refusal without {label}: exit={code} {n.group(0) if n else 'NO FAILURES'}")
        if code == 0:
            failures.append(f"refusal without {label} was not caught")
    restore()

    # --- Report the refusal the guard actually emits ------------------------
    sys.path.insert(0, str(ROOT / "plugins" / "pipeline-guard"))
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "guard_mut", PLUGIN, submodule_search_locations=[str(PLUGIN.parent / "pipeline-guard")]
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for path in (
        "/home/hermes/.hermes/profiles/planner/skills/software-development"
        "/pipeline-worker/SKILL.md",
        "/home/hermes/.hermes/profiles/planner/plugins/pipeline-guard/__init__.py",
    ):
        verdict = module._on_pre_tool_call(
            tool_name="write_file", args={"path": path, "content": "x"}
        )
        assert verdict is not None and verdict["action"] == "block", path
    print("\n[live refusal] " + verdict["message"])
    for named in ("scripts/sync-skills.sh", ".hermes/skills-to-profiles.tsv", "G-D"):
        if named not in verdict["message"]:
            failures.append(f"live refusal does not name {named!r}")

    code, out = run_tests()
    print(f"\n[final] exit={code}")
    if code != 0:
        failures.append("suite not green after restoring the original rule")

    if failures:
        print("\nFAILURES:")
        for item in failures:
            print(f"  - {item}")
        return 1
    print("\nAll mutations caught; the refusal names the mechanism.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
