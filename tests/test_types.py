"""mypy --strict (#600) on the guard and the controller git layer, with a ratchet.

``[tool.mypy]`` of ``pyproject.toml`` lists the checked modules and the plan for
widening them. Errors that predate it are in ``tests/types_baseline.toml``
(error code, file, count); a new error fails, and so does a baselined one that was
fixed. After fixing, run ``python tests/test_types.py --write-baseline``.
"""
from __future__ import annotations

import re
import subprocess
import sys
import tempfile
import tomllib
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ratchet  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "tests" / "types_baseline.toml"
HEADER = (
    "# mypy --strict errors that predate #600: a ratchet that may only shrink.\n"
    "# Regenerate with `python tests/test_types.py --write-baseline` after fixing."
)
LINE = re.compile(r"^(?P<file>[^:]+):\d+: error: .*\[(?P<code>[a-z-]+)\]$")


def run_mypy(*files: str) -> Counter[ratchet.Key]:
    with tempfile.TemporaryDirectory() as cache:
        proc = subprocess.run(
            [sys.executable, "-m", "mypy", "--cache-dir", cache, "--no-error-summary",
             "--show-column-numbers", "--hide-error-context", *files],
            cwd=ROOT, capture_output=True, text=True, encoding="utf-8", check=False,
        )
    assert proc.returncode in (0, 1), proc.stdout + proc.stderr
    found: Counter[ratchet.Key] = Counter()
    for raw in proc.stdout.splitlines():
        line = re.sub(r"^([^:]+:\d+):\d+:", r"\1:", raw.replace("\\", "/"))
        m = LINE.match(line)
        if m:
            found[(m["code"], m["file"])] += 1
    return found


def test_types_match_baseline() -> None:
    problems = ratchet.diff(run_mypy(), ratchet.load(BASELINE))
    assert not problems, "\n".join(problems)


def test_deliberate_type_error_fails() -> None:
    probe = ROOT / "src" / "agentic_pipeline" / "_tmp_type_probe.py"
    probe.write_text("def f(x):\n    return x\n", encoding="utf-8")
    try:
        found = run_mypy(probe.relative_to(ROOT).as_posix())
    finally:
        probe.unlink()
    assert ("no-untyped-def", "src/agentic_pipeline/_tmp_type_probe.py") in found
    assert ratchet.diff(found, ratchet.load(BASELINE))


def test_security_modules_are_checked_strict() -> None:
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["mypy"]
    assert cfg["strict"] is True
    names = {Path(f).name for f in cfg["files"]}
    assert {"guard_plugin.py", "guard_adapter.py", "guard_hook.py", "_controller_git.py"} <= names


if __name__ == "__main__":
    if sys.argv[1:] == ["--write-baseline"]:
        ratchet.dump(BASELINE, HEADER, run_mypy())
