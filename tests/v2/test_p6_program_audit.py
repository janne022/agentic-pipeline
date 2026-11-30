"""P6 chaos/recovery repeat trials, flake classification, escaped-defect tracking, routing benchmark, and full-program contract audit."""
from __future__ import annotations

from pathlib import Path
import tempfile
import pytest
import yaml

from agentic_pipeline.acceptance_executor import digest
from agentic_pipeline.controller import Controller, validate_milestone_dag
from agentic_pipeline.native_adapter import (
    classify_flake_outcomes,
    evaluate_routing_benchmark,
    record_escaped_defect,
    run_chaos_recovery_suite,
)
from agentic_pipeline.testing_contracts import resolve_strategy, validate_contract

ROOT = Path(__file__).resolve().parents[2]


def test_chaos_repeated_recovery_suite():
    with tempfile.TemporaryDirectory() as tmp:
        res = run_chaos_recovery_suite(Path(tmp), iterations=3)
        assert res["ok"] is True
        assert res["iterations"] == 3
        assert res["false_qa_budget_charges"] == 0
        assert res["ci_wait_model_invocations"] == 0
        assert res["duplicate_transition_side_effects"] == 0
        assert res["orphan_processes_remaining"] == 0
        assert res["journal_replay_verified"] is True
        assert len(res["trial_receipts"]) == 3


def test_flake_classification_and_escaped_defect_tracking():
    # 1. Flake classification without source change vs product regression
    flake_res = classify_flake_outcomes(
        scenario_id="evidence-controlled-engineering-delivery;real-postgresql-authorization-and-persistence-are-exercised",
        head_sha="a" * 40,
        runs=[
            {"exit_code": 1, "category": "INFRA_WAIT", "failure": "docker daemon socket timeout"},
            {"exit_code": 0, "category": "PASS", "failure": None},
        ],
        source_changed=False,
    )
    assert flake_res["classification"] == "INFRASTRUCTURE_FLAKE"  # g0:allow:secrets docs/pipeline-v2/operator-runbook.md public flake classification enum
    assert flake_res["waived"] is False
    assert flake_res["requires_clean_rerun"] is True

    prod_res = classify_flake_outcomes(
        scenario_id="evidence-controlled-engineering-delivery;real-postgresql-authorization-and-persistence-are-exercised",
        head_sha="a" * 40,
        runs=[
            {"exit_code": 1, "category": "SOURCE_DEFECT", "failure": "TENANT_READ_ORACLE"},
            {"exit_code": 1, "category": "SOURCE_DEFECT", "failure": "TENANT_READ_ORACLE"},
        ],
        source_changed=False,
    )
    assert prod_res["classification"] == "DETERMINISTIC_REGRESSION"
    assert prod_res["waived"] is False

    # 2. Post-merge escaped defect tracking
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        ctrl = Controller(base / "ctrl.db", root=ROOT)
        ctrl.create_feature(
            "feat-escaped-1",
            repository="janne022/agentic-pipeline",  # g0:allow:secrets docs/pipeline-v2/program.md public repository identifier
            worktree_path=str(base),
            branch="main",
            base_sha="b" * 40,
            idempotency_key="esc-create-1",
        )
        esc = record_escaped_defect(
            ctrl,
            feature_id="feat-escaped-1",
            defect_id="ESC-01",
            severity="high",
            requirement_id="DOD-12",
            model="gpt-6-luna",
            provider="openai-codex",
            description="Post-merge escaped tenancy edge case",
        )
        assert esc["ok"] is True
        assert esc["escaped_defects_total"] == 1
        telem = ctrl.get_telemetry("feat-escaped-1")
        assert telem["totals"]["escaped_defects"] == 1


def test_routing_benchmark_dataset_and_evaluation():
    bench = evaluate_routing_benchmark()
    assert bench["ok"] is True
    assert bench["total_cases"] >= 4
    assert bench["passed_cases"] == bench["total_cases"]
    assert bench["unauthorized_fallbacks"] == 0
    assert bench["fabricated_costs"] == 0
    for row in bench["cases"]:
        assert row["resolved_provider"] in ("openai-codex", "codex")
        assert row["tier_matches_expected"] is True


def test_all_program_contracts_and_skills_enforced():
    delivery_sha = digest((ROOT / "features/pipeline-v2/delivery.feature").read_bytes())
    assert delivery_sha == "16cb4e13a375b014ff6ad2a03785f0cb61777f3c4e36474b5fbfc3ce4ed66f62"  # g0:allow:secrets docs/pipeline-v2/execution-briefs.md public frozen feature digest

    for phase in ("p1", "p2", "p3", "p4", "p5", "p6"):
        c_path = ROOT / "contracts" / f"pipeline-v2-{phase}.yaml"
        assert c_path.is_file(), f"Missing contract {c_path}"
        raw = yaml.safe_load(c_path.read_text(encoding="utf-8"))
        order = validate_milestone_dag(raw)
        assert len(order) >= 1
        assert raw["contract_sha256"] == delivery_sha

    strategy, skills = resolve_strategy(
        ROOT,
        "P6",
        ["domain", "db", "api", "ui", "bdd", "auth", "controller"],
        "high",
        "served-postgresql",
        True,
    )
    assert set(skills) == {
        "foundations",
        "unit",
        "integration",
        "browser-e2e",
        "bdd-acceptance",
        "accessibility",
        "visual-regression",
        "security",
    }
    validate_contract("strategy", strategy)
