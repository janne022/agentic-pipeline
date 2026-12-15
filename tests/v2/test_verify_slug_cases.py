"""Belt verification binds slug contract cases to tests tagged @pytest.mark.case, per declared layer (#659)."""
from __future__ import annotations

import json
import os
import subprocess
import sys

import pytest

from agentic_pipeline import belt_claude, testing_contracts
from test_controller import ATTESTING, TEST_REPO, _controller, _init_git_repo, _sample_contract
from test_verification_reservation import _verify_kwargs

SAVED, REFUSED = "page-renders", "page-render-is-refused"
TESTS = (
    "import pytest\n\n\n"
    f"@pytest.mark.case({SAVED!r})\ndef test_saved():\n    assert True\n\n\n"
    f"@pytest.mark.case({REFUSED!r})\ndef test_refused():\n    assert True\n\n\n"
    "def test_untagged():\n    raise AssertionError('must not run')\n"
)


def _contract(layers=("unit", "integration")) -> dict:
    text = json.dumps(_sample_contract()).replace("public-page;renders;fails", REFUSED).replace("public-page;renders", SAVED)
    contract = json.loads(text)
    contract["coverage"] = [c for c in contract["coverage"] if c["requirement_id"] != "REQ-PUB-1"] \
        + [dict(contract["coverage"][0])]  # M1's rows are these two alone; the layer fixture covers its other layers (#676)
    contract["coverage"].insert(0, contract["coverage"].pop())
    contract["coverage"][0]["case_ids"] = [SAVED]
    contract["coverage"][0]["layer"] = layers[0]
    contract["coverage"].insert(1, {"requirement_id": "REQ-PUB-1", "case_ids": [REFUSED], "layer": layers[1]})
    return contract


def _rig(tmp_path, test_file=TESTS, contract=None):
    ctrl_mod = _controller()
    repo = tmp_path / "repo"
    _init_git_repo(repo)
    (repo / "test_pages.py").write_text(test_file)
    (repo / ".gitignore").write_text("__pycache__/\n.pytest_cache/\n.venv/\nuv.lock\n")
    (repo / "pyproject.toml").write_text('[project]\nname = "target"\nversion = "0"\ndependencies = ["pytest"]\n')
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "tests"], cwd=repo, check=True)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    ctrl = ctrl_mod.Controller(tmp_path / "c.db", supervisor=ATTESTING)
    state = ctrl.create_feature("feat-a", repository=TEST_REPO, worktree_path=str(repo), branch="main",
                               base_sha=head, idempotency_key="create")
    state = ctrl.approve_contract("feat-a", contract=contract or _contract(), approver="planner",
                                  expected_revision=state["revision"], idempotency_key="approve")
    leased = ctrl.acquire_lease("feat-a", "M1", worker_id="w", run_id="r", expected_revision=state["revision"],
                                idempotency_key="lease")
    released = ctrl.request_milestone_verification(
        "feat-a", "M1", lease_id=leased["lease"]["lease_id"], head_sha=head, summary="ready",
        expected_revision=leased["state"]["revision"], idempotency_key="req")
    return ctrl_mod, ctrl, repo, released


def _checks():
    return {"checks": [
        {"layer": "unit", "command_argv": ["u"], "environment": "python-unit", "case_ids": ["u::x"]},
        {"layer": "integration", "command_argv": ["i"], "environment": "postgresql-rls", "case_ids": ["i::x"]}]}


def _UV(repo):
    return ["env", f"PYTHONPATH={testing_contracts.CASE_PLUGIN_DIR}", "uv", "run", "--project", str(repo),
            "python", "-m", "pytest"]


def _plan(ctrl, repo):
    feature = ctrl.get_feature("feat-a")  # what the belt hands the verifier (#663)
    milestone = feature["milestones"]["M1"]
    return belt_claude.ClaudeVerifier().plan(feature, milestone, _checks()), milestone


def _run(ctrl, plan, repo, revision):
    kw = _verify_kwargs(repo, plan["command_argv"], revision)
    kw.update(case_ids=plan["case_ids"], layer=plan["layer"], environment=plan["environment"])
    return ctrl.run_independent_milestone_verification("feat-a", "M1", **kw)


def test_slug_milestone_with_tagged_tests_verifies_and_submits_milestone_ids(tmp_path):
    _, ctrl, repo, released = _rig(tmp_path)
    plan, milestone = _plan(ctrl, repo)
    assert plan["case_ids"] == milestone["case_ids"] == [SAVED, REFUSED]
    _run(ctrl, plan, repo, released["revision"])
    assert ctrl.get_feature("feat-a")["milestones"]["M1"]["state"] == "VERIFIED"


def test_each_case_runs_in_the_check_of_its_declared_layer(tmp_path):
    _, ctrl, repo, _ = _rig(tmp_path)
    plan, _ = _plan(ctrl, repo)
    unit, integration = json.loads(plan["command_argv"][3])
    py = [*_UV(repo), "-p", "apipe_cases", "-q"]
    assert unit == [*py, "--case", SAVED]
    assert integration == [*py, "--case", REFUSED]


def test_slug_with_no_tagged_test_never_verifies(tmp_path):
    ctrl_mod, ctrl, repo, released = _rig(tmp_path, TESTS.replace(f"@pytest.mark.case({REFUSED!r})\n", ""))
    plan, _ = _plan(ctrl, repo)
    with pytest.raises(ctrl_mod.ControllerError) as failed:
        _run(ctrl, plan, repo, released["revision"])
    assert failed.value.code == "verification_command_failed" and failed.value.exit_code == 101
    assert ctrl.get_feature("feat-a")["milestones"]["M1"]["state"] != "VERIFIED"


def test_a_coverage_row_without_a_layer_is_refused_when_the_contract_is_approved(tmp_path):
    contract = _contract()
    del contract["coverage"][1]["layer"]
    with pytest.raises(_controller().ControllerError) as refused:
        _rig(tmp_path, contract=contract)
    assert refused.value.code == "MISSING_FIELD" and "$.coverage[1].layer" in str(refused.value)


def test_slug_without_a_check_for_its_layer_refuses_naming_it(tmp_path):  # a layer the strategy has no check for
    contract = _contract()
    contract["coverage"][1]["layer"] = "browser-e2e"
    _, ctrl, _, _ = _rig(tmp_path, contract=contract)
    feature = ctrl.get_feature("feat-a")
    with pytest.raises(testing_contracts.ContractError) as refused:
        belt_claude.ClaudeVerifier().plan(feature, feature["milestones"]["M1"], _checks())
    assert refused.value.code == "UNMAPPABLE_CASE" and repr(REFUSED) in str(refused.value)


def test_dotted_ids_still_run_in_the_unit_check_beside_slugs(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "test_a.py").write_text("def test_ok():\n    assert True\n")
    strategy = testing_contracts.bind_milestone_cases(_checks(), ["pkg.test_a::test_ok", REFUSED], tmp_path,
                                                      {REFUSED: "unit"})
    unit = strategy["checks"][0]
    assert unit["case_ids"] == ["pkg.test_a::test_ok", REFUSED]
    assert unit["command_argv"][:9] == _UV(tmp_path)
    assert unit["command_argv"][-4:] == ["--case", "pkg/test_a.py::test_ok", "--case", REFUSED]


def _pytest(repo, *args):
    return subprocess.run([sys.executable, "-m", "pytest", "-p", "no:cacheprovider", "-p", "apipe_cases",
                           "-q", "--strict-markers", *args], cwd=repo, capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(testing_contracts.CASE_PLUGIN_DIR)})


def test_plugin_selects_tagged_tests_and_registers_the_marker(tmp_path):
    (tmp_path / "test_pages.py").write_text(TESTS)
    done = _pytest(tmp_path, "--case", SAVED)
    assert done.returncode == 0 and "1 passed" in done.stdout and "2 deselected" in done.stdout


def test_plugin_exit_code_and_message_when_a_case_matches_nothing(tmp_path):
    (tmp_path / "test_pages.py").write_text(TESTS)
    done = _pytest(tmp_path, "--case", SAVED, "--case", "no-such-case")
    assert done.returncode == 40
    out = done.stdout + done.stderr
    assert "matched no test: 'no-such-case'" in out


def test_spec_lint_advises_on_a_case_with_no_tagged_test_and_never_blocks(tmp_path):
    from agentic_pipeline import spec_lint
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "test_pages.py").write_text(TESTS)
    contract = _contract()
    contract["milestones"][0]["case_ids"] = [SAVED, "untagged-case"]
    contract_file = tmp_path / "c.json"
    contract_file.write_text(json.dumps(contract), encoding="utf-8")
    code, out = spec_lint.run(contract_file, False, repo)
    assert code == 0 and "case-no-tagged-test" in out and "untagged-case" in out and f"{SAVED}: no test" not in out
    assert "case-no-tagged-test" not in spec_lint.run(contract_file, False)[1]


def test_plugin_dir_holds_only_the_plugin_and_dotted_ids_use_the_target_environment(tmp_path):
    assert [p.name for p in testing_contracts.CASE_PLUGIN_DIR.iterdir() if p.name != "__pycache__"] == ["apipe_cases.py"]
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "test_a.py").write_text("def test_ok():\n    assert True\n")
    argv = testing_contracts.bind_milestone_cases(_checks(), ["pkg.test_a::test_ok"], tmp_path)["checks"][0]["command_argv"]
    assert argv == [*_UV(tmp_path), "-q", "pkg/test_a.py::test_ok"]
    assert [a for a in argv if a.startswith("PYTHONPATH=")] == [f"PYTHONPATH={testing_contracts.CASE_PLUGIN_DIR}"]
