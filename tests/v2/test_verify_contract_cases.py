"""Belt verification runs the milestone's own contract cases (#656)."""
from __future__ import annotations

import json
import subprocess
import sys

import pytest

from agentic_pipeline import belt_claude, testing_contracts
from test_controller import ATTESTING, TEST_REPO, _controller, _init_git_repo, _sample_contract
from test_verification_reservation import _verify_kwargs

OK, FAIL = "pkg.sub.test_m1::test_ok", "pkg.sub.test_m1::test_fail"
TEST_FILE = ("def test_ok():\n    assert True\n\n\ndef test_fail():\n    assert True\n")


def _contract() -> dict:
    text = json.dumps(_sample_contract()).replace("public-page;renders;fails", FAIL).replace("public-page;renders", OK)
    return json.loads(text)


def _rig(tmp_path, test_file=TEST_FILE):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "pkg" / "sub").mkdir(parents=True)
    (repo / "pkg" / "sub" / "test_m1.py").write_text(test_file)
    (repo / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n.venv/\nuv.lock\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "target"\nversion = "0"\ndependencies = ["pytest"]\n')
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "tests"], cwd=repo, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    ctrl = ctrl_mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    state = ctrl.create_feature("feat-a", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                               base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("feat-a", contract=_contract(), approver="planner",
                                  expected_revision=state["revision"], idempotency_key="approve")
    leased = ctrl.acquire_lease("feat-a", "M1", worker_id="w", run_id="r", expected_revision=state["revision"],
                                idempotency_key="lease")
    released = ctrl.request_milestone_verification(
        "feat-a", "M1", lease_id=leased["lease"]["lease_id"], head_sha=head, summary="ready",
        expected_revision=leased["state"]["revision"], idempotency_key="req")
    return ctrl_mod, ctrl, repo, released


def _UV(repo):
    return ["env", f"PYTHONPATH={testing_contracts.CASE_PLUGIN_DIR}", "uv", "run", "--project", str(repo),
            "python", "-m", "pytest"]


def _plan(repo, cases, extra_checks=()):
    unit = {"layer": "unit", "command_argv": ["uv", "run", "pytest", "tests/v2", "-q"], "environment": "python-unit",
            "case_ids": ["tests.v2.test_x::test_y"]}
    strategy = {"checks": [unit, *extra_checks]}
    plan = belt_claude.ClaudeVerifier().plan({"canonical_worktree": str(repo)}, {"id": "M1", "case_ids": cases}, strategy)
    return plan, strategy


def _run(ctrl, repo, plan, revision, argv=None):
    argv = argv or plan["command_argv"]
    if "pytest" in argv:
        at = argv.index("pytest") + 1
        argv = [*argv[:at], "-p", "no:cacheprovider", *argv[at:]]
    kw = _verify_kwargs(repo, argv, revision)
    kw.update(case_ids=plan["case_ids"], layer=plan["layer"], environment=plan["environment"])
    return ctrl.run_independent_milestone_verification("feat-a", "M1", **kw)


def test_cases_outside_tests_v2_run_as_exact_nodes_and_controller_accepts_ids(tmp_path):
    ctrl_mod, ctrl, repo, released = _rig(tmp_path)
    plan, _ = _plan(repo, [OK, FAIL])
    assert plan["command_argv"] == [*_UV(repo), "-q", "pkg/sub/test_m1.py::test_ok", "pkg/sub/test_m1.py::test_fail"]
    assert plan["case_ids"] == [OK, FAIL]
    _run(ctrl, repo, plan, released["revision"])
    assert ctrl.get_feature("feat-a")["milestones"]["M1"]["state"] == "VERIFIED"


def test_fixed_case_ids_would_be_refused_by_the_controller(tmp_path):
    ctrl_mod, ctrl, repo, released = _rig(tmp_path)
    plan, _ = _plan(repo, [OK, FAIL])
    plan = {**plan, "case_ids": ["tests.v2.test_x::test_y"]}
    with pytest.raises(ctrl_mod.ControllerError) as refused:
        _run(ctrl, repo, plan, released["revision"])
    assert refused.value.code == "missing_required_cases"


def test_case_with_no_matching_test_does_not_verify(tmp_path):
    ctrl_mod, ctrl, repo, released = _rig(tmp_path, "def test_ok():\n    assert True\n")
    plan, _ = _plan(repo, [OK, FAIL])  # file exists, the test function does not
    with pytest.raises(ctrl_mod.ControllerError) as failed:
        _run(ctrl, repo, plan, released["revision"])
    assert failed.value.code != "missing_required_cases"
    assert ctrl.get_feature("feat-a")["milestones"]["M1"]["state"] != "VERIFIED"


def test_pytest_collecting_nothing_is_not_a_pass(tmp_path):
    repo = tmp_path / "r"
    repo.mkdir()
    (repo / "test_none.py").write_text("x = 1\n")
    for node in ("test_none.py::test_missing", "test_none.py"):
        code = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", node], cwd=repo,
                              capture_output=True).returncode
        assert code in (4, 5)


@pytest.mark.parametrize("bad", ["public-page;renders", "pkg.sub.test_gone::test_ok", "../x::t", "pkg.sub.test_m1", ""])
def test_unmappable_case_refuses_naming_it(tmp_path, bad):
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "sub" / "test_m1.py").write_text(TEST_FILE)
    with pytest.raises(testing_contracts.ContractError) as refused:
        _plan(tmp_path, [OK, bad])
    assert refused.value.code == "UNMAPPABLE_CASE" and repr(bad) in str(refused.value)


def test_layers_stay_grouped_and_diagnose_names_the_failing_layer(tmp_path):
    (tmp_path / "pkg" / "sub").mkdir(parents=True)
    (tmp_path / "pkg" / "sub" / "test_m1.py").write_text(TEST_FILE)
    integ = {"layer": "integration", "command_argv": ["db-check"], "environment": "postgresql-rls",
             "case_ids": ["db;case"]}
    verifier = belt_claude.ClaudeVerifier()
    strategy = {"checks": [integ, {"layer": "unit", "command_argv": ["old"], "environment": "python-unit",
                                   "case_ids": ["a::b"]}]}
    plan = verifier.plan({"canonical_worktree": str(tmp_path)}, {"id": "M1", "case_ids": [OK]}, strategy)
    assert plan["case_ids"] == [OK]
    argvs = json.loads(plan["command_argv"][3])
    assert argvs[0] == ["db-check"] and argvs[1] == [*_UV(tmp_path), "-q", "pkg/sub/test_m1.py::test_ok"]
    assert verifier.diagnose(strategy, 101) == {"layer": "unit", "failing_ids": [OK]}
    assert verifier.diagnose(strategy, 100) == {"layer": "integration", "failing_ids": ["db;case"]}
