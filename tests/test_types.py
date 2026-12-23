"""mypy --strict (#600) on the guard and the controller git layer, with a ratchet.

``[tool.mypy]`` of ``pyproject.toml`` lists the checked modules and the plan for
widening them. Errors that predate it are in ``tests/types_baseline.toml``
(error code, file, count); a new error fails, and so does a baselined one that was
fixed. After fixing, run ``python tests/test_types.py --write-baseline``.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ratchet  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "tests" / "types_baseline.toml"
HEADER = (
    "# mypy --strict errors that predate #600: a ratchet that may only shrink.\n"
    "# Regenerate with `python tests/test_types.py --write-baseline` after fixing."
)
LINE = re.compile(r"^(?P<file>[^:]+):(?P<line>\d+): error: .*\[(?P<code>[a-z-]+)\]$")


def run_mypy(*files: str, root: Path = ROOT) -> ratchet.Found:
    with tempfile.TemporaryDirectory() as cache:
        proc = subprocess.run(
            [sys.executable, "-m", "mypy", "--cache-dir", cache, "--no-error-summary", *files],
            cwd=root, capture_output=True, text=True, encoding="utf-8", check=False,
        )
    assert proc.returncode in (0, 1), proc.stdout + proc.stderr
    items: list[tuple[str, str, int]] = []
    for raw in proc.stdout.splitlines():
        line = re.sub(r"^([^:]+:\d+):\d+:", r"\1:", raw.replace("\\", "/"))
        m = LINE.match(line)
        if m:
            items.append((m["code"], m["file"], int(m["line"])))
    return ratchet.collect(root, items)


def test_types_match_baseline() -> None:
    problems = ratchet.diff(run_mypy(), ratchet.load(BASELINE))
    assert not problems, "\n".join(problems)


def test_deliberate_type_error_fails(tmp_path: Path) -> None:
    # On a copy: other tests build and read the real src/ at the same time (#680).
    package = "src/agentic_pipeline"  # g0:allow:secrets #680 package path, not a secret
    shutil.copy(ROOT / "pyproject.toml", tmp_path)
    shutil.copytree(ROOT / package, tmp_path / package, ignore=shutil.ignore_patterns("__pycache__"))
    probe = f"{package}/_tmp_type_probe.py"
    (tmp_path / probe).write_text("def f(x):\n    return x\n", encoding="utf-8")
    found = run_mypy(probe, root=tmp_path)
    assert any(r == "no-untyped-def" and f == probe for r, f, _ in found)
    assert ratchet.diff(found, ratchet.load(BASELINE))


def test_security_modules_are_checked_strict() -> None:
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["mypy"]
    assert cfg["strict"] is True
    names = {Path(f).name for f in cfg["files"]}
    assert {"guard_plugin.py", "guard_adapter.py", "guard_hook.py", "_controller_git.py"} <= names


if __name__ == "__main__":
    if sys.argv[1:] == ["--write-baseline"]:
        ratchet.dump(BASELINE, HEADER, run_mypy())
