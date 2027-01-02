"""Freeze the public surface of ``agentic_pipeline.controller`` (issue #278).

The controller is being split into sibling modules. Everything below must keep
holding while code moves: importable names, the ``Controller`` method set, the
schema text, the ``BEGIN IMMEDIATE`` count, the monkeypatch seams and an
import without side effects.
"""
from __future__ import annotations

import hashlib
import inspect
import subprocess
import sys
import types
from pathlib import Path

import pytest

from agentic_pipeline import controller as ctl

SRC = Path(ctl.__file__).resolve().parent

IMPORTED_NAMES = """
Controller ControllerError DEFAULT_CODEX_ALLOWLIST FEATURE_TRANSITIONS
ProcessSupervisorAttestation SCHEMA_SQL _contract_requires_product_direction
_generated_receipt_paths _git_source_is_current _milestone_evidence_current
_require_safe_receipt_path _worktree_paths_overlap controller_cli_main
evaluate_risk_rubric freeze product_direction_hash read_observed_model_configuration
validate_milestone_dag validate_safe_db_target verify_github_landing
""".split()

CONTROLLER_METHODS = """
_append_journal _build_session_package _check_idempotency _cleaned_receipt_matches
_connect _correction_hash _earliest_ready_milestone _ended_without_a_start _evaluate_release
_has_newer_worktree_lease _has_outbox_rows _historical_worker_receipt
_last_worker_lease _legacy_verifier_history_unknown _migrate_failure_journal_seq _migrate_lease_sequence
_migrate_product_direction_feature _not_own_leftovers _nothing_started _owned_receipt_paths _product_direction_state
_refuse_weakened_protected_set _release_stranded_lease _release_verification _require_active_lease _require_ci_admission
_require_dependency_worktree_current _require_failure_decision_clear
_require_feature_dependencies _require_feature_row _require_known_verifier_history
_require_no_other_worker _require_no_verification_reservation _require_outbox_supervision
_require_product_direction _require_revision _require_spec_verification _require_standing_approval
_require_verified_dependencies _require_verifier_supervision _require_worktree_available
_reserve_verification _resolve_resources_for_lease _run_recorded_verifier _run_reserved_verification
_serialize_feature _start_unaccounted _stop_supervised_writers_for_release _stranded_hold_released _supervised_row_owned
_terminate_supervised_before_txn _uncleared_failure _unfinished_verification _valid_corrections _verification_timeout
_worker_ended _worktree_conflict _writers_terminated acquire_lease approve_contract
approve_product_direction approve_test_correction build_session_package
check_quota_ceilings create_feature dependency_add_blocked
detect_source_or_contract_mutation enqueue_outbox evaluate_demotion evaluate_escalation
evaluate_release expire_leases failure_attempts get_feature get_product_direction
get_telemetry handle_native_compatibility_request interrupted_worker latest_lease_end lease_nothing_started lease_worker_ended list_events list_feature_cards
list_test_corrections
observe_ci plan_retry process_ci_notification reconcile_outbox record_checkpoint
record_dispatch_routing record_failed_attempt record_repair record_review_verdict
record_run_trace_note record_spec_verification record_targeted_verification
record_telemetry record_worker_note recover_interrupted_worker register_owned_resource reject_test_correction
release_stranded_worker_holds request_final_qa
request_milestone_verification request_test_correction resolve_failure_decision
resolve_milestone_routing resolve_unmerged review_evidence run_independent_milestone_verification schedule_next_milestone
set_feature_dependencies spawn_supervised_process submit_release supervised_process_exit_status
update_feature_card
verification_leftovers verify_journal_replay verify_landing verify_milestone_from_worker_claim
worker_leases
""".split()

SCHEMA_SQL_SHA256 = "a4a020e501f4565faef1a26e8694057789997ee08a6ed13274aed2e5a17e80ac"  # g0:allow:secrets sha256 of SCHEMA_SQL, public
BEGIN_IMMEDIATE_COUNT = 47  # +1 (#826): record_worker_note journals its row in its own transaction; +2 (#860): resolve_milestone_routing and record_dispatch_routing write and stamp in one transaction; +1 (#860):_migrate_failure_journal_seq adds its column in its own transaction; +1 (#824): spawn_supervised_process commits the start intent before the process exists; +1 (#789): resolve_unmerged rechecks and journals in one transaction; +1 (#735): release_stranded_worker_holds releases one stranded lease per transaction; +1 (#277): _record_release_outcome journals the merge outcome in its own transaction; +1 (#366): reject_test_correction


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


PATCHED_GLOBALS = ["freeze", "verify_github_landing", "SCHEMA_SQL", "_git_source_is_current",
                   "_milestone_evidence_current"]  # g0:allow:secrets public helper name patched by tests


def _controller_classes():
    """Controller plus every mixin whose methods it inherits (a split moves methods into mixins)."""
    return [c for c in ctl.Controller.__mro__ if c is not object]


@pytest.mark.parametrize("seam", PATCHED_GLOBALS)
def test_patch_seam_is_read_from_the_hub_module(seam, monkeypatch):
    users = []
    for cls in _controller_classes():
        for name, member in vars(cls).items():
            if not isinstance(member, types.FunctionType):
                continue
            for fn in _functions(member):
                if seam in _code_names(fn.__code__):
                    users.append(name)
                    # A patch on agentic_pipeline.controller only takes effect if the method
                    # resolves the name in that module namespace: either its globals are the
                    # hub's, or it reads it as an attribute of a call-time hub import and the
                    # name is not a global of its own module.
                    if fn.__globals__ is vars(ctl):
                        continue
                    assert "_hub" in fn.__code__.co_varnames and seam not in fn.__globals__, (cls.__name__, name)
    assert users, f"no Controller method uses {seam}"
    sentinel = object()
    monkeypatch.setattr(ctl, seam, sentinel)
    assert vars(ctl)[seam] is sentinel


def test_no_method_name_is_defined_twice_across_controller_classes():
    seen: dict[str, str] = {}
    for cls in _controller_classes():
        for name, member in vars(cls).items():
            if name.startswith("__") or not callable(getattr(member, "__func__", member)):
                continue
            assert name not in seen, f"{name} defined on both {seen[name]} and {cls.__name__}"
            seen[name] = cls.__name__


def test_core_mixin_holds_the_core_methods():
    core = {n for n in vars(ctl._CoreMixin) if not n.startswith("__")}
    assert {"_connect", "_append_journal", "_serialize_feature", "list_events", "verify_journal_replay",
            "_check_idempotency", "_migrate_lease_sequence"} <= core


FEATURE_MIXIN_METHODS = """
get_feature review_evidence _product_direction_state get_product_direction list_feature_cards
update_feature_card dependency_add_blocked _has_outbox_rows set_feature_dependencies
record_run_trace_note create_feature approve_contract _require_product_direction
approve_product_direction _require_spec_verification record_spec_verification
_valid_corrections _correction_hash request_test_correction approve_test_correction
reject_test_correction list_test_corrections
_uncleared_failure _require_failure_decision_clear record_failed_attempt plan_retry
resolve_failure_decision failure_attempts
""".split()


def test_features_mixin_holds_the_feature_methods():
    on_mixin = {n for n in vars(ctl._FeaturesMixin) if not n.startswith("__")}
    assert on_mixin == set(FEATURE_MIXIN_METHODS)
    assert not set(FEATURE_MIXIN_METHODS) & set(vars(ctl.Controller))


DISPATCH_MIXIN_METHODS = """
_require_no_other_worker lease_nothing_started
_not_own_leftovers _last_worker_lease _worker_ended lease_worker_ended interrupted_worker
_require_dependency_worktree_current _earliest_ready_milestone schedule_next_milestone
worker_leases record_worker_note
expire_leases acquire_lease _require_active_lease latest_lease_end _historical_worker_receipt
build_session_package _build_session_package record_checkpoint register_owned_resource
spawn_supervised_process supervised_process_exit_status _supervised_row_owned _resolve_resources_for_lease
_terminate_supervised_before_txn _stop_supervised_writers_for_release
_cleaned_receipt_matches _has_newer_worktree_lease recover_interrupted_worker
release_stranded_worker_holds _release_stranded_lease
resolve_milestone_routing record_dispatch_routing record_telemetry get_telemetry
check_quota_ceilings evaluate_escalation evaluate_demotion
""".split()


def test_dispatch_mixin_holds_the_dispatch_methods():
    on_mixin = {n for n in vars(ctl._DispatchMixin) if not n.startswith("__")}
    assert on_mixin == set(DISPATCH_MIXIN_METHODS)
    assert not set(DISPATCH_MIXIN_METHODS) & set(vars(ctl.Controller))


VERIFICATION_MIXIN_METHODS = """
_worktree_conflict _legacy_verifier_history_unknown _require_known_verifier_history
_require_worktree_available _require_no_verification_reservation _reserve_verification
_release_verification _writers_terminated _require_verifier_supervision
_require_verified_dependencies _owned_receipt_paths _stranded_hold_released request_milestone_verification
_start_unaccounted _nothing_started _ended_without_a_start
verify_milestone_from_worker_claim run_independent_milestone_verification
_run_reserved_verification _run_recorded_verifier _unfinished_verification detect_source_or_contract_mutation _refuse_weakened_protected_set
_verification_timeout verification_leftovers
""".split()


def test_verification_mixin_holds_the_verification_methods():
    on_mixin = {n for n in vars(ctl._VerificationMixin) if not n.startswith("__")}
    assert on_mixin == set(VERIFICATION_MIXIN_METHODS)
    assert not set(VERIFICATION_MIXIN_METHODS) & set(vars(ctl.Controller))


CI_MIXIN_METHODS = "_require_ci_admission observe_ci process_ci_notification".split()


def test_ci_mixin_holds_the_ci_methods():
    on_mixin = {n for n in vars(ctl._CIMixin) if not n.startswith("__")}
    assert on_mixin == set(CI_MIXIN_METHODS)
    assert not set(CI_MIXIN_METHODS) & set(vars(ctl.Controller))


RELEASE_MIXIN_METHODS = """
_require_outbox_supervision request_final_qa record_review_verdict record_repair
record_targeted_verification evaluate_release _evaluate_release submit_release
verify_landing resolve_unmerged enqueue_outbox reconcile_outbox handle_native_compatibility_request
_require_standing_approval
""".split()


def test_release_mixin_holds_the_release_methods():
    on_mixin = {n for n in vars(ctl._ReleaseMixin) if not n.startswith("__")}
    assert on_mixin == set(RELEASE_MIXIN_METHODS)
    assert not set(RELEASE_MIXIN_METHODS) & set(vars(ctl.Controller))


def test_controller_class_defines_no_methods_of_its_own():
    own = {n for n, v in vars(ctl.Controller).items()
           if not (n.startswith("__") and n.endswith("__")) and callable(v)}
    assert own == set()
    assert not [n for n, v in vars(ctl.Controller).items() if inspect.isfunction(v)]


def _has_refusal_wrapper(fn) -> bool:
    return any(f.__code__.co_name == "wrapper" and f.__code__.co_filename == ctl.__file__ for f in _functions(fn))


def test_every_public_method_is_wrapped_by_the_refusal_journal():
    # The pre-split set: every public method of Controller, including those now inherited from a mixin.
    public = sorted(n for n in CONTROLLER_METHODS if not n.startswith("_"))
    unwrapped = [n for n in public if not _has_refusal_wrapper(getattr(ctl.Controller, n))]
    assert unwrapped == []


def test_refusal_wrapper_is_applied_once_per_method():
    for cls in _controller_classes():
        for name, member in vars(cls).items():
            if name.startswith("_") or not isinstance(member, types.FunctionType):
                continue
            wrappers = [f for f in _functions(member) if f.__code__.co_name == "wrapper"
                        and f.__code__.co_filename == ctl.__file__]
            assert len(wrappers) <= 1, name


def test_import_has_no_side_effects(tmp_path):
    home = tmp_path / "home"
    work = tmp_path / "work"
    home.mkdir()
    work.mkdir()
    env = {"HOME": str(home), "USERPROFILE": str(home), "PYTHONPATH": str(SRC.parent)}
    proc = subprocess.run(
        [sys.executable, "-B", "-W", "error", "-c", "import agentic_pipeline.controller"],
        cwd=work, env=env, capture_output=True, text=True, timeout=120,
    )
    assert proc.returncode == 0, proc.stderr
    assert proc.stderr == "" and proc.stdout == ""
    assert list(work.iterdir()) == []
    assert list(home.iterdir()) == []
