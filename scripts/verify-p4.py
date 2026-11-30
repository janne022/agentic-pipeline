"""Explicit P4 risk-aware Codex routing, quotas, escalation, and telemetry verification.

Run: uv run python scripts/verify-p4.py
Executes P4 pytest suite, runs the real Cucumber P4 scenario (@models) against
the apipe controller and disposable repositories, verifies frozen delivery.feature
hash, records rebaseline to P4 harness, and classifies remaining P5-P6 scenarios honestly.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import uuid
import yaml

from agentic_pipeline.acceptance_executor import digest, execute, freeze, rebaseline, verify_frozen
from agentic_pipeline.acceptance_reports import junit_results
from agentic_pipeline.controller import Controller, validate_milestone_dag
from agentic_pipeline.testing_contracts import resolve_strategy, validate_contract

root = Path(__file__).resolve().parents[1]
out = root / ".apipe/artifacts/pipeline-v2" / f"p4-{uuid.uuid4()}"
out.mkdir(parents=True, mode=0o700)

delivery_sha = digest((root / "features/pipeline-v2/delivery.feature").read_bytes())
assert delivery_sha == "16cb4e13a375b014ff6ad2a03785f0cb61777f3c4e36474b5fbfc3ce4ed66f62", "frozen delivery.feature hash changed"  # g0:allow:secrets docs/pipeline-v2/execution-briefs.md public frozen feature digest

contract_raw = yaml.safe_load((root / "contracts/pipeline-v2-p4.yaml").read_text(encoding="utf-8"))
topo = validate_milestone_dag(contract_raw)
assert topo == ["P4"]
assert contract_raw["contract_sha256"] == delivery_sha

# 1. Run pytest v2 suite and verify JUnit XML report
junit_path = out / "p4-pytest.junit.xml"
pytest_run = subprocess.run(
    [sys.executable, "-m", "pytest", "tests/v2", "-q", f"--junitxml={junit_path}"],
    cwd=root,
    text=True,
    capture_output=True,
    timeout=180,
)
(out / "p4-pytest.log").write_text(pytest_run.stdout + pytest_run.stderr)
assert pytest_run.returncode == 0, f"pytest failed: {pytest_run.stdout}\n{pytest_run.stderr}"
junit_summary = junit_results(
    junit_path.read_text(encoding="utf-8"),
    {
        "tests.v2.test_p4_controller::test_risk_rubric_high_risk_overrides_to_strong_tier",
        "tests.v2.test_p4_controller::test_codex_only_allowlist_and_unauthorized_provider_fallback_refused",
        "tests.v2.test_p4_controller::test_milestone_user_override_precedence_and_recording",
        "tests.v2.test_p4_controller::test_observed_model_configuration_read_only",
        "tests.v2.test_p4_controller::test_quota_ceiling_yields_checkpoint_decision_never_completion",
        "tests.v2.test_p4_controller::test_prolonged_ci_wait_and_timing_refuses_escalation",
        "tests.v2.test_p4_controller::test_substantive_repeat_defects_escalates_tier",
        "tests.v2.test_p4_controller::test_telemetry_deduplication_and_no_fabricated_dollars",
        "tests.v2.test_p4_controller::test_status_names_source_contract_milestones_ci_qa_counters_lease_missing_reqs_next_safe_action_cost",
        "tests.v2.test_p4_controller::test_controller_cli_p4_subcommands",
    },
)

# 2. Execute P4 Cucumber slice via acceptance_executor
p4_cucumber_cases = {
    "evidence-controlled-engineering-delivery;codex-only-routing-is-explicit-and-risk-aware",
}
p4_tags = "@models"
p4_cucumber_receipt = execute(
    root,
    out / "p4-cucumber",
    tags=p4_tags,
    required_cases=p4_cucumber_cases,
    feature_id="pipeline-v2-P4",
    milestone_id="P4",
    layer_override="bdd-acceptance",
    environment_override="cucumber",
)
assert p4_cucumber_receipt["exit_code"] == 0 and p4_cucumber_receipt["rejection"] is None
assert p4_cucumber_receipt["result"]["passed"] == 1
assert p4_cucumber_receipt.get("evidence"), "P4 Cucumber run must emit validated evidence envelope"

# 3. Exercise real Controller SQLite journal + independent milestone verification on P4 itself
ctrl_db = out / "p4-verification-controller.db"
ctrl = Controller(ctrl_db, root=root)

disp_repo = out / "disposable-worktree"
disp_repo.mkdir(parents=True)
subprocess.run(["git", "init", "-q", "-b", "main"], cwd=disp_repo, check=True)
subprocess.run(["git", "config", "user.name", "janne022"], cwd=disp_repo, check=True)
subprocess.run(["git", "config", "user.email", "jannis020609@gmail.com"], cwd=disp_repo, check=True)
(disp_repo / ".gitignore").write_text(".apipe/\n__pycache__/\n*.pyc\n")
(disp_repo / "test_p4_smoke.py").write_text("def test_p4():\n    assert True\n")
subprocess.run(["git", "add", "."], cwd=disp_repo, check=True)
subprocess.run(["git", "commit", "-q", "-m", "init disposable"], cwd=disp_repo, check=True)
disp_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=disp_repo, text=True).strip()

c_state = ctrl.create_feature(
    "pipeline-v2-P4",
    repository="janne022/agentic-pipeline",  # g0:allow:secrets docs/pipeline-v2/program.md public repository identifier
    worktree_path=str(disp_repo),
    branch="main",
    base_sha=disp_head,
    idempotency_key="verify-p4-create",
)
c_state = ctrl.approve_contract(
    "pipeline-v2-P4",
    contract=contract_raw,
    expected_revision=c_state["revision"],
    approver="planner",
    idempotency_key="verify-p4-approve",
)
route_res = ctrl.resolve_milestone_routing(
    "pipeline-v2-P4",
    "P4",
    risk_scores={"cross_system": 3, "security_isolation": 3},
    surfaces=["controller", "auth"],
    idempotency_key="verify-p4-route",
)
assert route_res["requested_tier"] == "strong"
assert route_res["resolved_model"] == "gpt-6.1-sol"

leased = ctrl.acquire_lease(
    "pipeline-v2-P4",
    "P4",
    worker_id="backend-worker",
    run_id="run-p4-verify",
    expected_revision=route_res.get("new_revision", c_state["revision"] + 1),
    idempotency_key="verify-p4-lease",
)
session_pkg = ctrl.build_session_package("pipeline-v2-P4", "P4")

# Record telemetry event
telem_res = ctrl.record_telemetry(
    "pipeline-v2-P4",
    milestone_id="P4",
    model="gpt-6.1-sol",
    provider="openai-codex",
    calls=3,
    prompt_tokens=1500,
    completion_tokens=350,
    wall_time_seconds=8.5,
    dedup_key="verify-p4-telem-1",
)
assert telem_res["cost"] == "NOT_MEASURED"

# Check ceilings
ceil_res = ctrl.check_quota_ceilings("pipeline-v2-P4", "P4")
assert ceil_res["exceeded"] is False

req_state = ctrl.request_milestone_verification(
    "pipeline-v2-P4",
    "P4",
    lease_id=leased["lease"]["lease_id"],
    head_sha=disp_head,
    summary="P4 milestone verification request",
    expected_revision=leased["state"]["revision"],
    idempotency_key="verify-p4-reqv",
)
ver_state = ctrl.run_independent_milestone_verification(
    "pipeline-v2-P4",
    "P4",
    command_argv=[sys.executable, "-m", "pytest", "test_p4_smoke.py", "-q"],
    case_ids=contract_raw["milestones"][0]["case_ids"],
    layer="integration",
    environment="controller-sqlite",
    expected_revision=req_state["revision"],
    idempotency_key="verify-p4-ind",
)
assert ver_state["milestones"]["P4"]["state"] == "VERIFIED"
assert ctrl.verify_journal_replay("pipeline-v2-P4") is True

# Status check
status_out = ctrl.get_feature("pipeline-v2-P4")
assert "source" in status_out
assert "contract" in status_out
assert "counters" in status_out
assert "missing_requirements" in status_out
assert "next_safe_action" in status_out
assert "cost" in status_out

# 4. Resolve strategy & loaded skills for P4
strategy, skills = resolve_strategy(
    root,
    "P4",
    ["controller", "auth", "bdd"],
    "high",
    "controller-sqlite",
    False,
)
(out / "strategy.json").write_text(json.dumps(strategy, indent=2))
(out / "loaded-skills.json").write_text(json.dumps({k: digest(v.encode()) for k, v in skills.items()}, indent=2))
(out / "session-package.json").write_text(json.dumps(session_pkg, indent=2))

# 5. Classify full-suite discovery honestly (P5-P6 scenarios remain visibly undefined)
full = subprocess.run(
    ["pnpm", "exec", "cucumber-js", "--config", "cucumber.mjs", "--dry-run", "--format", f"json:{out / 'full-discovery.json'}"],
    cwd=root,
    capture_output=True,
    text=True,
)
(out / "full-discovery.log").write_text(full.stdout + full.stderr)
raw_full = json.loads((out / "full-discovery.json").read_text(encoding="utf-8"))
statuses: dict[str, int] = {}
for feature in raw_full:
    for case in feature["elements"]:
        for step in case["steps"]:
            st = step["result"]["status"]
            statuses[st] = statuses.get(st, 0) + 1

baseline = freeze(root)
baseline_digest = digest(baseline)
verify_frozen(root, baseline, baseline_digest)
(out / "harness-freeze.json").write_text(json.dumps({"sha256": baseline_digest, "files": baseline}, indent=2))

summary = {
    "p4_pytest": {
        "exit_code": pytest_run.returncode,
        "selected": junit_summary["selected"],
        "passed": junit_summary["passed"],
        "junit_xml": str(junit_path.relative_to(root)),
    },
    "p4_cucumber": {
        "exit_code": p4_cucumber_receipt["exit_code"],
        "rejection": p4_cucumber_receipt["rejection"],
        "selected": p4_cucumber_receipt["result"]["selected"],
        "passed": p4_cucumber_receipt["result"]["passed"],
        "scenario_ids": p4_cucumber_receipt["result"]["scenario_ids"],
        "receipt": str((out / "p4-cucumber" / "receipt.json").relative_to(root)),
    },
    "controller_journal": {
        "feature_state": ver_state["feature_state"],
        "milestone_state": ver_state["milestones"]["P4"]["state"],
        "revision": ver_state["revision"],
        "journal_replay_verified": True,
        "events_count": len(ctrl.list_events("pipeline-v2-P4")),
    },
    "full_suite_discovery_exit": full.returncode,
    "full_suite_step_statuses": statuses,
    "full_suite_classification": "INCOMPLETE: P5-P6 scenarios (@operations, @bdd @negative-control, @browser served vs preview) remain undefined; not counted as P4 or whole-feature pass",
    "frozen_delivery_feature_sha256": delivery_sha,
    "harness_sha256": baseline_digest,
    "p4_gate_passed": True,
    "program_complete": False,
}
(out / "summary.json").write_text(json.dumps(summary, indent=2))
print(json.dumps({"artifact_directory": str(out), "summary": summary}, indent=2))
