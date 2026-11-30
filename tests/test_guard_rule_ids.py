"""RULE_IDS must list every rule id the pipeline-guard plugin can emit (#335)."""

from __future__ import annotations

import importlib.util
import re
import sys
import types
from pathlib import Path

PLUGIN_SRC = Path(__file__).resolve().parents[1] / "src" / "agentic_pipeline" / "guard_plugin.py"


def _load_plugin():
    from agentic_pipeline import guard_plugin

    return guard_plugin


def _ids_in_source() -> set[str]:
    source = PLUGIN_SRC.read_text(encoding="utf-8")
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
    source = PLUGIN_SRC.read_text(encoding="utf-8")
    # Ignore the RULE_IDS tuple itself, whose literals are the registry.
    without_registry = re.sub(r"RULE_IDS: tuple\[str, \.\.\.\] = \(.*?\n\)", "", source, flags=re.S)
    literals = re.findall(r'["\'](G-[A-Z][A-Za-z0-9]*)["\']', without_registry)
    assert len(literals) == len(_ids_in_source())
