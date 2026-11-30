"""README feature list generated from the registry (issue #335)."""

from __future__ import annotations

import re
import subprocess
from dataclasses import replace
from pathlib import Path

from agentic_pipeline import cli
from agentic_pipeline.features import KINDS, REGISTRY
from agentic_pipeline.features_doc import (
    BEGIN,
    END,
    apply_block,
    committed_block,
    _TITLES,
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
            r"<details><summary><b>[^<]*</b></summary>.*?</details>", out, re.DOTALL
        )
        assert kind_section
        rows = [ln for ln in out.splitlines() if ln.startswith(f"| `{name}` |")]
        # names can repeat across kinds; count rows for this exact kind instead
        same_name = [g for g in REGISTRY if g.id.split(":", 1)[1] == name]
        assert len(rows) == len(same_name), f.id


def test_rows_match_registry_and_no_counts():
    out = render_readme_section(REGISTRY)
    rows = [ln for ln in out.splitlines() if ln.startswith("| `")]
    assert len(rows) == len(REGISTRY)
    summaries = [ln for ln in out.splitlines() if "<summary>" in ln]
    assert len(summaries) == len({f.kind for f in REGISTRY})
    for ln in summaries:
        assert re.fullmatch(r"<details><summary><b>[^<()]+</b></summary>", ln), ln
    # no other total anywhere outside table rows
    prose = [ln for ln in out.splitlines() if not ln.startswith("| ")]
    assert not [ln for ln in prose if re.search(r"\(\d+\)|\b\d+ (features|entries|commands)\b", ln)]


def test_rows_sorted_by_id_within_section():
    out = render_readme_section(REGISTRY)
    for kind in KINDS:
        ids = [f.id for f in REGISTRY if f.kind == kind]
        if not ids:
            continue
        names = [i.split(":", 1)[1] for i in sorted(ids)]
        sec = re.search(
            rf"<b>{re.escape(_TITLES[kind])}</b></summary>(.*?)</details>", out, re.DOTALL
        )
        assert sec, kind
        got = re.findall(r"^\| `([^`]*)` \|", sec.group(1), re.MULTILINE)
        assert got == [n.replace("|", "\\|") for n in names], kind


def _entry(kind: str, name: str):
    return replace(REGISTRY[0], id=f"{kind}:{name}", kind=kind, purpose=f"purpose of {name}",
                   known_gap=None, flag=None, reach="default")


def _merge(tmp_path, base, a, b):
    files = {}
    for label, reg in (("base", base), ("a", a), ("b", b)):
        f = tmp_path / f"{label}.md"
        f.write_text(render_readme_section(reg), encoding="utf-8", newline="")
        files[label] = f
    return subprocess.run(
        ["git", "merge-file", "-p", "a.md", "base.md", "b.md"],
        cwd=tmp_path, capture_output=True, text=True,
    )


def test_merge_same_section_non_adjacent(tmp_path):
    ea = _entry("cli", "aaa-first-new")
    eb = _entry("cli", "zzz-last-new")
    r = _merge(tmp_path, REGISTRY, REGISTRY + (ea,), REGISTRY + (eb,))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout == render_readme_section(REGISTRY + (ea, eb))


def test_merge_different_sections(tmp_path):
    ea = _entry("cli", "mmm-new")
    eb = _entry("gate", "mmm-new")
    r = _merge(tmp_path, REGISTRY, REGISTRY + (ea,), REGISTRY + (eb,))
    assert r.returncode == 0, r.stdout + r.stderr
    assert r.stdout == render_readme_section(REGISTRY + (ea, eb))


def test_readme_block_matches_render():
    block = committed_block(README.read_text(encoding="utf-8"))
    assert block is not None, "README.md lost its features markers"
    expected = f"{BEGIN}\n{render_readme_section(REGISTRY)}{END}"
    assert block == expected, "README feature list is stale; run `apipe features readme --write`"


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
    assert "[#335](https://github.com/janne022/agentic-pipeline/issues/335)" in out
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
