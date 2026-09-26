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
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "pipeline-guard" / "__init__.py"
TEST = ROOT / "tests" / "test_skill_write_guard.py"
ORIGINAL = PLUGIN.read_text(encoding="utf-8")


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
    PLUGIN.write_text(ORIGINAL, encoding="utf-8")


def main() -> int:
    failures: list[str] = []

    # Baseline: the suite is green on the unmutated rule, or nothing below means
    # anything.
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
        PLUGIN.write_text(ORIGINAL.replace(old, new, 1), encoding="utf-8")
        code, out = run_tests()
        n = re.search(r"(\d+) failed", out)
        print(f"[attack 1] {label}: exit={code} {n.group(0) if n else 'NO FAILURES'}")
        if code == 0:
            failures.append(f"{label} was not caught: the suite stayed green")
    restore()

    # --- Attack 2: mutate the source of truth, the path pattern ------------
    # If the pattern stops matching a real install shape, the count of failing
    # tests must move with it. A narrower pattern must fail MORE, not fewer.
    old_pattern = 'r"(?<![\\w-])profiles/[^/\\s]+/skills(?:/|$)"'
    assert old_pattern in ORIGINAL, "path-pattern anchor missing"
    mutations = [
        (
            'r"(?<![\\w-])profiles/[^/\\s]+/skills(?:/|$)"',
            'r"(?<![\\w-])profiles/never-matches-this/skills(?:/|$)"',
            "pattern matches no install",
        ),
        (
            'r"(?<![\\w-])profiles/[^/\\s]+/skills(?:/|$)"',
            'r"(?<![\\w-])profiles/[^/\\s]+/skills/WORKER-ONLY-SENTINEL(?:/|$)"',
            "pattern matches only an unnameable depth",
        ),
    ]
    for old, new, label in mutations:
        restore()
        PLUGIN.write_text(ORIGINAL.replace(old, new, 1), encoding="utf-8")
        code, out = run_tests()
        n = re.search(r"(\d+) failed", out)
        print(f"[attack 2] {label}: exit={code} {n.group(0) if n else 'NO FAILURES'}")
        if code == 0:
            failures.append(f"{label} was not caught: the suite stayed green")
    restore()

    # --- Attack 3: soften the refusal message ------------------------------
    # The card requires the refusal to NAME the mechanism. Strip both named
    # pointers and the message-content tests must fail.
    for needle, label in [
        ("`bash scripts/sync-skills.sh`", "the run command"),
        (".hermes/skills-to-profiles.tsv", "the manifest"),
    ]:
        assert needle in ORIGINAL, f"refusal anchor missing: {needle}"
        restore()
        PLUGIN.write_text(ORIGINAL.replace(needle, "something else", 1), encoding="utf-8")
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
    verdict = module._on_pre_tool_call(
        tool_name="write_file",
        args={
            "path": "/home/hermes/.hermes/profiles/planner/skills/software-development"
            "/pipeline-worker/SKILL.md",
            "content": "x",
        },
    )
    assert verdict is not None and verdict["action"] == "block"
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
