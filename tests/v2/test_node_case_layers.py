"""A `module::test` case runs in every layer its coverage rows name; approval and binding agree (#682)."""
from __future__ import annotations

import pytest

from agentic_pipeline import testing_contracts as tc
from agentic_pipeline.testing_contracts import ContractError

NODE = "tests.test_belt_claude::test_x"
SLUG = "note-is-saved;tenant-isolated"


def _contract(rows, case_ids):
    return {
        "invariants": [],
        "coverage": [{"requirement_id": "REQ-1", "case_ids": ids, "layer": layer} for layer, ids in rows],
        "milestones": [{"id": "M1", "surfaces": ["domain"], "risk": "high", "case_ids": case_ids}],
    }


def _strategy(*layers):
    return {"checks": [{"layer": layer, "command_argv": tc.default_layer_argv(layer), "case_ids": []}
                       for layer in layers]}


@pytest.fixture
def worktree(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_belt_claude.py").write_text("def test_x(): pass\n", encoding="utf-8")
    return tmp_path


def test_node_declared_in_security_and_unit_has_no_gap_and_binds_to_both(worktree):
    contract = _contract([("unit", [NODE]), ("security", [NODE])], [NODE])
    assert tc.layer_gaps(contract) == []
    bound = tc.bind_milestone_cases(_strategy("unit", "security"), [NODE], worktree, tc.case_layer_sets(contract))
    for check in bound["checks"]:
        assert check["case_ids"] == [NODE]
        assert "tests/test_belt_claude.py::test_x" in check["command_argv"]


def test_node_without_coverage_row_is_unit_only_and_both_refuse_security(worktree):
    contract = _contract([], [NODE])
    gaps = tc.layer_gaps(contract)
    assert [(m, layer) for m, layer, _ in gaps] == [("M1", "security")]
    with pytest.raises(ContractError) as err:
        tc.bind_milestone_cases(_strategy("unit", "security"), [NODE], worktree, tc.case_layer_sets(contract))
    assert err.value.code == "layer_without_cases"
    bound = tc.bind_milestone_cases(_strategy("unit"), [NODE], worktree, {})
    assert bound["checks"][0]["case_ids"] == [NODE]


def test_node_whose_declared_layer_has_no_check_is_unmappable(worktree):
    with pytest.raises(ContractError) as err:
        tc.bind_milestone_cases(_strategy("unit"), [NODE], worktree, {NODE: ["security"]})
    assert err.value.code == "UNMAPPABLE_CASE"


def test_check_with_node_and_slug_runs_one_argv_with_both(worktree):
    bound = tc.bind_milestone_cases(_strategy("unit"), [NODE, SLUG], worktree, {SLUG: ["unit"]})
    argv = bound["checks"][0]["command_argv"]
    assert argv.count("pytest") == 1
    assert ["--case", "tests/test_belt_claude.py::test_x"] == argv[argv.index("--case"):argv.index("--case") + 2]
    assert argv[-2:] == ["--case", SLUG]
