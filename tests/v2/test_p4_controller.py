"""P4 controller tests: risk-aware Codex routing, quotas, escalation, and telemetry."""
from __future__ import annotations

import json
from pathlib import Path
import tempfile

import pytest

from agentic_pipeline import _controller_dispatch
from agentic_pipeline.controller import (
    Controller,
    ControllerError,
    DEFAULT_CODEX_ALLOWLIST,
    evaluate_risk_rubric,
    read_observed_model_configuration,
)

TEST_REPO = "janne022/agentic-pipeline"  # g0:allow:secrets docs/pipeline-v2/program.md public repository identifier


@pytest.fixture
def disposable_repo():
    with tempfile.TemporaryDirectory() as tmp:
        repo_dir = Path(tmp) / "repo"
        repo_dir.mkdir()
        (repo_dir / ".git").mkdir()
        db_path = Path(tmp) / "controller.db"
        yield repo_dir, db_path


def test_risk_rubric_high_risk_overrides_to_strong_tier():
    # 1. Low risk scores produce economy tier
    low_risk = {
        "cross_system": 1,
        "security_isolation": 0,
        "ui_complexity": 0,
        "evidence_complexity": 1,
    }
    res_low = evaluate_risk_rubric(low_risk, surfaces=["controller"])
    assert res_low["requested_tier"] == "economy"
    assert res_low["red_flags"] == []

    # 2. Moderate risk scores produce standard tier
    mod_risk = {
        "cross_system": 2,
        "security_isolation": 1,
        "ui_complexity": 1,
        "evidence_complexity": 2,
    }
    res_mod = evaluate_risk_rubric(mod_risk, surfaces=["controller"])
    assert res_mod["requested_tier"] == "standard"

    # 3. Security/auth red flag forces strong tier despite low other scores
    sec_risk = {
        "cross_system": 0,
        "security_isolation": 3,
        "ui_complexity": 0,
        "evidence_complexity": 1,
    }
    res_sec = evaluate_risk_rubric(sec_risk, surfaces=["controller", "auth"])
    assert res_sec["requested_tier"] == "strong"
    assert "high_risk_security_isolation" in res_sec["red_flags"]
    assert "Strong tier" in res_sec["rationale"]


def test_codex_only_allowlist_and_unauthorized_provider_fallback_refused(disposable_repo):
    repo_dir, db_path = disposable_repo
    ctrl = Controller(db_path, root=repo_dir)

    ctrl.create_feature(
        "feat-routing",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha="a" * 40,
        idempotency_key="create-feat-routing",
    )

    # Authorized Codex resolution succeeds
    route_res = ctrl.resolve_milestone_routing(
        "feat-routing",
        "M1",
        risk_scores={"cross_system": 3, "security_isolation": 3},
        surfaces=["controller", "auth"],
        idempotency_key="route-m1-valid",
    )
    assert route_res["resolved_provider"] == "openai-codex"
    assert route_res["resolved_model"] == "gpt-6.1-sol"
    assert route_res["requested_tier"] == "strong"

    # Unauthorized provider fallback is strictly refused
    with pytest.raises(ControllerError) as exc_info:
        ctrl.resolve_milestone_routing(
            "feat-routing",
            "M1",
            requested_provider="anthropic",
            requested_model="claude-3-5-sonnet",
            idempotency_key="route-m1-unauth",
        )
    assert exc_info.value.code == "unauthorized_provider"
    assert exc_info.value.category == "SECURITY_INCIDENT"


def test_milestone_user_override_precedence_and_recording(disposable_repo):
    repo_dir, db_path = disposable_repo
    ctrl = Controller(db_path, root=repo_dir)

    ctrl.create_feature(
        "feat-override",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha="a" * 40,
        idempotency_key="create-feat-override",
    )

    # User explicitly overrides to Luna for an otherwise high-risk milestone
    override = {
        "tier": "standard",
        "model": "gpt-6-luna",
        "provider": "openai-codex",
        "reason": "Operator tested Luna on bounded subtask",
    }
    route_res = ctrl.resolve_milestone_routing(
        "feat-override",
        "M1",
        risk_scores={"security_isolation": 3},
        user_override=override,
        idempotency_key="route-override-1",
    )
    assert route_res["resolved_model"] == "gpt-6-luna"
    assert route_res["requested_tier"] == "standard"
    assert route_res["user_override"] is True
    assert "Operator tested Luna" in route_res["rationale"]


def test_observed_model_configuration_read_only():
    cfg = read_observed_model_configuration()
    assert isinstance(cfg, dict)
    assert cfg.get("read_only") is True
    assert "provider" in cfg or "delegation" in cfg or "allowed_models" in cfg


def test_quota_ceiling_yields_checkpoint_decision_never_completion(disposable_repo):
    repo_dir, db_path = disposable_repo
    ctrl = Controller(db_path, root=repo_dir)

    ctrl.create_feature(
        "feat-quota",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha="a" * 40,
        idempotency_key="create-feat-quota",
    )

    # Record usage that exceeds ceiling
    ctrl.record_telemetry(
        "feat-quota",
        milestone_id="M1",
        model="gpt-6.1-sol",
        provider="openai-codex",
        calls=35,
        total_tokens=600_000,
        wall_time_seconds=2000.0,
        dedup_key="quota-event-1",
    )

    ceiling_res = ctrl.check_quota_ceilings(
        "feat-quota",
        "M1",
        ceilings={"max_tokens": 500_000, "max_calls": 30, "max_wall_time_seconds": 1800},
    )
    assert ceiling_res["exceeded"] is True
    assert ceiling_res["action"] == "CHECKPOINT_DECISION"
    assert ceiling_res["completion_allowed"] is False
    assert "never completion" in ceiling_res["reason"].lower()


def test_prolonged_ci_wait_and_timing_refuses_escalation(disposable_repo):
    repo_dir, db_path = disposable_repo
    ctrl = Controller(db_path, root=repo_dir)

    ctrl.create_feature(
        "feat-esc",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha="a" * 40,
        idempotency_key="create-feat-esc",
    )

    # 1. CI wait does NOT escalate
    esc_ci = ctrl.evaluate_escalation("feat-esc", "M1", trigger_event="CI_WAIT")
    assert esc_ci["escalated"] is False
    assert esc_ci["category"] == "ADMINISTRATIVE_WAIT"

    # 2. Quota timing does NOT escalate
    esc_quota = ctrl.evaluate_escalation("feat-esc", "M1", trigger_event="QUOTA_TIMING")
    assert esc_quota["escalated"] is False

    # 3. Rate limit / transient timing does NOT escalate
    esc_rate = ctrl.evaluate_escalation("feat-esc", "M1", trigger_event="RATE_LIMIT")
    assert esc_rate["escalated"] is False


def test_substantive_repeat_defects_escalates_tier(disposable_repo):
    repo_dir, db_path = disposable_repo
    ctrl = Controller(db_path, root=repo_dir)

    ctrl.create_feature(
        "feat-esc-sub",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha="a" * 40,
        idempotency_key="create-feat-esc-sub",
    )

    # Set initial routing to standard
    ctrl.resolve_milestone_routing(
        "feat-esc-sub",
        "M1",
        requested_tier="standard",
        idempotency_key="init-esc-sub",
    )

    # Substantive defect repeat triggers escalation to strong
    esc_res = ctrl.evaluate_escalation(
        "feat-esc-sub",
        "M1",
        trigger_event="SUBSTANTIVE_QA_DEFECT_REPEAT",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
        details={"defect_id": "DEF-1", "repeat_count": 2},
    )
    assert esc_res["escalated"] is True
    assert esc_res["new_tier"] == "strong"
    assert esc_res["resolved_model"] == "gpt-6.1-sol"


def test_escalation_starts_from_the_selection_recorded_last_after_the_clock_went_back(disposable_repo, monkeypatch):
    repo_dir, db_path = disposable_repo
    ctrl = Controller(db_path, root=repo_dir)
    ctrl.create_feature("feat-jump", repository=TEST_REPO, worktree_path=str(repo_dir), branch="main",
                        base_sha="a" * 40, idempotency_key="create-feat-jump")
    for hhmm, tier in (("11:00", "standard"), ("10:00", "economy")):  # the clock went back an hour between them
        monkeypatch.setattr(_controller_dispatch, "_now_iso", lambda hhmm=hhmm: f"2026-12-01T{hhmm}:00+00:00")
        ctrl.resolve_milestone_routing("feat-jump", "M1", requested_tier=tier, idempotency_key=f"route-{tier}")

    res = ctrl.evaluate_escalation("feat-jump", "M1", trigger_event="CONTEXT_INABILITY")
    assert (res["old_tier"], res["new_tier"]) == ("economy", "standard")


def test_telemetry_deduplication_and_no_fabricated_dollars(disposable_repo):
    repo_dir, db_path = disposable_repo
    ctrl = Controller(db_path, root=repo_dir)

    ctrl.create_feature(
        "feat-telem",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha="a" * 40,
        idempotency_key="create-feat-telem",
    )

    # 1. Record event with unknown cost rate -> NOT_MEASURED (never invent dollars!)
    ev1 = ctrl.record_telemetry(
        "feat-telem",
        milestone_id="M1",
        model="gpt-6.1-sol",
        provider="openai-codex",
        calls=2,
        prompt_tokens=1000,
        completion_tokens=200,
        wall_time_seconds=12.5,
        known_cost_dollars=None,
        dedup_key="ev-1-first",
    )
    assert ev1["cost"] == "NOT_MEASURED"

    # 2. Recording with the same dedup_key is deduplicated (idempotent, no double count)
    ev1_dup = ctrl.record_telemetry(
        "feat-telem",
        milestone_id="M1",
        model="gpt-6.1-sol",
        provider="openai-codex",
        calls=2,
        prompt_tokens=1000,
        completion_tokens=200,
        wall_time_seconds=12.5,
        known_cost_dollars=None,
        dedup_key="ev-1-first",
    )
    assert ev1_dup["deduplicated"] is True

    telem = ctrl.get_telemetry("feat-telem")
    assert telem["totals"]["calls"] == 2
    assert telem["totals"]["total_tokens"] == 1200
    assert telem["totals"]["cost"] == "NOT_MEASURED"


def test_status_names_source_contract_milestones_ci_qa_counters_lease_missing_reqs_next_safe_action_cost(disposable_repo):
    repo_dir, db_path = disposable_repo
    ctrl = Controller(db_path, root=repo_dir)

    ctrl.create_feature(
        "feat-status",
        repository=TEST_REPO,
        worktree_path=str(repo_dir),
        branch="main",
        base_sha="a" * 40,
        idempotency_key="create-feat-status",
    )

    st = ctrl.get_feature("feat-status")
    # All required named dimensions in status output
    assert "source" in st
    assert "contract" in st
    assert "milestones" in st
    assert "ci_state" in st
    assert "qa_state" in st
    assert "counters" in st
    assert "active_leases" in st
    assert "missing_requirements" in st
    assert "next_safe_action" in st
    assert "cost" in st
    assert st["next_safe_action"] == "APPROVE_CONTRACT"
    assert st["cost"] == "NOT_MEASURED"


def test_controller_cli_p4_subcommands(disposable_repo):
    from agentic_pipeline.controller import controller_cli_main
    repo_dir, db_path = disposable_repo

    # 1. create feature
    rc = controller_cli_main([
        "--db", str(db_path), "--repo", str(repo_dir),
        "create-feature",
        "--feature", "cli-feat",
        "--repository", TEST_REPO,
        "--worktree", str(repo_dir),
        "--branch", "main",
        "--base-sha", "a" * 40,
        "--idempotency-key", "cli-create",
    ])
    assert rc == 0

    # 2. route milestone via CLI
    rc_route = controller_cli_main([
        "--db", str(db_path), "--repo", str(repo_dir),
        "route-milestone",
        "--feature", "cli-feat",
        "--milestone", "M1",
        "--risk-json", json.dumps({"cross_system": 3, "security_isolation": 3}),
        "--surfaces-json", json.dumps(["controller", "auth"]),
        "--idempotency-key", "cli-route",
    ])
    assert rc_route == 0

    # 3. record telemetry via CLI
    rc_telem = controller_cli_main([
        "--db", str(db_path), "--repo", str(repo_dir),
        "record-telemetry",
        "--feature", "cli-feat",
        "--milestone", "M1",
        "--model", "gpt-6.1-sol",
        "--provider", "openai-codex",
        "--calls", "5",
        "--prompt-tokens", "2000",
        "--completion-tokens", "400",
        "--wall-time", "15.2",
        "--dedup-key", "cli-telem-1",
    ])
    assert rc_telem == 0

    # 4. query telemetry via CLI
    rc_get_telem = controller_cli_main([
        "--db", str(db_path), "--repo", str(repo_dir),
        "telemetry",
        "--feature", "cli-feat",
    ])
    assert rc_get_telem == 0

    # 5. check ceilings via CLI
    rc_ceil = controller_cli_main([
        "--db", str(db_path), "--repo", str(repo_dir),
        "check-ceilings",
        "--feature", "cli-feat",
        "--milestone", "M1",
        "--ceilings-json", json.dumps({"max_tokens": 1000}),
    ])
    assert rc_ceil == 0

    # 6. evaluate escalation via CLI (non-substantive refusal)
    rc_esc = controller_cli_main([
        "--db", str(db_path), "--repo", str(repo_dir),
        "evaluate-escalation",
        "--feature", "cli-feat",
        "--milestone", "M1",
        "--trigger-event", "CI_WAIT",
    ])
    assert rc_esc == 0
