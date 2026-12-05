"""The manifest `architecture:` section (#601): schema errors, project-only rule,
`enforced_by: contract:<name>` and the doctor warning."""

from __future__ import annotations

import pytest

from agentic_pipeline import enforcers, extensions
from agentic_pipeline.manifest import ManifestError, load_validate


def manifest(repo, body: str):
    p = repo / ".apipe" / "pipeline.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("version: 1\n" + body, encoding="utf-8")
    return p


def errors(repo, body: str) -> list[str]:
    with pytest.raises(ManifestError) as ei:
        load_validate(manifest(repo, body))
    return ei.value.errors


def test_valid_section_is_parsed(tmp_path):
    spec = load_validate(manifest(tmp_path, """
architecture:
  layers:
    - {name: ui, paths: ["ui/**"]}
    - {name: core, paths: ["core/**"]}
  forbidden:
    - {name: no-io, from: ["core/**"], to: ["ui/**"], reason: core is pure}
  independent:
    - {name: apart, groups: [["a/**"], ["b/**"]], reason: separate}
""")).architecture
    assert [layer.name for layer in spec.layers] == ["ui", "core"]
    assert spec.forbidden[0].from_ == ("core/**",)
    assert spec.independent[0].groups == (("a/**",), ("b/**",))
    assert spec.names() == ("ui", "core", "no-io", "apart")


def test_unknown_key_names_its_path(tmp_path):
    errs = errors(tmp_path, "architecture:\n  layers:\n    - {name: a, paths: [x], color: red}\n")
    assert "architecture.layers[0].color: unknown key (allowed: name, paths)" in errs
    errs = errors(tmp_path, "architecture:\n  rules: []\n")
    assert any(e.startswith("architecture.rules: unknown key") for e in errs)


def test_duplicate_name_across_entries(tmp_path):
    errs = errors(tmp_path, """
architecture:
  layers:
    - {name: core, paths: ["core/**"]}
  forbidden:
    - {name: core, from: ["a/**"], to: ["b/**"], reason: r}
""")
    assert any(e.startswith("architecture.forbidden[0].name: duplicate name 'core'") for e in errs)


def test_layer_listed_twice(tmp_path):
    errs = errors(tmp_path, """
architecture:
  layers:
    - {name: ui, paths: ["ui/**"]}
    - {name: core, paths: ["core/**"]}
    - {name: ui, paths: ["other/**"]}
""")
    assert "architecture.layers[2].name: layer 'ui' is listed twice (also architecture.layers[0])" in errs


def test_a_glob_in_two_layers_is_refused(tmp_path):
    errs = errors(tmp_path, """
architecture:
  layers:
    - {name: ui, paths: ["x/**"]}
    - {name: core, paths: ["x/**"]}
""")
    assert any("architecture.layers[1].paths" in e and "already in layer 'ui'" in e for e in errs)


@pytest.mark.parametrize("body,needle", [
    ("architecture:\n  layers: []\n", "architecture.layers: must not be empty"),
    ("architecture: {}\n", "architecture: must declare at least one of"),
    ("architecture:\n  layers:\n    - {name: a, paths: []}\n",
     "architecture.layers[0].paths: must not be empty"),
    ("architecture:\n  independent:\n    - {name: a, groups: [[x]], reason: r}\n",
     "architecture.independent[0].groups: needs at least two groups"),
    ("architecture:\n  forbidden:\n    - {name: a, from: [x], to: [y]}\n",
     "architecture.forbidden[0].reason: required"),
    ("architecture:\n  forbidden:\n    - {name: a, from: ['../x'], to: [y], reason: r}\n",
     "must not contain '..'"),
])
def test_empty_and_malformed_values(tmp_path, body, needle):
    assert any(needle in e for e in errors(tmp_path, body))


def test_a_glob_matching_nothing_is_found_not_a_parse_error(tmp_path):
    from agentic_pipeline.archgate import unmatched_globs

    spec = load_validate(manifest(tmp_path, """
architecture:
  forbidden:
    - {name: no-x, from: ["a/**"], to: ["gone/**"], reason: r}
""")).architecture
    assert unmatched_globs(spec, ["a/x.py"]) == [("architecture.forbidden[0].to[0]", "gone/**")]
    assert unmatched_globs(spec, ["a/x.py", "gone/y.py"]) == []


def test_doctor_warns_about_a_glob_matching_nothing(tmp_path):
    import subprocess

    from agentic_pipeline.install_claude import _architecture_warnings

    manifest(tmp_path, """
architecture:
  forbidden:
    - {name: no-x, from: ["a/**"], to: ["gone/**"], reason: r}
""")
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.py").write_text("")
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    warnings = _architecture_warnings(tmp_path)
    assert warnings == [
        "warning: .apipe/pipeline.yaml: architecture.forbidden[0].to[0]: "
        "glob 'gone/**' matches no tracked file"
    ]


# --- project-only and tighten-only ----------------------------------------------------


def test_an_extension_cannot_carry_an_architecture_section(tmp_path):
    ext = tmp_path / ".apipe" / "extensions" / "mine"
    ext.mkdir(parents=True)
    (ext / "extension.yaml").write_text(
        "api_version: 1\nname: mine\narchitecture:\n  layers: []\n", encoding="utf-8")
    manifest(tmp_path, "extensions:\n  - {path: .apipe/extensions/mine}\n")
    with pytest.raises(extensions.ExtensionError) as ei:
        extensions.load(tmp_path)
    assert any("extension.yaml has unknown key 'architecture'" in e for e in ei.value.errors)


def test_a_custom_gate_cannot_take_the_architecture_name(tmp_path):
    manifest(tmp_path, "gates:\n  custom:\n    architecture: {cmd: 'true'}\n")
    with pytest.raises(extensions.ExtensionError) as ei:
        extensions.load(tmp_path)
    assert any("'architecture' is a built-in gate name and cannot be reused" in e
               for e in ei.value.errors)


def test_the_section_is_a_known_top_level_key_for_ext_validate(tmp_path):
    manifest(tmp_path, "architecture:\n  layers:\n    - {name: a, paths: [x]}\n")
    ext = extensions.load(tmp_path)
    assert ext.manifest.architecture is not None


# --- enforced_by: contract:<name> -----------------------------------------------------


def test_enforced_by_accepts_a_manifest_contract(tmp_path):
    manifest(tmp_path, """
architecture:
  layers:
    - {name: core, paths: ["core/**"]}
  forbidden:
    - {name: no-ui-in-core, from: ["core/**"], to: ["ui/**"], reason: r}
""")
    known = enforcers.Known(tmp_path, frozenset(), frozenset(), frozenset())
    assert enforcers.check_enforcer("contract:no-ui-in-core", known) is None
    assert enforcers.check_enforcer("contract:core", known) is None
    why = enforcers.check_enforcer("contract:missing", known)
    assert why and "no such contract" in why and ".apipe/pipeline.yaml" in why
