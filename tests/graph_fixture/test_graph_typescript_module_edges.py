"""TypeScript ``export ... from``, ``require("m")`` and ``import("m")`` are
DEPENDS_ON edges with their line; a non-literal argument is not an edge (#634)."""

from __future__ import annotations

from pathlib import Path

import pytest

from agentic_pipeline.repo_graph import extract

pytestmark = pytest.mark.skipif(
    not extract.tier_a_available(), reason="tree-sitter grammars not installed"
)

SOURCE = """import { a } from "./a";
export { b } from "./b";
export * from "./c";
const d = require("./d");
const e = () => import("./e");
const name = "./f";
const f = require(name);
const g = import(name);
const h = require(`./h`);
"""


def _depends(tmp_path: Path) -> list[tuple[str, int]]:
    (tmp_path / "m.ts").write_text(SOURCE, encoding="utf-8")
    facts = extract.extract_file(tmp_path, "m.ts", "svc")
    return [(e.dst, e.span[0]) for e in facts.edges if e.type == "DEPENDS_ON"]


def test_each_form_is_an_edge_with_its_line(tmp_path: Path) -> None:
    got = dict(_depends(tmp_path))
    assert got['"./a"'] == 1
    assert got['"./b"'] == 2  # export { x } from
    assert got['"./c"'] == 3  # export * from
    assert got['"./d"'] == 4  # require literal
    assert got['"./e"'] == 5  # import() literal


def test_non_literal_arguments_are_not_edges(tmp_path: Path) -> None:
    dsts = [dst for dst, _ in _depends(tmp_path)]
    assert sorted(dsts) == ['"./a"', '"./b"', '"./c"', '"./d"', '"./e"']
