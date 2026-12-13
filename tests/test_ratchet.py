"""The ratchet keys findings by (rule, file, normalised line text) (#618)."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ratchet  # noqa: E402


def _scan(root: Path, rule: str, needle: str) -> ratchet.Found:
    """Stand-in linter: one finding per line of mod.py that contains ``needle``."""
    rows = (root / "mod.py").read_text(encoding="utf-8").splitlines()
    return ratchet.collect(root, [(rule, "mod.py", n) for n, row in enumerate(rows, 1) if needle in row])


def _baseline(tmp_path: Path, found: ratchet.Found) -> Path:
    path = tmp_path / "baseline.toml"
    ratchet.dump(path, "# test", found)
    return path


def test_swapped_finding_in_same_file_fails(tmp_path: Path) -> None:
    mod = tmp_path / "mod.py"
    mod.write_text("import os\nimport sys\nx = 1\n", encoding="utf-8")
    base = ratchet.load(_baseline(tmp_path, _scan(tmp_path, "F401", "import")))
    assert ratchet.diff(_scan(tmp_path, "F401", "import"), base) == []
    # fix `import os`, add `import json`: same rule, same file, same count
    mod.write_text("import json\nimport sys\nx = 1\n", encoding="utf-8")
    problems = ratchet.diff(_scan(tmp_path, "F401", "import"), base)
    assert any(p.startswith("NEW F401 at mod.py:1: `importjson`") for p in problems)
    assert any(p.startswith("FIXED F401 in mod.py: `importos`") for p in problems)


def test_moved_line_does_not_fail(tmp_path: Path) -> None:
    mod = tmp_path / "mod.py"
    mod.write_text("import os\nx = 1\n", encoding="utf-8")
    base = ratchet.load(_baseline(tmp_path, _scan(tmp_path, "F401", "import")))
    mod.write_text("# a\n# b\n\n  import   os\nx = 1\n", encoding="utf-8")
    assert ratchet.diff(_scan(tmp_path, "F401", "import"), base) == []


def test_identical_lines_count_up(tmp_path: Path) -> None:
    mod = tmp_path / "mod.py"
    mod.write_text("import os\nx = 1\nimport os\n", encoding="utf-8")
    base = ratchet.load(_baseline(tmp_path, _scan(tmp_path, "F401", "import")))
    assert list(base.values()) == [2]
    mod.write_text("import os\nx = 1\nimport os\nimport os\n", encoding="utf-8")
    problems = ratchet.diff(_scan(tmp_path, "F401", "import"), base)
    assert len(problems) == 1 and problems[0].startswith("NEW F401 at mod.py:1, mod.py:3, mod.py:4")
