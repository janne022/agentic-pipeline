"""Invariants that must survive the controller split (issue #278).

Each frozen list below is deliberate: when a refusal code or journal event type
is added or removed, update the list in the same change so the diff shows it.
"""
from __future__ import annotations

import re
from pathlib import Path

from agentic_pipeline import run_trace

from test_controller_import_surface import PATCHED_GLOBALS

REPO = Path(__file__).resolve().parents[1]
PKG = REPO / "src" / "agentic_pipeline"
TESTS = REPO / "tests"


def _controller_files() -> list[Path]:
    return [PKG / "controller.py", *sorted(PKG.glob("_controller_*.py"))]


def _controller_text() -> str:
    return "\n".join(p.read_text(encoding="utf-8") for p in _controller_files())


FROZEN_REFUSAL_CODES = [
    "approval_signature_invalid",
    "approval_signature_required",
    "approval_signer_mismatch",
    "approval_signers_modified",
    "artifact_verification_failed",
    "contract_not_approved",
    "correction_not_pending",
    "demotion_refused",
    "dependency_edit_not_allowed",
    "dependency_outbox_exists",
    "dirty_worktree_cannot_verify",
    "duplicate_depends_on",
    "duplicate_milestone_id",
    "empty_completion_summary",
    "environment_mismatch",
    "failure_decision_open",
    "failure_lease_active",
    "feature_already_exists",
    "feature_dependencies_unverified",
    "feature_dependency_cycle",
    "feature_not_found",
    "frozen_oracle_modified",
    "idempotency_payload_conflict",
    "illegal_feature_transition",
    "illegal_milestone_transition",
    "invalid_actor_role",
    "invalid_affected_paths",
    "invalid_approver",
    "invalid_base_sha",
    "invalid_ci_state",
    "invalid_cited_defects",
    "invalid_command_argv",
    "invalid_contract",
    "invalid_correction_scope",
    "invalid_depends_on",
    "invalid_description",
    "invalid_feature_dependencies",
    "invalid_feature_id",
    "invalid_field",
    "invalid_finding",
    "invalid_head_sha",
    "invalid_landing_path",
    "invalid_landing_sha",
    "invalid_layer",
    "invalid_metadata",
    "invalid_milestone",
    "invalid_milestone_id",
    "invalid_recovery_outcome",
    "invalid_repair_diff",
    "invalid_repair_heads",
    "invalid_requires_product_direction",
    "invalid_resource_type",
    "invalid_reviewer",
    "invalid_run_id",
    "invalid_title",
    "invalid_verdict",
    "invalid_verification_field",
    "invalid_worker_id",
    "invalid_worktree_path",
    "landing_not_submitted",
    "landing_readback_unverified",
    "lease_not_found",
    "milestone_dag_cycle",
    "milestone_dependency_unsatisfied",
    "milestone_not_found",
    "missing_field",
    "missing_idempotency_key",
    "missing_required_cases",
    "missing_verification_object",
    "no_failure_decision_open",
    "oracle_failure_without_cases",
    "original_reviewer_mismatch",
    "outbox_idempotency_conflict",
    "outbox_supervision_unsupported",
    "process_supervision_unavailable",
    "product_direction_artifacts_missing",
    "product_direction_hash_mismatch",
    "product_direction_unapproved",
    "protected_set_weakened",
    "qa_budget_exhausted",
    "release_config_invalid",
    "release_disabled",
    "release_merge_unresolved",
    "release_not_eligible",
    "release_pr_missing",
    "repair_budget_exhausted",
    "repair_evidence_not_current",
    "repair_not_eligible",
    "review_ci_not_ready",
    "review_not_eligible",
    "self_approval_refused",
    "self_resolution_refused",
    "self_review_rejected",
    "spec_verification_not_applicable",
    "spec_verification_required",
    "spec_verifier_not_independent",
    "stale_ci_head",
    "stale_ci_receipt",
    "stale_dependency_receipt",
    "stale_dependency_worktree",
    "stale_landing_evidence",
    "stale_lease_receipt",
    "stale_or_fenced_lease",
    "stale_qa_admission",
    "stale_recovery_receipt",
    "stale_repair_receipt",
    "stale_review_head",
    "stale_review_receipt",
    "stale_revision",
    "stale_schedule_receipt",
    "stale_spec_verification",
    "stale_test_correction",
    "stale_verification_head",
    "stale_verification_receipt",
    "stale_worker_receipt",
    "supervised_metadata_reserved",
    "supervised_resource_conflict",
    "unauthorized_model",
    "unauthorized_provider",
    "unauthorized_reviewer",
    "unknown_milestone_dependency",
    "unknown_native_action",
    "unknown_repair_defect",
    "unsafe_database_target",
    "unsupported_landing_checks",
    "untrusted_worker_evidence",
    "verification_command_failed",
    "verification_lease_active",
    "verification_source_changed",
    "verification_supervision_unsupported",
    "verification_writer_active",
    "worker_termination_unverified",
    "worktree_history_unknown",
    "worktree_lease_busy",
    "worktree_verification_in_progress",
    "worktree_writer_unverified",
]

FROZEN_EVENT_TYPES = [
    "BLOCKED_EXTERNAL",
    "CI_NOTIFICATION_PROCESSED",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "CONTRACT_APPROVED",
    "EVIDENCE_INVALIDATED_BY_MUTATION",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "FEATURE_CARD_UPDATED",
    "FEATURE_CREATED",
    "FEATURE_DEPENDENCIES_UPDATED",
    "FINAL_QA_ELIGIBLE",
    "FINAL_QA_REFUSED",
    "LANDING_VERIFIED",
    "MILESTONE_CHECKPOINTED",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "MILESTONE_LEASE_ACQUIRED",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "MILESTONE_LEASE_EXPIRED",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "MILESTONE_SCHEDULED",
    "MILESTONE_VERIFIED",
    "MODEL_DISPATCH_ROUTED",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "MODEL_ROUTED",
    "PRODUCT_DIRECTION_APPROVED",  # g0:allow:secrets #369 public event enum, not a credential
    "RELEASE_MERGED",
    "RELEASE_MERGE_REFUSED",
    "RELEASE_MERGE_REQUESTED",
    "REPAIR_RECORDED",
    "REQUEST_MILESTONE_VERIFICATION",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "REVIEW_APPROVED",
    "REVIEW_INCONCLUSIVE",
    "RUN_EXITED_WITHOUT_TERMINAL",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "RUN_TRACE_NOTE",
    "SUBSTANTIVE_DEFECT_RECORDED",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "TARGETED_VERIFICATION_FAILED",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "TARGETED_VERIFICATION_RECORDED",  # g0:allow:secrets docs/pipeline-v2/program.md public event enum, not a credential
    "TEST_CORRECTION_APPROVED",  # g0:allow:secrets #279 signed-approval event, not a credential
    "TEST_CORRECTION_REJECTED",  # g0:allow:secrets #366 public event enum, not a credential
    "TEST_CORRECTION_REQUESTED",  # g0:allow:secrets #366 public event enum, not a credential
]


def test_refusal_codes_are_frozen():
    actual = run_trace.defined_refusal_codes()
    assert actual == sorted(FROZEN_REFUSAL_CODES), (
        "refusal codes changed (split must not add or drop any). If intentional, update FROZEN_REFUSAL_CODES "
        f"deliberately. added={sorted(set(actual) - set(FROZEN_REFUSAL_CODES))} "
        f"removed={sorted(set(FROZEN_REFUSAL_CODES) - set(actual))}"
    )


def test_emitted_event_types_are_frozen():
    text = _controller_text()
    actual = sorted(set(re.findall(r'event_type\s*=\s*"([A-Z][A-Z_]+)"', text)))
    assert actual == sorted(FROZEN_EVENT_TYPES), (
        "emitted event types changed. If intentional, update FROZEN_EVENT_TYPES deliberately "
        f"(and run_trace.EVENT_STATIONS). added={sorted(set(actual) - set(FROZEN_EVENT_TYPES))} "
        f"removed={sorted(set(FROZEN_EVENT_TYPES) - set(actual))}"
    )


def test_every_append_journal_call_uses_a_known_event_type_form():
    """The regex above sees `event_type="X"` literals and `event_type = "X"` assignments. Any other form
    passed to _append_journal (positional, f-string, other variable) would escape it, so refuse them."""
    text = _controller_text()
    calls = list(re.finditer(r"self\._append_journal\(", text))
    assert calls, "expected _append_journal call sites"
    for m in calls:
        window = text[m.end():m.end() + 600]
        kw = re.search(r"\bevent_type\s*=\s*([^,\n]+),", window)
        assert kw, f"_append_journal call without keyword event_type near: {window[:120]!r}"
        value = kw.group(1).strip()
        assert re.fullmatch(r'"[A-Z][A-Z_]+"(\s*#.*)?|event_type', value), f"unrecognised event_type form: {value!r}"


_PATCH_STR = re.compile(r"""setattr\(\s*["']agentic_pipeline\.controller\.(\w+)["']""")
_ALIAS_BINDS = [
    re.compile(r"import\s+agentic_pipeline\.controller\s+as\s+(\w+)"),
    re.compile(r"from\s+agentic_pipeline\s+import\s+(?:[\w\s,]*,\s*)?controller\s+as\s+(\w+)"),
    re.compile(r"(\w+)\s*=\s*importlib\.import_module\(\s*[\"']agentic_pipeline\.controller[\"']\s*\)"),
]


def _derive_patched_globals() -> set[str]:
    found: set[str] = set()
    for path in sorted(TESTS.rglob("*.py")):
        if path.name in {"test_controller_import_surface.py", "test_controller_split_invariants.py"}:
            continue
        text = path.read_text(encoding="utf-8")
        found.update(_PATCH_STR.findall(text))
        aliases = {a for rx in _ALIAS_BINDS for a in rx.findall(text)}
        for alias in aliases:
            # `alias.Controller` / instances are not module globals: only a bare alias as target counts.
            found.update(re.findall(rf"""setattr\(\s*{re.escape(alias)}\s*,\s*["'](\w+)["']""", text))
    return found


def test_patched_controller_globals_are_listed_in_import_surface():
    derived = _derive_patched_globals()
    assert {"freeze", "verify_github_landing"} <= derived, f"scanner no longer finds known patches: {sorted(derived)}"
    missing = derived - set(PATCHED_GLOBALS)
    assert not missing, (
        "tests patch agentic_pipeline.controller globals that tests/test_controller_import_surface.py "
        f"PATCHED_GLOBALS does not cover: {sorted(missing)}"
    )


# Every src/ or scripts/ file that names controller.py by path, with why. A new path-based consumer
# must be reviewed (does it need the _controller_*.py modules too?) and added here.
CONTROLLER_PY_PATH_ALLOWLIST = {
    "src/agentic_pipeline/_controller_base.py": "docstring: provenance note for code moved out of controller.py",
    "src/agentic_pipeline/_controller_core.py": "docstring: provenance note for code moved out of controller.py",
    "src/agentic_pipeline/run_trace.py": "defined_refusal_codes reads controller.py plus _controller_*.py (comment and docstring mention it)",
    "src/agentic_pipeline/acceptance_executor.py": "freeze digests controller.py and _controller_*.py as frozen harness",
}


def test_controller_py_path_consumers_are_reviewed():
    found = {
        p.relative_to(REPO).as_posix()
        for root in (REPO / "src", REPO / "scripts")
        for p in root.rglob("*")
        if p.is_file() and p.suffix in {".py", ".sh", ".mjs", ".js", ".ts", ".yaml", ".yml", ".json", ".toml"}
        and "controller.py" in p.read_text(encoding="utf-8", errors="replace")
    }
    new = found - set(CONTROLLER_PY_PATH_ALLOWLIST)
    stale = set(CONTROLLER_PY_PATH_ALLOWLIST) - found
    assert not new, f"new path-based consumer(s) of controller.py: review for the _controller_*.py split, then allowlist: {sorted(new)}"
    assert not stale, f"allowlist entries that no longer name controller.py; remove them: {sorted(stale)}"
