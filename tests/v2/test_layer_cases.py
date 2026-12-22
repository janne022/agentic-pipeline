"""A demanded verification layer runs the contract's own cases; a layer with none is refused at approval (#676).

Everything goes through the real Controller (approve_contract), the real resolve_strategy and the real
ClaudeVerifier.plan, with a contract shaped like live run 2: one domain milestone, no `risk` field (so high),
coverage only in unit.
"""
from __future__ import annotations

import copy
import json
import shutil
from pathlib import Path

import pytest

from agentic_pipeline import belt_claude, spec_lint, testing_contracts
from agentic_pipeline.testing_contracts import DB_CASE, HARNESS_CASE
from test_controller import TEST_REPO, _controller, _init_git_repo

pytestmark = pytest.mark.real_layer_cases  # these tests are about the layer rule itself
ROOT = Path(__file__).resolve().parents[2]
CASE, SEC_CASE = "note-is-saved", "note-is-saved;tenant-isolated"


def run2_contract() -> dict:
    return {
        "id": "run-2", "version": 1, "schema_version": 2, "contract_sha256": "0" * 64,
        "invariants": [{"id": "INV-1", "statement": "A note keeps its text.", "verification": "review",
                        "milestone_ids": ["M1"], "case_ids": [CASE]}],
        "requirements": [{"id": "REQ-1", "description": "A note is saved and read back.",
                          "assurance": [{"kind": "scenario", "reference": CASE}]}],
        "coverage": [{"requirement_id": "REQ-1", "case_ids": [CASE], "layer": "unit"}],
        "milestones": [{"id": "M1", "depends_on": [], "requirements": ["REQ-1"], "case_ids": [CASE],
                        "surfaces": ["domain"], "architecture": "library",
                        "visible_behavior": False}],
    }


def with_security_case() -> dict:
    c = run2_contract()
    c["coverage"].append({"requirement_id": "REQ-1", "case_ids": [SEC_CASE], "layer": "security"})
    c["milestones"][0]["case_ids"].append(SEC_CASE)
    return c


def low_risk() -> dict:
    c = run2_contract()
    c["milestones"][0]["risk"] = "low"
    del c["invariants"]
    return c


def _approve(tmp_path, contract):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    base = _init_git_repo(repo)
    ctrl = ctrl_mod.Controller(tmp_path / "c.db")
    state = ctrl.create_feature("feat-a", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=base, idempotency_key="create")
    ctrl.approve_contract("feat-a", contract=contract, approver="planner",
                          expected_revision=state["revision"], idempotency_key="approve")
    return ctrl, repo


def _plan(ctrl, repo):
    """What the belt does for a dispatch: resolve the strategy with the milestone's invariants, then plan."""
    feature = ctrl.get_feature("feat-a")
    m = feature["milestones"]["M1"]
    invariants = [i for i in feature["contract"].get("invariants", []) if m["id"] in i.get("milestone_ids", [])]
    shutil.copytree(ROOT / "skills", repo / "skills", dirs_exist_ok=True)
    strategy, _ = testing_contracts.resolve_strategy(repo, m["id"], m["surfaces"], m["risk"], m["architecture"],
                                                     m["visible_behavior"], invariants=invariants)
    return strategy, belt_claude.ClaudeVerifier(repo).plan(feature, m, strategy)


def test_run2_shape_is_refused_at_approval_naming_security_and_risk_high(tmp_path):
    with pytest.raises(_controller().ControllerError) as refused:
        _approve(tmp_path, run2_contract())
    assert refused.value.code == "layer_without_cases"
    msg = str(refused.value)
    assert "M1" in msg and "security" in msg and "risk high" in msg and "risk/surfaces" in msg


def test_a_demanded_layer_with_only_a_case_in_another_layer_is_refused(tmp_path):
    c = run2_contract()
    c["milestones"][0]["surfaces"] = ["api"]
    c["milestones"][0]["failure_case_ids"] = [CASE]
    c["coverage"].append({"requirement_id": "REQ-1", "case_ids": [SEC_CASE], "layer": "security"})
    c["milestones"][0]["case_ids"].append(SEC_CASE)
    with pytest.raises(_controller().ControllerError) as refused:
        _approve(tmp_path, c)
    assert refused.value.code == "layer_without_cases" and "integration" in str(refused.value) and "surface api" in str(refused.value)


def test_with_a_security_case_the_contract_approves_and_security_runs_it_not_db_case(tmp_path):
    ctrl, repo = _approve(tmp_path, with_security_case())
    strategy, plan = _plan(ctrl, repo)
    assert {c["layer"] for c in strategy["checks"]} == {"unit", "security"}
    security, unit = json.loads(plan["command_argv"][3])
    assert ["--case", SEC_CASE] == security[-2:] and "apipe_cases" in security
    assert ["--case", CASE] == unit[-2:]
    assert DB_CASE not in plan["command_argv"][3] and HARNESS_CASE not in plan["command_argv"][3]
    assert "acceptance_executor" not in plan["command_argv"][3]
    assert plan["case_ids"] == [CASE, SEC_CASE]


def test_low_risk_approves_and_runs_only_unit_with_the_contracts_cases(tmp_path):
    ctrl, repo = _approve(tmp_path, low_risk())
    strategy, plan = _plan(ctrl, repo)
    assert [c["layer"] for c in strategy["checks"]] == ["unit"]
    assert plan["layer"] == "unit" and plan["case_ids"] == [CASE]
    assert plan["command_argv"][-2:] == ["--case", CASE] and "acceptance_executor" not in plan["command_argv"]


def test_a_stored_contract_with_an_unbound_layer_is_refused_not_run_with_a_default_case(tmp_path):
    ctrl, repo = _approve(tmp_path, with_security_case())
    strategy, _ = _plan(ctrl, repo)
    feature = copy.deepcopy(ctrl.get_feature("feat-a"))
    feature["contract"]["coverage"] = [r for r in feature["contract"]["coverage"] if r["layer"] != "security"]
    with pytest.raises(testing_contracts.ContractError) as refused:
        belt_claude.ClaudeVerifier(repo).plan(feature, feature["milestones"]["M1"], strategy)
    assert refused.value.code in {"layer_without_cases", "UNMAPPABLE_CASE"}


def test_spec_lint_reports_the_missing_layer_for_the_run2_shape():
    findings = [f for f in spec_lint.lint(run2_contract()) if f["rule"] == "layer-without-cases"]
    assert len(findings) == 1 and "security" in findings[0]["message"] and "risk high" in findings[0]["message"]
    assert not [f for f in spec_lint.lint(with_security_case()) if f["rule"] == "layer-without-cases"]
    assert not [f for f in spec_lint.lint(low_risk()) if f["rule"] == "layer-without-cases"]


def _own_contracts():
    import yaml
    return {p.name: yaml.safe_load(p.read_text(encoding="utf-8")) for p in sorted((ROOT / "contracts").glob("*.yaml"))}


def test_pipeline_v2_p5_contract_approves_through_the_real_controller(tmp_path):
    # P5 approves on main; p1-p4 and p6 are refused there for schema_version / ASVS reasons, not layers.
    # The file states the frozen delivery.feature digest, not its own hash; approval computes the real one (#674).
    contract = {**_own_contracts()["pipeline-v2-p5.yaml"], "contract_sha256": "0" * 64}
    ctrl, _repo = _approve(tmp_path, contract)
    assert "P5" in ctrl.get_feature("feat-a")["milestones"]


def test_the_pipelines_own_contract_still_resolves_to_db_case_when_its_coverage_lists_it():
    import yaml
    raw = yaml.safe_load((ROOT / "contracts" / "pipeline-v2-p1.yaml").read_text(encoding="utf-8"))
    testing_contracts.validate_contract("feature", raw)
    assert any(DB_CASE in row["case_ids"] and row["layer"] in {"integration", "security"} for row in raw["coverage"])
    strategy, _ = testing_contracts.resolve_strategy(ROOT, "P1", ["db", "ui", "bdd"], "high", "served-postgresql", True)
    assert any(DB_CASE in c["case_ids"] for c in strategy["checks"] if c["layer"] in {"integration", "security"})
    layer = next(row["layer"] for row in raw["coverage"] if DB_CASE in row["case_ids"])
    bound = testing_contracts.bind_milestone_cases(
        {"checks": [dict(c) for c in strategy["checks"] if c["layer"] == layer]}, [DB_CASE], ROOT,
        testing_contracts.case_layers(raw))
    assert bound["checks"][0]["command_argv"][-2:] == ["--case", DB_CASE]


# --- #716: the controller passes the manifest's bdd_runner; a case-less runner check is refused ---

BDD_CASE = "note-is-described"


def _bdd_contract() -> dict:
    c = low_risk()
    c["milestones"][0]["surfaces"] = ["domain", "bdd"]
    c["coverage"].append({"requirement_id": "REQ-1", "case_ids": [BDD_CASE], "layer": "bdd-acceptance"})
    c["milestones"][0]["case_ids"].append(BDD_CASE)
    return c


def _bdd_checks_argv(tmp_path, manifest: str | None, worktree_manifest: str | None = None):
    root = tmp_path / "root"
    (root / ".apipe").mkdir(parents=True)
    shutil.copytree(ROOT / "skills", root / "skills")
    if manifest is not None:
        (root / ".apipe" / "pipeline.yaml").write_text(manifest, encoding="utf-8")
    repo = tmp_path / "repo"
    if worktree_manifest is not None:
        (repo / ".apipe").mkdir(parents=True)
        (repo / ".apipe" / "pipeline.yaml").write_text(worktree_manifest, encoding="utf-8")
    base = _init_git_repo(repo)
    ctrl = _controller().Controller(tmp_path / "c.db", root=root)
    state = ctrl.create_feature("feat-a", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                                base_sha=base, idempotency_key="create")
    ctrl.approve_contract("feat-a", contract=_bdd_contract(), approver="planner",
                          expected_revision=state["revision"], idempotency_key="approve")
    package = ctrl.build_session_package("feat-a", "M1")
    return {c["layer"]: c["command_argv"] for c in package["strategy"]["checks"]}["bdd-acceptance"]


@pytest.mark.parametrize("runner", sorted(testing_contracts.BDD_RUNNER_ARGV))
def test_controller_passes_the_manifest_bdd_runner_into_the_bdd_check(tmp_path, runner):
    argv = _bdd_checks_argv(tmp_path, f"version: 1\nconventions:\n  bdd_runner: {runner}\n")
    assert argv == testing_contracts.BDD_RUNNER_ARGV[runner]


@pytest.mark.parametrize("manifest", [None, "version: 1\n", ": : not yaml ["])
def test_no_or_unreadable_manifest_runner_keeps_the_default_bdd_argv(tmp_path, manifest):
    assert _bdd_checks_argv(tmp_path, manifest) == testing_contracts.default_layer_argv("bdd-acceptance")


@pytest.mark.parametrize("root_manifest", [None, "version: 1\n", "version: 1\nconventions:\n  bdd_runner: auto\n"])
def test_the_bdd_runner_is_read_from_the_controller_root_never_the_feature_worktree(tmp_path, root_manifest):
    worktree = "version: 1\nconventions:\n  bdd_runner: cucumber-js\n"
    argv = _bdd_checks_argv(tmp_path, root_manifest, worktree_manifest=worktree)
    assert argv == testing_contracts.default_layer_argv("bdd-acceptance")
    assert argv != testing_contracts.BDD_RUNNER_ARGV["cucumber-js"]


@pytest.mark.parametrize("runner", sorted(testing_contracts.BDD_RUNNER_ARGV))
def test_a_caseless_runner_bdd_check_is_refused_with_layer_without_cases(tmp_path, runner):
    strategy, _ = testing_contracts.resolve_strategy(ROOT, "M1", ["domain", "bdd"], "low", "library", False,
                                                     bdd_runner=runner)
    with pytest.raises(testing_contracts.ContractError) as refused:
        testing_contracts.bind_milestone_cases(strategy, [CASE], tmp_path, {CASE: "unit"})
    assert refused.value.code == "layer_without_cases"
