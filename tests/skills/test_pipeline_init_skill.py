"""Contract tests for the pipeline-init skill (#417).

The skill names settings keys and values; these tests tie every one of them to
`conventions_schema`, so the skill cannot drift from the schema.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from agentic_pipeline.cli import main
from agentic_pipeline.conventions_schema import (
    _ALL_ALLOWED,
    schema_allowed,
    schema_default,
)

ROOT = Path(__file__).resolve().parents[2]
SKILL_DIR = ROOT / "skills" / "pipeline-init"
SKILL = SKILL_DIR / "SKILL.md"
REFERENCES = ("ui.md", "bdd.md", "graph.md", "design.md", "architecture.md")
ALL_FILES = [SKILL, *(SKILL_DIR / "references" / r for r in REFERENCES)]

INSTALL = re.compile(r"npm install|pnpm add|yarn add|uv add|pip install|dotnet add")
# `key`: `v1`, `v2`, or `v3`   (a values list)
VALUE_LIST = re.compile(r"(?<![.\w])`([a-z0-9_]+)`: ((?:`[^`]+`(?:,?\s+or\s+|,\s*)?)+)")
# `key=value`
KEY_EQ_VALUE = re.compile(r"`([a-z0-9_]+)=([^`]+)`")
# `key`: `v1`, `v2`. Default `v1`
DEFAULT = re.compile(r"`([a-z0-9_]+)`: [^.]*\.\s*Default `([^`]+)`")


def text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def all_text() -> str:
    return "\n".join(text(p) for p in ALL_FILES)


def test_size_limit():
    assert len(text(SKILL).split()) <= 900


def test_references_exist_and_are_named():
    body = text(SKILL)
    for name in REFERENCES:
        assert (SKILL_DIR / "references" / name).is_file(), name
        assert f"references/{name}" in body, name


def test_no_install_command_in_skill_or_agent_template():
    assert not INSTALL.search(text(SKILL))
    graph = text(SKILL_DIR / "references" / "graph.md")
    assert not INSTALL.search(graph)
    assert INSTALL.search(text(SKILL_DIR / "references" / "bdd.md"))


def test_bdd_reference_names_the_three_packages_with_docs():
    bdd = text(SKILL_DIR / "references" / "bdd.md")
    for needle in ("@cucumber/cucumber", "pytest-bdd", "Reqnroll", "https://"):
        assert needle in bdd


def test_ui_and_design_point_elsewhere():
    assert "pick-ui-library" in text(SKILL_DIR / "references" / "ui.md")
    assert "docs/design-workflow.md" in text(SKILL_DIR / "references" / "design.md")


def test_every_named_value_list_matches_the_schema():
    found: dict[str, list[str]] = {}
    for key, raw in VALUE_LIST.findall(all_text()):
        if key not in _ALL_ALLOWED:  # prose such as `facts`: `stacks`, ...
            assert key in {"facts", "settings", "undecided", "gates"}, key
            continue
        values = re.findall(r"`([^`]+)`", raw)
        # the pairs of one list are `v` tokens only, so Default is not in here
        assert values == schema_allowed(key), f"{key}: {values} != {schema_allowed(key)}"
        found[key] = values
    assert set(found) == set(_ALL_ALLOWED), set(_ALL_ALLOWED) - set(found)


def test_key_equals_value_tokens_are_valid():
    pairs = KEY_EQ_VALUE.findall(all_text())
    assert pairs, "the skill names at least one key=value"
    for key, value in pairs:
        assert key in _ALL_ALLOWED, key
        assert value in schema_allowed(key), (key, value)


def test_stated_defaults_match_the_schema():
    pairs = DEFAULT.findall(all_text())
    assert pairs
    for key, value in pairs:
        assert value == schema_default(key), (key, value)


def test_every_schema_key_is_covered():
    body = all_text()
    for key in _ALL_ALLOWED:
        assert f"`{key}`" in body, key


def test_every_schema_key_is_in_the_table_or_the_no_reference_sentence():
    body = text(SKILL)
    table_keys: set[str] = set()
    for line in re.findall(r"^\| ([^|]+) \| `references/[a-z]+\.md` \|$", body, re.M):
        table_keys.update(re.findall(r"`([a-z0-9_]+)`", line))
    sentence = re.search(r"^((?:`[a-z0-9_]+`(?:,| and) ?)+`[a-z0-9_]+` need no reference)", body, re.M)
    assert sentence, "the sentence listing the keys without a reference is missing"
    no_ref = set(re.findall(r"`([a-z0-9_]+)`", sentence.group(1)))
    assert table_keys | no_ref == set(_ALL_ALLOWED), set(_ALL_ALLOWED) - (table_keys | no_ref)


def test_each_key_is_in_the_reference_the_table_names():
    body = text(SKILL)
    table = dict(re.findall(r"^\| ([^|]+) \| `references/([a-z]+\.md)` \|$", body, re.M))
    assert set(table.values()) == set(REFERENCES)
    for keys, ref in table.items():
        ref_text = text(SKILL_DIR / "references" / ref)
        for key in re.findall(r"`([a-z0-9_]+)`", keys):
            assert key in _ALL_ALLOWED
            assert f"`{key}`" in ref_text, (key, ref)


def test_no_timestamps_or_absolute_paths():
    body = all_text()
    assert not re.search(r"\b\d{4}-\d{2}-\d{2}\b", body)
    assert not re.search(r"[A-Za-z]:\\|/home/|/Users/|/tmp/", body)


def test_rendered_for_claude_code():
    assert (ROOT / ".claude" / "skills" / "pipeline-init" / "SKILL.md").is_file()
    for name in REFERENCES:
        assert (ROOT / ".claude" / "skills" / "pipeline-init" / "references" / name).is_file()


def put(root: Path, rel: str, content: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def _python_backend(root: Path) -> None:
    put(root, "pyproject.toml", '[project]\nname = "x"\ndependencies = ["fastapi", "pytest-bdd"]\n')
    put(root, "uv.lock", "")


def _ts_frontend(root: Path) -> None:
    put(root, "package.json", json.dumps(
        {"dependencies": {"react": "19"}, "devDependencies": {"@cucumber/cucumber": "11"}}))
    put(root, "pnpm-lock.yaml", "")


def _fullstack(root: Path) -> None:
    put(root, "web/package.json", json.dumps({"dependencies": {"vue": "3"}}))
    put(root, "api/pyproject.toml", '[project]\nname = "api"\ndependencies = ["flask"]\n')


def _dotnet(root: Path) -> None:
    put(root, "Api/Api.csproj",
        '<Project Sdk="Microsoft.NET.Sdk.Web"><ItemGroup>'
        '<PackageReference Include="Reqnroll" Version="2" /></ItemGroup></Project>')


@pytest.mark.parametrize(
    "build", [_python_backend, _ts_frontend, _fullstack, _dotnet],
    ids=["python-backend", "ts-frontend", "fullstack", "dotnet"],
)
def test_init_twice_is_byte_identical(tmp_path, capsys, build):
    build(tmp_path)

    def snapshot() -> dict[str, bytes]:
        return {
            p.relative_to(tmp_path).as_posix(): p.read_bytes()
            for p in sorted(tmp_path.rglob("*")) if p.is_file()
        }

    assert main(["init", "--repo", str(tmp_path)]) == 0
    first = snapshot()
    assert main(["init", "--repo", str(tmp_path)]) == 0
    capsys.readouterr()
    assert snapshot() == first
    assert ".apipe/pipeline.yaml.proposed" in first
