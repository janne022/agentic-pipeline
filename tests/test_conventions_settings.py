"""conventions: per-repo pipeline settings (#416).

One test per key (valid value loads and is declared; unknown value is an
error naming the allowed values), the YAML on/off trap, "not declared"
honesty in `apipe conventions`, partial blocks and `to_dict()`.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agentic_pipeline.conventions import build_report, format_report
from agentic_pipeline.conventions_schema import (
    _SETTINGS_ALLOWED,
    GRAPH_LANGUAGES,
    SETTINGS_DEFAULTS,
)
from agentic_pipeline.manifest import (
    CANONICAL_GENERIC,
    GATE_KEYS,
    ManifestError,
    load_validate,
)
from agentic_pipeline.repo_graph.extract import PARSER_LANGUAGES

ON_OFF_KEYS = ("design_workflow", "bdd", "graph_at_init", "service_agent_files")
LIST_KEY = "graph_languages"
ENUM_KEYS = [k for k in SETTINGS_DEFAULTS if k not in ON_OFF_KEYS and k != LIST_KEY]


def write_manifest(tmp_path: Path, block: str) -> Path:
    p = tmp_path / ".apipe" / "pipeline.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("version: 1\nconventions:\n" + block, encoding="utf-8")
    return p


def test_graph_languages_match_the_extractor():
    assert set(GRAPH_LANGUAGES) == set(PARSER_LANGUAGES)


def test_eleven_new_keys():
    assert set(SETTINGS_DEFAULTS) == set(_SETTINGS_ALLOWED)
    assert len(SETTINGS_DEFAULTS) == 11


@pytest.mark.parametrize("key", ENUM_KEYS)
def test_enum_key_valid_and_unknown(tmp_path, key):
    for value in _SETTINGS_ALLOWED[key]:
        m = load_validate(write_manifest(tmp_path, f"  {key}: {value}\n"))
        assert getattr(m.conventions, key) == value
        assert m.conventions.is_declared(key)
    with pytest.raises(ManifestError) as ei:
        load_validate(write_manifest(tmp_path, f"  {key}: nonsense\n"))
    msg = "; ".join(ei.value.errors)
    assert key in msg
    for allowed in _SETTINGS_ALLOWED[key]:
        assert allowed in msg


@pytest.mark.parametrize("key", ON_OFF_KEYS)
@pytest.mark.parametrize(
    "text,expected",
    [("on", "on"), ("off", "off"), ("true", "on"), ("false", "off"),
     ('"on"', "on"), ('"off"', "off")],
)
def test_on_off_key_accepts_yaml_spellings(tmp_path, key, text, expected):
    m = load_validate(write_manifest(tmp_path, f"  {key}: {text}\n"))
    assert getattr(m.conventions, key) == expected
    assert m.conventions.is_declared(key)


@pytest.mark.parametrize("key", ON_OFF_KEYS)
def test_on_off_key_unknown_value(tmp_path, key):
    with pytest.raises(ManifestError) as ei:
        load_validate(write_manifest(tmp_path, f"  {key}: maybe\n"))
    msg = "; ".join(ei.value.errors)
    assert key in msg and "on" in msg and "off" in msg


@pytest.mark.parametrize("key", ENUM_KEYS)
def test_boolean_for_non_on_off_key_is_error(tmp_path, key):
    with pytest.raises(ManifestError):
        load_validate(write_manifest(tmp_path, f"  {key}: true\n"))


def test_boolean_for_older_keys_still_error(tmp_path):
    with pytest.raises(ManifestError):
        load_validate(write_manifest(tmp_path, "  python_env: off\n"))


def test_graph_languages_valid(tmp_path):
    m = load_validate(write_manifest(tmp_path, "  graph_languages: [python, tsx]\n"))
    assert m.conventions.graph_languages == ["python", "tsx"]
    assert m.conventions.is_declared("graph_languages")
    m = load_validate(write_manifest(tmp_path, "  graph_languages: auto\n"))
    assert m.conventions.graph_languages == "auto"
    assert m.conventions.is_declared("graph_languages")


@pytest.mark.parametrize(
    "value",
    ["[]", "[python, python]", "[ruby]", "ruby", "[auto]", "[true]", "true"],
)
def test_graph_languages_invalid(tmp_path, value):
    with pytest.raises(ManifestError) as ei:
        load_validate(write_manifest(tmp_path, f"  graph_languages: {value}\n"))
    msg = "; ".join(ei.value.errors)
    assert LIST_KEY in msg
    for allowed in _SETTINGS_ALLOWED[LIST_KEY]:
        assert allowed in msg


def test_unquoted_on_off_in_real_yaml_text(tmp_path):
    m = load_validate(
        write_manifest(
            tmp_path,
            "  design_workflow: on\n  bdd: off\n  service_agent_files: on\n",
        )
    )
    assert m.conventions.design_workflow == "on"
    assert m.conventions.bdd == "off"
    assert m.conventions.service_agent_files == "on"


def test_partial_block_declares_only_its_keys(tmp_path):
    m = load_validate(write_manifest(tmp_path, "  bdd: off\n  repo_kind: cli\n"))
    c = m.conventions
    assert c.is_declared("bdd") and c.is_declared("repo_kind")
    for key in SETTINGS_DEFAULTS:
        if key not in ("bdd", "repo_kind"):
            assert not c.is_declared(key)
            assert getattr(c, key) == SETTINGS_DEFAULTS[key]
    assert not c.is_declared("python_env")


def test_to_dict_has_every_key(tmp_path):
    d = load_validate(tmp_path / ".apipe" / "pipeline.yaml").conventions.to_dict()
    assert set(d) == {
        "js_package_manager", "python_env", "multi_project_orchestrator",
        *SETTINGS_DEFAULTS,
    }
    for key, default in SETTINGS_DEFAULTS.items():
        assert d[key] == default


def test_absent_keys_print_not_declared(tmp_path):
    m = load_validate(write_manifest(tmp_path, "  bdd: off\n  repo_kind: auto\n"))
    lines = format_report(build_report(tmp_path, m))
    assert "bdd: off" in lines
    assert "repo_kind: auto (not detected)" in lines
    for key in SETTINGS_DEFAULTS:
        if key not in ("bdd", "repo_kind"):
            assert f"{key}: not declared" in lines


def test_graph_languages_listed_in_report(tmp_path):
    m = load_validate(write_manifest(tmp_path, "  graph_languages: [python, tsx]\n"))
    assert "graph_languages: python, tsx" in format_report(build_report(tmp_path, m))


def test_settings_enter_no_gate_list():
    for key in SETTINGS_DEFAULTS:
        assert key not in GATE_KEYS
        assert key not in CANONICAL_GENERIC
