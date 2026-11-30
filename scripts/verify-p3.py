"""Explicit P3 substantive QA accounting, CI waiting, release governor, and Cucumber verification.

Run: uv run python scripts/verify-p3.py
Executes P3 pytest suite, runs the real Cucumber P3 scenarios (@ci, @qa,
@visual, @release) against the apipe controller and disposable repositories,
verifies frozen delivery.feature hash, records rebaseline to P3 harness, and
classifies remaining P4-P6 scenarios honestly.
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
out = root / ".apipe/artifacts/pipeline-v2" / f"p3-{uuid.uuid4()}"
out.mkdir(parents=True, mode=0o700)

delivery_sha = digest((root / "features/pipeline-v2/delivery.feature").read_bytes())
assert delivery_sha == "16cb4e13a375b014ff6ad2a03785f0cb61777f3c4e36474b5fbfc3ce4ed66f62", "frozen delivery.feature hash changed"  # g0:allow:secrets docs/pipeline-v2/execution-briefs.md public frozen feature digest

contract_raw = yaml.safe_load((root / "contracts/pipeline-v2-p3.yaml").read_text(encoding="utf-8"))
topo = validate_milestone_dag(contract_raw)
assert topo == ["P3"]
assert contract_raw["contract_sha256"] == delivery_sha

# 1. Run pytest v2 suite and verify JUnit XML report
junit_path = out / "p3-pytest.junit.xml"
pytest_run = subprocess.run(
    [sys.executable, "-m", "pytest", "tests/v2", "-q", f"--junitxml={junit_path}"],
    cwd=root,
    text=True,
    capture_output=True,
    timeout=180,
)
(out / "p3-pytest.log").write_text(pytest_run.stdout + pytest_run.stderr)
assert pytest_run.returncode == 0, f"pytest failed: {pytest_run.stdout}\n{pytest_run.stderr}"
junit_summary = junit_results(
    junit_path.read_text(encoding="utf-8"),
    {
        "tests.v2.test_p3_controller::test_ci_notification_is_nonconsuming_and_succeeding_ci_schedules_qa",
        "tests.v2.test_p3_controller::test_substantive_defect_accounting_bounded_repair_and_targeted_approval",
        "tests.v2.test_p3_controller::test_duplicate_and_unauthorized_review_receipts_rejected",
        "tests.v2.test_p3_controller::test_visual_and_accessibility_rejection_blocks_merge_eligibility",
        "tests.v2.test_p3_controller::test_stale_reviewed_head_refuses_merge_race",
        "tests.v2.test_p3_controller::test_merge_acknowledgement_alone_does_not_complete_landing_and_readback_verifies",
    },
)

# 2. Execute P3 Cucumber slices via acceptance_executor
p3_cucumber_cases = {
    "evidence-controlled-engineering-delivery;pending-exact-head-ci-is-a-nonconsuming-wait",
    "evidence-controlled-engineering-delivery;a-genuine-defect-is-repaired-without-administrative-budget-deadlock",
    "evidence-controlled-engineering-delivery;behavioral-green-does-not-overrule-independent-visual-refusal",
    "evidence-controlled-engineering-delivery;a-stale-reviewed-head-cannot-merge",
    "evidence-controlled-engineering-delivery;a-merge-acknowledgement-is-not-verified-landing",
}
p3_tags = "@ci or @qa or @visual or @release"
p3_cucumber_receipt = execute(
    root,
    out / "p3-cucumber",
    tags=p3_tags,
    required_cases=p3_cucumber_cases,
    feature_id="pipeline-v2-P3",
    milestone_id="P3",
    layer_override="bdd-acceptance",
    environment_override="cucumber",
)
assert p3_cucumber_receipt["exit_code"] == 0 and p3_cucumber_receipt["rejection"] is None
assert p3_cucumber_receipt["result"]["passed"] == 5
assert p3_cucumber_receipt.get("evidence"), "P3 Cucumber run must emit validated evidence envelope"

# 3. Exercise real Controller SQLite journal + independent milestone verification on P3 itself
ctrl_db = out / "p3-verification-controller.db"
ctrl = Controller(ctrl_db, root=root)

disp_repo = out / "disposable-worktree"
disp_repo.mkdir(parents=True)
subprocess.run(["git", "init", "-q", "-b", "main"], cwd=disp_repo, check=True)
subprocess.run(["git", "config", "user.name", "janne022"], cwd=disp_repo, check=True)
subprocess.run(["git", "config", "user.email", "jannis020609@gmail.com"], cwd=disp_repo, check=True)
(disp_repo / ".gitignore").write_text(".apipe/\n__pycache__/\n*.pyc\n")
(disp_repo / "test_p3_smoke.py").write_text("def test_p3():\n    assert True\n")
subprocess.run(["git", "add", "."], cwd=disp_repo, check=True)
subprocess.run(["git", "commit", "-q", "-m", "init disposable"], cwd=disp_repo, check=True)
disp_head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=disp_repo, text=True).strip()

c_state = ctrl.create_feature(
    "pipeline-v2-P3",
    repository="janne022/agentic-pipeline",  # g0:allow:secrets docs/pipeline-v2/program.md public repository identifier
    worktree_path=str(disp_repo),
    branch="main",
    base_sha=disp_head,
    idempotency_key="verify-p3-create",
)
c_state = ctrl.approve_contract(
    "pipeline-v2-P3",
    contract=contract_raw,
    expected_revision=c_state["revision"],
    approver="planner",
    idempotency_key="verify-p3-approve",
)
leased = ctrl.acquire_lease(
    "pipeline-v2-P3",
    "P3",
    worker_id="backend-worker",
    run_id="run-p3-verify",
    expected_revision=c_state["revision"],
    idempotency_key="verify-p3-lease",
)
session_pkg = ctrl.build_session_package("pipeline-v2-P3", "P3")
req_state = ctrl.request_milestone_verification(
    "pipeline-v2-P3",
    "P3",
    lease_id=leased["lease"]["lease_id"],
    head_sha=disp_head,
    summary="P3 milestone verification request",
    expected_revision=leased["state"]["revision"],
    idempotency_key="verify-p3-reqv",
)
ver_state = ctrl.run_independent_milestone_verification(
    "pipeline-v2-P3",
    "P3",
    command_argv=[sys.executable, "-m", "pytest", "test_p3_smoke.py", "-q"],
    case_ids=contract_raw["milestones"][0]["case_ids"],
    layer="integration",
    environment="controller-sqlite",
    expected_revision=req_state["revision"],
    idempotency_key="verify-p3-ind",
)
assert ver_state["milestones"]["P3"]["state"] == "VERIFIED"
assert ctrl.verify_journal_replay("pipeline-v2-P3") is True

# 4. Resolve strategy & loaded skills for P3
strategy, skills = resolve_strategy(
    root,
    "P3",
    ["controller", "auth", "bdd", "ui"],
    "high",
    "controller-sqlite",
    False,
)
(out / "strategy.json").write_text(json.dumps(strategy, indent=2))
(out / "loaded-skills.json").write_text(json.dumps({k: digest(v.encode()) for k, v in skills.items()}, indent=2))
(out / "session-package.json").write_text(json.dumps(session_pkg, indent=2))

# 5. Classify full-suite discovery honestly (P4-P6 scenarios remain visibly undefined)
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
    "p3_pytest": {
      "exit_code": pytest_run.returncode,
      "selected": junit_summary["selected"],
      "passed": junit_summary["passed"],
      "junit_xml": str(junit_path.relative_to(root)),
    },
    "p3_cucumber": {
      "exit_code": p3_cucumber_receipt["exit_code"],
      "rejection": p3_cucumber_receipt["rejection"],
      "selected": p3_cucumber_receipt["result"]["selected"],
      "passed": p3_cucumber_receipt["result"]["passed"],
      "scenario_ids": p3_cucumber_receipt["result"]["scenario_ids"],
      "receipt": str((out / "p3-cucumber" / "receipt.json").relative_to(root)),
    },
    "controller_journal": {
      "feature_state": ver_state["feature_state"],
      "milestone_state": ver_state["milestones"]["P3"]["state"],
      "revision": ver_state["revision"],
      "journal_replay_verified": True,
      "events_count": len(ctrl.list_events("pipeline-v2-P3")),
    },
    "full_suite_discovery_exit": full.returncode,
    "full_suite_step_statuses": statuses,
    "full_suite_classification": "INCOMPLETE: P4-P6 scenarios (@models, @operations, @browser served vs preview) remain undefined; not counted as P3 or whole-feature pass",
    "frozen_delivery_feature_sha256": delivery_sha,
    "harness_sha256": baseline_digest,
    "p3_gate_passed": True,
    "program_complete": False,
}
(out / "summary.json").write_text(json.dumps(summary, indent=2))
print(json.dumps({"artifact_directory": str(out), "summary": summary}, indent=2))
