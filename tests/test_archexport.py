"""archexport: golden files, the untranslatable-glob refusal and the CLI (#634)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from agentic_pipeline import archexport, cli
from agentic_pipeline.manifest import load_validate

GOLDEN = Path(__file__).parent / "golden_archexport"
MANIFEST = GOLDEN / "pipeline.yaml"


def _spec():
    return load_validate(MANIFEST).architecture


def _golden(name: str) -> str:
    return (GOLDEN / name).read_text(encoding="utf-8")


def test_import_linter_matches_golden():
    assert archexport.export(_spec(), "import-linter") == _golden("importlinter.toml")


def test_dependency_cruiser_matches_golden():
    assert archexport.export(_spec(), "dependency-cruiser") == _golden("dependency-cruiser.cjs")


def test_output_is_deterministic_and_says_where_it_comes_from():
    for tool in archexport.TOOLS:
        text = archexport.export(_spec(), tool)
        assert text == archexport.export(_spec(), tool)
        assert ".apipe/pipeline.yaml" in text.splitlines()[1]


def _spec_with(tmp_path: Path, body: str):
    p = tmp_path / "pipeline.yaml"
    p.write_text("version: 1\narchitecture:\n" + body, encoding="utf-8")
    return load_validate(p).architecture


def test_untranslatable_glob_names_contract_and_glob(tmp_path):
    spec = _spec_with(tmp_path, """  forbidden:
    - name: no-tests-in-app
      from: ["app/*_view.py"]
      to: ["tests/**"]
      reason: nope
""")
    with pytest.raises(archexport.ExportError) as exc:
        archexport.export(spec, "import-linter")
    (msg,) = exc.value.errors
    assert "'no-tests-in-app'" in msg and "'app/*_view.py'" in msg


def test_layer_with_two_globs_is_refused_not_dropped(tmp_path):
    spec = _spec_with(tmp_path, """  layers:
    - {name: top, paths: ["pkg/a/**", "pkg/b/**"]}
    - {name: low, paths: ["pkg/c/**"]}
""")
    with pytest.raises(archexport.ExportError) as exc:
        archexport.export(spec, "import-linter")
    assert "'top'" in exc.value.errors[0]
    # dependency-cruiser takes any number of globs per layer.
    assert "pkg/a(?:/.*)?|pkg/b(?:/.*)?" in archexport.export(spec, "dependency-cruiser")


@pytest.mark.parametrize(("glob", "module"), [
    ("src/pkg/sub/**", "pkg.sub"),
    ("pkg/sub", "pkg.sub"),
    ("pkg/mod.py", "pkg.mod"),
    ("pkg/__init__.py", "pkg"),
    ("pkg/**", "pkg"),
])
def test_glob_to_module(glob, module):
    assert archexport.glob_to_module(glob) == module


@pytest.mark.parametrize("glob", ["**", "src/**", "pkg/*/x", "pkg/my-dir/**", "pkg/a?"])
def test_glob_to_module_refuses(glob):
    with pytest.raises(ValueError):
        archexport.glob_to_module(glob)


@pytest.mark.parametrize(("glob", "yes", "no"), [
    ("components/**", "components/a/b.tsx", "xcomponents/a.tsx"),
    ("app/**/*.tsx", "app/x/page.tsx", "app/page.ts"),
    ("lib/db.ts", "lib/db.ts", "lib/dbxts"),
])
def test_dependency_cruiser_regex_agrees_with_the_gate_globs(glob, yes, no):
    rx = re.compile(archexport.paths_regex((glob,)))
    assert rx.search(yes) and not rx.search(no)


def test_cli_prints_and_writes(tmp_path, capsys):
    repo = tmp_path / "repo"
    (repo / ".apipe").mkdir(parents=True)
    (repo / ".apipe" / "pipeline.yaml").write_bytes(MANIFEST.read_bytes())
    assert cli.main(["architecture", "export", "--tool", "import-linter",
                     "--repo", str(repo)]) == 0
    assert capsys.readouterr().out == _golden("importlinter.toml")
    assert cli.main(["architecture", "export", "--tool", "dependency-cruiser",
                     "--repo", str(repo), "--output", "dc.cjs"]) == 0
    assert (repo / "dc.cjs").read_text(encoding="utf-8") == _golden("dependency-cruiser.cjs")


def test_cli_refuses_without_section_and_on_bad_glob(tmp_path, capsys):
    repo = tmp_path / "repo"
    (repo / ".apipe").mkdir(parents=True)
    manifest = repo / ".apipe" / "pipeline.yaml"
    manifest.write_text("version: 1\n", encoding="utf-8")
    assert cli.main(["architecture", "export", "--tool", "import-linter",
                     "--repo", str(repo)]) == 2
    assert "no architecture: section" in capsys.readouterr().err
    manifest.write_text(
        "version: 1\narchitecture:\n  forbidden:\n    - name: bad\n"
        "      from: ['a/*/b']\n      to: ['c/**']\n      reason: r\n", encoding="utf-8")
    assert cli.main(["architecture", "export", "--tool", "import-linter",
                     "--repo", str(repo)]) == 2
    err = capsys.readouterr().err
    assert "'bad'" in err and "'a/*/b'" in err
