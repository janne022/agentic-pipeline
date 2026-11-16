"""Freeze the public surface of ``hermes_pipeline.controller`` (issue #278).

The controller is being split into sibling modules. Everything below must keep
holding while code moves: importable names, the ``Controller`` method set, the
schema text, the ``BEGIN IMMEDIATE`` count, the two monkeypatch seams and an
import without side effects.
"""
from __future__ import annotations

import hashlib
import subprocess
import sys
import types
from pathlib import Path

import pytest

from hermes_pipeline import controller as ctl

SRC = Path(ctl.__file__).resolve().parent

IMPORTED_NAMES = [
    "Controller",
    "ControllerError",
    "DEFAULT_CODEX_ALLOWLIST",
    "FEATURE_TRANSITIONS",
    "ProcessSupervisorAttestation",
    "SCHEMA_SQL",
    "_contract_requires_product_direction",
    "_generated_receipt_paths",
    "_require_safe_receipt_path",
    "_worktree_paths_overlap",
    "controller_cli_main",
    "evaluate_risk_rubric",
    "product_direction_hash",
    "read_observed_model_configuration",
    "validate_milestone_dag",
    "validate_safe_db_target",
    "freeze",
    "verify_github_landing",
]

CONTROLLER_METHODS = [
    "_append_journal",
    "_build_session_package",
    "_check_idempotency",
    "_cleaned_receipt_matches",
    "_connect",
    "_correction_hash",
    "_earliest_ready_milestone",
    "_evaluate_release",
    "_has_newer_worktree_lease",
    "_has_outbox_rows",
    "_historical_worker_receipt",
    "_legacy_verifier_history_unknown",
    "_migrate_lease_sequence",
    "_migrate_product_direction_feature",
    "_owned_receipt_paths",
    "_product_direction_state",
    "_release_verification",
    "_require_active_lease",
    "_require_ci_admission",
    "_require_dependency_worktree_current",
    "_require_failure_decision_clear",
    "_require_feature_dependencies",
    "_require_feature_row",
    "_require_known_verifier_history",
    "_require_no_verification_reservation",
    "_require_outbox_supervision",
    "_require_product_direction",
    "_require_revision",
    "_require_spec_verification",
    "_require_verified_dependencies",
    "_require_verifier_supervision",
    "_require_worktree_available",
    "_reserve_verification",
    "_resolve_resources_for_lease",
    "_run_reserved_verification",
    "_serialize_feature",
    "_stop_supervised_writers_for_release",
    "_supervised_row_owned",
    "_terminate_supervised_before_txn",
    "_uncleared_failure",
    "_valid_corrections",
    "_worktree_conflict",
    "_writers_terminated",
    "acquire_lease",
    "approve_contract",
    "approve_product_direction",
    "approve_test_correction",
    "build_session_package",
    "check_quota_ceilings",
    "create_feature",
    "dependency_add_blocked",
    "detect_source_or_contract_mutation",
    "enqueue_outbox",
    "evaluate_demotion",
    "evaluate_escalation",
    "evaluate_release",
    "expire_leases",
    "failure_attempts",
    "get_feature",
    "get_product_direction",
    "get_telemetry",
    "handle_native_compatibility_request",
    "list_events",
    "list_feature_cards",
    "observe_ci",
    "plan_retry",
    "process_ci_notification",
    "reconcile_outbox",
    "record_checkpoint",
    "record_dispatch_routing",
    "record_failed_attempt",
    "record_repair",
    "record_review_verdict",
    "record_spec_verification",
    "record_targeted_verification",
    "record_telemetry",
    "recover_interrupted_worker",
    "register_owned_resource",
    "request_final_qa",
    "request_milestone_verification",
    "request_test_correction",
    "resolve_failure_decision",
    "resolve_milestone_routing",
    "run_independent_milestone_verification",
    "schedule_next_milestone",
    "set_feature_dependencies",
    "spawn_supervised_process",
    "submit_release",
    "update_feature_card",
    "verify_journal_replay",
    "verify_landing",
    "verify_milestone_from_worker_claim",
]

SCHEMA_SQL_SHA256 = "6251a49aeacf0f6f7c85a023a170176b7fa2d187bf91e533a41aef3f708339ae"
BEGIN_IMMEDIATE_COUNT = 36


@pytest.mark.parametrize("name", IMPORTED_NAMES)
def test_imported_name_resolves(name):
    assert hasattr(ctl, name), name


def test_controller_method_set_is_frozen():
    assert sorted(n for n in dir(ctl.Controller) if not n.startswith("__")) == CONTROLLER_METHODS


def test_schema_sql_is_frozen():
    assert hashlib.sha256(ctl.SCHEMA_SQL.encode()).hexdigest() == SCHEMA_SQL_SHA256


def test_begin_immediate_count_is_frozen():
    files = [SRC / "controller.py", *sorted(SRC.glob("_controller_*.py"))]
    assert sum(f.read_text(encoding="utf-8").count("BEGIN IMMEDIATE") for f in files) == BEGIN_IMMEDIATE_COUNT


def _code_names(code: types.CodeType) -> set[str]:
    names = set(code.co_names)
    for const in code.co_consts:
        if isinstance(const, types.CodeType):
            names |= _code_names(const)
    return names


def _functions(fn):
    """The function itself plus functions it closes over (conftest wraps approve_contract)."""
    yield fn
    for cell in fn.__closure__ or ():
        inner = cell.cell_contents
        if isinstance(inner, types.FunctionType):
            yield from _functions(inner)


@pytest.mark.parametrize("seam", ["freeze", "verify_github_landing"])
def test_patch_seam_is_read_from_the_hub_module(seam, monkeypatch):
    users = []
    for name, member in vars(ctl.Controller).items():
        if not isinstance(member, types.FunctionType):
            continue
        for fn in _functions(member):
            if seam in _code_names(fn.__code__):
                users.append(name)
                # A patch on hermes_pipeline.controller only takes effect if the
                # method resolves globals in that very module namespace.
                assert fn.__globals__ is vars(ctl), name
    assert users, f"no Controller method uses {seam}"
    sentinel = object()
    monkeypatch.setattr(ctl, seam, sentinel)
    assert vars(ctl)[seam] is sentinel


def test_import_has_no_side_effects(tmp_path):
    home = tmp_path / "home"
    work = tmp_path / "work"
    home.mkdir()
    work.mkdir()
    env = {"HOME": str(home), "USERPROFILE": str(home), "PYTHONPATH": str(SRC.parent),
           "PYTHONDONTWRITEBYTECODE": "1"}
    proc = subprocess.run(
        [sys.executable, "-W", "error", "-c", "import hermes_pipeline.controller"],
        cwd=work, env=env, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == "" and proc.stdout == ""
    assert list(work.iterdir()) == []
    assert list(home.iterdir()) == []
