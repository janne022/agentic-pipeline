"""`is_js_test_file` matches only JS/TS test files (#326 / #324)."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentic_pipeline.g0 import is_js_test_file


@pytest.mark.parametrize(
    "path",
    [
        "a.spec.tsx",
        "src/a.test.ts",
        "web/b.spec.js",
        "web/c.test.jsx",
        "pkg/d.test.mjs",
        "pkg/e.spec.cjs",
        "web\\win\\f.test.ts",
        "web/__tests__/helper.ts",
    ],
)
def test_js_and_ts_test_files_match(path: str) -> None:
    assert is_js_test_file(path)


@pytest.mark.parametrize(
    "path",
    [
        "foo.test.js.bak",
        "x.test.py",
        "src/y.spec.rb",
        "notes.test.md",
        "web/a.test.tsx.orig",
        "web/app.ts",
    ],
)
def test_other_extensions_do_not_match(path: str) -> None:
    assert not is_js_test_file(path)


def test_vendored_g0_copy_is_byte_identical() -> None:
    root = Path(__file__).resolve().parents[1]
    assert (root / ".apipe" / "pipeline" / "g0.py").read_bytes() == (
        root / "src" / "agentic_pipeline" / "g0.py"
    ).read_bytes()
