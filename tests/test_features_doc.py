"""README feature list generated from the registry (issue #335)."""

from __future__ import annotations

import re
from dataclasses import replace
from pathlib import Path

from hermes_pipeline import cli
from hermes_pipeline.features import KINDS, REGISTRY
from hermes_pipeline.features_doc import (
    BEGIN,
    END,
    apply_block,
    committed_block,
    render_readme_section,
)

README = Path(__file__).resolve().parents[1] / "README.md"


def test_render_is_deterministic():
    assert render_readme_section(REGISTRY) == render_readme_section(REGISTRY)
    assert render_readme_section(REGISTRY) == render_readme_section(tuple(reversed(REGISTRY)))


def test_every_entry_appears_exactly_once():
    out = render_readme_section(REGISTRY)
    for f in REGISTRY:
        name = f.id.split(":", 1)[1]
        kind_section = re.search(
            r"<details><summary><b>[^<]*</b> \(\d+\)</summary>.*?</details>", out, re.DOTALL
        )
        assert kind_section
        rows = [ln for ln in out.splitlines() if ln.startswith(f"| `{name}` |")]
        # names can repeat across kinds; count rows for this exact kind instead
        same_name = [g for g in REGISTRY if g.id.split(":", 1)[1] == name]
        assert len(rows) == len(same_name), f.id


def test_section_counts_match():
    out = render_readme_section(REGISTRY)
    counts = [int(n) for n in re.findall(r"</b> \((\d+)\)</summary>", out)]
    expected = [sum(1 for f in REGISTRY if f.kind == k) for k in KINDS]
    assert counts == [n for n in expected if n]
    rows = [ln for ln in out.splitlines() if ln.startswith("| `")]
    assert len(rows) == len(REGISTRY)


def test_readme_block_matches_render():
    block = committed_block(README.read_text(encoding="utf-8"))
    assert block is not None, "README.md lost its features markers"
    expected = f"{BEGIN}\n{render_readme_section(REGISTRY)}{END}"
    assert block == expected, "README feature list is stale; run `hpipe features readme --write`"


def test_pipes_are_escaped():
    f = replace(REGISTRY[0], purpose="a | b", id="cli:x|y")
    out = render_readme_section((f,))
    assert "a \\| b" in out
    assert "`x\\|y`" in out


def test_details_blank_line_rule():
    lines = render_readme_section(REGISTRY).splitlines()
    for i, ln in enumerate(lines):
        if ln.startswith("<details>"):
            assert lines[i + 1] == ""
        if ln == "</details>":
            assert lines[i - 1] == ""


def test_known_gap_link_and_opt_in_flag():
    out = render_readme_section(REGISTRY)
    assert "[#335](https://github.com/janne022/hermes-pipeline/issues/335)" in out
    assert "opt-in (`--design`)" in out


def test_cli_check_and_write(tmp_path, capsys):
    text = f"# t\n\n{BEGIN}\nold\n{END}\n"
    (tmp_path / "README.md").write_text(text, encoding="utf-8")
    assert cli.main(["features", "readme", "--check", "--repo", str(tmp_path)]) == 1
    assert cli.main(["features", "readme", "--write", "--repo", str(tmp_path)]) == 0
    assert (tmp_path / "README.md").read_text(encoding="utf-8") == apply_block(text)
    assert cli.main(["features", "readme", "--check", "--repo", str(tmp_path)]) == 0


def test_cli_without_markers_fails(tmp_path):
    (tmp_path / "README.md").write_text("# t\n", encoding="utf-8")
    assert cli.main(["features", "readme", "--check", "--repo", str(tmp_path)]) == 2
