"""RULE_IDS must list every rule id the pipeline-guard plugin can emit (#335)."""

from __future__ import annotations

import importlib.util
import re
import sys
import types
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parents[1] / "plugins" / "pipeline-guard"


def _load_plugin():
    name = "hermes_plugins.pipeline_guard_rule_ids_under_test"
    if "hermes_plugins" not in sys.modules:
        package = types.ModuleType("hermes_plugins")
        package.__path__ = []
        sys.modules["hermes_plugins"] = package
    spec = importlib.util.spec_from_file_location(
        name, PLUGIN_DIR / "__init__.py", submodule_search_locations=[str(PLUGIN_DIR)])
    module = importlib.util.module_from_spec(spec)
    module.__package__ = name
    module.__path__ = [str(PLUGIN_DIR)]
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _ids_in_source() -> set[str]:
    source = (PLUGIN_DIR / "__init__.py").read_text(encoding="utf-8")
    # Every rule id is assigned to a module-level _RULE_* constant.
    return set(re.findall(r'^_RULE_\w+\s*=\s*"(G-[A-Za-z0-9]+)"', source, re.M))


def test_rule_ids_match_emitted_ids():
    found = _ids_in_source()
    assert found, "scan pattern found no rule ids"
    assert set(_load_plugin().RULE_IDS) == found


def test_rule_ids_sorted_and_unique():
    ids = _load_plugin().RULE_IDS
    assert isinstance(ids, tuple)
    assert list(ids) == sorted(set(ids))


def test_no_rule_id_literal_outside_constants():
    """A rule id written inline in a message would escape the scan above."""
    source = (PLUGIN_DIR / "__init__.py").read_text(encoding="utf-8")
    # Ignore the RULE_IDS tuple itself, whose literals are the registry.
    without_registry = re.sub(r"RULE_IDS: tuple\[str, \.\.\.\] = \(.*?\n\)", "", source, flags=re.S)
    literals = re.findall(r'["\'](G-[A-Z][A-Za-z0-9]*)["\']', without_registry)
    assert len(literals) == len(_ids_in_source())
