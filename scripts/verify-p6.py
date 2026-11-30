"""Explicit P6 full-program contract audit, chaos/recovery repeat trials, and complete 29-scenario BDD verification.

Run: uv run python scripts/verify-p6.py
Executes full v2 pytest suite (81 tests), runs all 29 frozen Cucumber scenarios
across delivery.feature and harness.feature against the real controller, isolated
PostgreSQL/RLS + Playwright browser fixture, and disposable native Kanban board,
runs repeated chaos/recovery trials, fault matrix, routing benchmark, and staged
skill drift/repair verification.
"""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
import sys
import uuid
import yaml

from agentic_pipeline.acceptance_executor import (
    digest,
    execute,
    freeze,
    verify_frozen,
    verify_staged_skills,
)
from agentic_pipeline.acceptance_reports import junit_results
from agentic_pipeline.controller import Controller, validate_milestone_dag
from agentic_pipeline.native_adapter import (
    classify_flake_outcomes,
    evaluate_routing_benchmark,
    record_escaped_defect,
    run_chaos_recovery_suite,
    run_fault_matrix_simulation,
)
from agentic_pipeline.testing_contracts import resolve_strategy, validate_contract

root = Path(__file__).resolve().parents[1]
out = root / ".apipe/artifacts/pipeline-v2" / f"p6-{uuid.uuid4()}"
out.mkdir(parents=True, mode=0o700)

delivery_sha = digest((root / "features/pipeline-v2/delivery.feature").read_bytes())
assert delivery_sha == "16cb4e13a375b014ff6ad2a03785f0cb61777f3c4e36474b5fbfc3ce4ed66f62", "frozen delivery.feature hash changed"  # g0:allow:secrets docs/pipeline-v2/execution-briefs.md public frozen feature digest

contract_raw = yaml.safe_load((root / "contracts/pipeline-v2-p6.yaml").read_text(encoding="utf-8"))
topo = validate_milestone_dag(contract_raw)
assert topo == ["P6"]
assert contract_raw["contract_sha256"] == delivery_sha

# 1. Run full pytest v2 suite and verify JUnit XML report
junit_path = out / "p6-pytest.junit.xml"
pytest_run = subprocess.run(
    [sys.executable, "-m", "pytest", "tests/v2", "-q", f"--junitxml={junit_path}"],
    cwd=root,
    text=True,
    capture_output=True,
    timeout=240,
)
(out / "p6-pytest.log").write_text(pytest_run.stdout + pytest_run.stderr)
assert pytest_run.returncode == 0, f"pytest failed: {pytest_run.stdout}\n{pytest_run.stderr}"
junit_summary = junit_results(
    junit_path.read_text(encoding="utf-8"),
    {
        "tests.v2.test_p6_program_audit::test_chaos_repeated_recovery_suite",
        "tests.v2.test_p6_program_audit::test_flake_classification_and_escaped_defect_tracking",
        "tests.v2.test_p6_program_audit::test_routing_benchmark_dataset_and_evaluation",
        "tests.v2.test_p6_program_audit::test_all_program_contracts_and_skills_enforced",
    },
)

# 2. Execute ALL 29 frozen Cucumber scenarios via acceptance_executor
all_29_cases = set(contract_raw["coverage"][0]["case_ids"])
assert len(all_29_cases) == 29
full_cucumber_receipt = execute(
    root,
    out / "p6-full-cucumber",
    tags="@pipeline-v2 or @p1",
    required_cases=all_29_cases,
    feature_id="pipeline-v2-program",
    milestone_id="P6",
    layer_override="bdd-acceptance",
    environment_override="cucumber",
)
assert full_cucumber_receipt["exit_code"] == 0 and full_cucumber_receipt["rejection"] is None
assert full_cucumber_receipt["result"]["selected"] == 29
assert full_cucumber_receipt["result"]["passed"] == 29
assert full_cucumber_receipt["result"]["failed"] == 0
assert full_cucumber_receipt["result"]["skipped"] == 0
assert full_cucumber_receipt["result"]["pending"] == 0
assert full_cucumber_receipt["result"]["undefined"] == 0
assert full_cucumber_receipt.get("evidence"), "P6 full Cucumber run must emit validated evidence envelope"

# 3. Execute chaos/recovery repeat trials, RFC 16.2/16.3 fault matrix, routing benchmark, and staged skills
chaos_res = run_chaos_recovery_suite(out / "chaos-suite", iterations=3)
assert chaos_res["ok"] is True

fault_matrix_res = run_fault_matrix_simulation(out / "fault-matrix")
assert fault_matrix_res["passed"] == fault_matrix_res["total"] == 12

routing_bench = evaluate_routing_benchmark()
assert routing_bench["ok"] is True

staged_skills_res = verify_staged_skills(root, out / "staged-profiles")
assert staged_skills_res["install_exit"] == 0 and staged_skills_res["repair_check_exit"] == 0

# 4. Resolve strategy & loaded skills for P6 across all 7 layers + foundations
strategy, skills = resolve_strategy(
    root,
    "P6",
    ["domain", "db", "api", "ui", "bdd", "auth", "controller"],
    "high",
    "served-postgresql",
    True,
)
(out / "strategy.json").write_text(json.dumps(strategy, indent=2))
(out / "loaded-skills.json").write_text(json.dumps({k: digest(v.encode()) for k, v in skills.items()}, indent=2))

baseline = freeze(root)
baseline_digest = digest(baseline)
verify_frozen(root, baseline, baseline_digest)
(out / "harness-freeze.json").write_text(json.dumps({"sha256": baseline_digest, "files": baseline}, indent=2))

summary = {
    "p6_pytest": {
        "exit_code": pytest_run.returncode,
        "selected": junit_summary["selected"],
        "passed": junit_summary["passed"],
        "junit_xml": str(junit_path.relative_to(root)),
    },
    "p6_full_cucumber": {
        "exit_code": full_cucumber_receipt["exit_code"],
        "rejection": full_cucumber_receipt["rejection"],
        "selected": full_cucumber_receipt["result"]["selected"],
        "passed": full_cucumber_receipt["result"]["passed"],
        "failed": full_cucumber_receipt["result"]["failed"],
        "skipped": full_cucumber_receipt["result"]["skipped"],
        "pending": full_cucumber_receipt["result"]["pending"],
        "undefined": full_cucumber_receipt["result"]["undefined"],
        "receipt": str((out / "p6-full-cucumber" / "receipt.json").relative_to(root)),
    },
    "chaos_recovery_suite": {
        "ok": chaos_res["ok"],
        "iterations": chaos_res["iterations"],
        "false_qa_budget_charges": chaos_res["false_qa_budget_charges"],
        "ci_wait_model_invocations": chaos_res["ci_wait_model_invocations"],
        "duplicate_transition_side_effects": chaos_res["duplicate_transition_side_effects"],
        "orphan_processes_remaining": chaos_res["orphan_processes_remaining"],
        "journal_replay_verified": chaos_res["journal_replay_verified"],
    },
    "fault_matrix": {
        "total": fault_matrix_res["total"],
        "passed": fault_matrix_res["passed"],
    },
    "routing_benchmark": {
        "ok": routing_bench["ok"],
        "total_cases": routing_bench["total_cases"],
        "passed_cases": routing_bench["passed_cases"],
    },
    "staged_skills": {
        "install_exit": staged_skills_res["install_exit"],
        "check_exit": staged_skills_res["check_exit"],
        "drift_exit": staged_skills_res["drift_exit"],
        "repair_check_exit": staged_skills_res["repair_check_exit"],
    },
    "frozen_delivery_feature_sha256": delivery_sha,
    "harness_sha256": baseline_digest,
    "p6_candidate_audit_passed": True,
    "delivery_state": "CANDIDATE_VERIFIED_AWAITING_EXACT_HEAD_CI_AND_QA",  # g0:allow:secrets docs/pipeline-v2/p6-testing.md public state enum
}
(out / "summary.json").write_text(json.dumps(summary, indent=2))
print(json.dumps({"artifact_directory": str(out), "summary": summary}, indent=2))
