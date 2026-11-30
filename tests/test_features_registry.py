"""Feature reach registry: schema, completeness in both directions, mutations (#335)."""

from __future__ import annotations

import argparse
import dataclasses
import subprocess
import sys
from pathlib import Path

import pytest

from agentic_pipeline import feature_surfaces as surfaces
from agentic_pipeline import features
from agentic_pipeline.features import REGISTRY, Feature, validate

REPO = Path(__file__).resolve().parents[1]
GUARD_NOTE ="guard ids are enumerated in PR 2 of #335 (RULE_IDS in plugins/pipeline-guard)"


def _entry(**over) -> Feature:
    base = dict(id="cli:demo", kind="cli", reach="default", purpose="demo")
    base.update(over)
    return Feature(**base)


def _problems(entries) -> str:
    return "\n".join(validate(tuple(entries)))


def _gaps(kind: str, registry=None) -> tuple[set[str], set[str]]:
    reg = REGISTRY if registry is None else registry
    have = {f.id for f in reg if f.kind == kind}
    real = surfaces.skill_ids(REPO) if kind == "skill" else surfaces.ENUMERATORS[kind]()
    return real - have, have - real


def _assert_complete(kind: str, registry=None) -> None:
    missing, stale = _gaps(kind, registry)
    msgs = []
    if missing:
        msgs.append(f"{kind} surfaces with no entry in src/agentic_pipeline/features.py: "
                    f"{sorted(missing)}; add one line to REGISTRY per id")
    if stale:
        msgs.append(f"entries in src/agentic_pipeline/features.py with no {kind} surface: "
                    f"{sorted(stale)}; remove them or restore the feature")
    assert not msgs, "\n".join(msgs)


# ---- schema ----------------------------------------------------------------

def test_shipped_registry_is_valid():
    assert validate() == []


def test_registry_is_sorted_and_unique():
    ids = [f.id for f in REGISTRY]
    assert ids == sorted(ids)
    assert len(ids) == len(set(ids))


def test_ids_are_name_neutral():
    assert not [f.id for f in REGISTRY if "hermes" in f.id.lower() or "apipe" in f.id.lower()]


@pytest.mark.parametrize("bad", ["cli:hermes-thing", "cli:APipe-thing"])
def test_name_bearing_id_is_rejected(bad):
    assert "name-neutral" in _problems([_entry(id=bad)])


def test_unsorted_and_duplicate_ids_are_rejected():
    a, b = _entry(id="cli:a"), _entry(id="cli:b")
    assert "not sorted" in _problems([b, a])
    assert "duplicate id" in _problems([a, a])


def test_opt_in_requires_flag_and_reason():
    text = _problems([_entry(reach="opt-in")])
    assert "requires flag" in text and "requires a reason" in text
    assert _problems([_entry(reach="opt-in", flag="--x", reason="why")]) == ""


@pytest.mark.parametrize("reach", ["checkout-only", "hermes-only", "internal"])
def test_non_default_reach_requires_reason(reach):
    assert "requires a reason" in _problems([_entry(reach=reach)])
    assert _problems([_entry(reach=reach, reason="because")]) == ""


def test_flag_only_with_opt_in():
    assert "only valid with reach 'opt-in'" in _problems([_entry(flag="--x")])


def test_unknown_reach_kind_and_prefix_mismatch_are_rejected():
    assert "unknown reach" in _problems([_entry(reach="everywhere")])
    assert "unknown kind" in _problems([_entry(kind="module")])
    assert "id must be" in _problems([_entry(id="gate:demo")])


def test_known_gap_must_be_an_issue_reference():
    assert "known_gap" in _problems([_entry(known_gap="later")])
    assert _problems([_entry(known_gap="#335")]) == ""


def test_empty_purpose_is_rejected():
    assert "purpose is empty" in _problems([_entry(purpose=" ")])


# ---- completeness, both directions ------------------------------------------

@pytest.mark.parametrize("kind", ["cli", "mcp", "mcp-dev", "gate", "hook", "role", "skill"])
def test_registry_matches_surface(kind):
    if kind == "skill" and not surfaces.skills_dir(REPO).is_dir():
        pytest.skip("skills/ exists only in a checkout")
    _assert_complete(kind)


def test_guard_surface_is_deferred():
    pytest.skip(GUARD_NOTE)


def test_every_kind_has_an_enumerator():
    assert set(surfaces.ENUMERATORS) == set(features.KINDS)


def test_cli_enumerator_sees_hand_dispatched_commands():
    ids = surfaces.cli_ids()
    for expected in ("cli:refactor", "cli:controller", "cli:run-trace note", "cli:agent init",
                     "cli:install claude", "cli:opencode config", "cli:board",
                     "cli:graph view", "cli:decisions check", "cli:ci-wait observe"):
        assert expected in ids


# ---- mutations: the completeness test must fail ------------------------------

def test_new_argparse_subcommand_fails_completeness(monkeypatch):
    real = argparse.ArgumentParser.add_subparsers

    def patched(self, *a, **kw):
        action = real(self, *a, **kw)
        if kw.get("dest") == "command":
            action.add_parser("zz-fake-command", help="fake")
        return action

    monkeypatch.setattr(argparse.ArgumentParser, "add_subparsers", patched)
    with pytest.raises(AssertionError) as exc:
        _assert_complete("cli")
    assert "cli:zz-fake-command" in str(exc.value)
    assert "features.py" in str(exc.value)


def test_removed_entry_fails_completeness():
    victim = "gate:secrets"
    reg = tuple(f for f in REGISTRY if f.id != victim)
    with pytest.raises(AssertionError) as exc:
        _assert_complete("gate", reg)
    assert victim in str(exc.value) and "features.py" in str(exc.value)


def test_entry_for_nonexistent_tool_fails_completeness():
    ghost = _entry(id="mcp-dev:ghost_tool", kind="mcp-dev")
    reg = tuple(sorted((*REGISTRY, ghost), key=lambda f: f.id))
    with pytest.raises(AssertionError) as exc:
        _assert_complete("mcp-dev", reg)
    assert "mcp-dev:ghost_tool" in str(exc.value) and "no mcp-dev surface" in str(exc.value)


def test_new_surface_via_monkeypatch_fails_completeness(monkeypatch):
    monkeypatch.setattr(surfaces, "role_ids", lambda: {"role:zz-new"} | {
        f.id for f in REGISTRY if f.kind == "role"})
    monkeypatch.setitem(surfaces.ENUMERATORS, "role", surfaces.role_ids)
    with pytest.raises(AssertionError, match="role:zz-new"):
        _assert_complete("role")


def test_non_default_reach_without_reason_fails_validation():
    victim = next(f for f in REGISTRY if f.reach == "hermes-only")
    mutated = tuple(dataclasses.replace(f, reason="") if f.id == victim.id else f
                    for f in REGISTRY)
    assert "requires a reason" in _problems(mutated)


# ---- cost --------------------------------------------------------------------

def test_importing_the_registry_is_cheap():
    code = ("import sys, time; t = time.perf_counter(); "
            "import agentic_pipeline.features as f; "
            "import agentic_pipeline.feature_surfaces; "
            "print(time.perf_counter() - t, 'yaml' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    seconds, yaml_loaded = out.stdout.split()
    assert float(seconds) < 1.0
    assert yaml_loaded == "False"
