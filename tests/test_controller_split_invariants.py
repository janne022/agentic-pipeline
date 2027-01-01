"""Invariants that must survive the controller split (issue #278).

Each frozen list below is deliberate: when a refusal code or journal event type
is added or removed, update the list in the same change so the diff shows it.
"""
from __future__ import annotations

import ast
import inspect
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
    "ci_fix_not_eligible",
    "contract_hash_mismatch",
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
    "landing_approval_not_current",
    "landing_not_submitted",
    "landing_readback_unverified",
    "lease_not_found",
    "lease_worker_may_run",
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
    "release_in_progress",
    "release_merge_unresolved",
    "release_no_unresolved_request",
    "release_not_eligible",
    "release_not_merging",
    "release_pr_merged",
    "release_pr_missing",
    "release_request_stale",
    "release_resolved_unmerged",
    "release_unmerged_unproven",
    "repair_budget_exhausted",
    "repair_change_empty",
    "repair_commits_unreadable",
    "repair_evidence_not_current",
    "repair_lease_required",
    "repair_not_descendant",
    "repair_not_eligible",
    "repair_paths_mismatch",
    "review_ci_not_ready",
    "review_evidence_not_current",
    "review_head_already_reviewed",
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
    "FAILURE_DECISION_RESOLVED",  # g0:allow:secrets #826 public event enum, not a credential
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
    "RELEASE_UNMERGED_RESOLVED",  # g0:allow:secrets #789 public event enum, not a credential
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
    "WORKER_NOTE_RECORDED",  # g0:allow:secrets #826 public event enum, not a credential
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
    calls = 0
    problems: list[str] = []
    for path in _controller_files():
        found, bad = _scan_append_journal_calls(path.read_text(encoding="utf-8"), path.name)
        calls += found
        problems += bad
    assert calls, "expected _append_journal call sites"
    assert not problems, "unrecognised _append_journal event_type forms: " + "; ".join(problems)


def test_every_stamped_write_is_made_inside_a_write_transaction():
    """#860: a stamp taken before the write lock can be earlier than one already journaled, and the run-trace
    report then shows a clock jump that did not happen. Stamps of the INSERTs themselves are read by review."""
    writes = 0
    problems: list[str] = []
    for path in sorted(PKG.rglob("*.py")):
        found, bad = _scan_stamped_writes(path.read_text(encoding="utf-8"), path.name)
        writes += found
        problems += bad
    assert writes >= 35, "the scanner no longer finds the writers"
    assert not problems, ("not in the try block right after a BEGIN IMMEDIATE: " + ", ".join(problems))


_STAMPED_INSERT = re.compile(r"INSERT(?: OR \w+)? INTO (?:journal_events|spec_verifications|failure_attempts|refusals)\b")
# They write on their caller's connection, so the calls to them are checked instead of their bodies.
_WRITE_HELPERS = {("_controller_core.py", "_append_journal"), ("_controller_dispatch.py", "_release_stranded_lease"),
                  ("failure_policy.py", "record")}


def _is_stamped_write(node: ast.AST) -> bool:
    if isinstance(node, ast.Constant):
        return isinstance(node.value, str) and bool(_STAMPED_INSERT.search(node.value))
    if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
        return False
    return node.func.attr in {"_append_journal", "_release_stranded_lease"} or (
        node.func.attr == "record" and ast.unparse(node.func.value) == "failure_policy")


def _scan_stamped_writes(source: str, label: str) -> tuple[int, list[str]]:
    """Return (number of stamped writes outside the helpers, those not under a write transaction)."""
    tree = ast.parse(source)
    inside: set[int] = set()
    for node in ast.walk(tree):
        for block in (getattr(node, name, None) for name in ("body", "orelse", "finalbody")):
            if not isinstance(block, list):
                continue
            for before, stmt in zip(block, block[1:], strict=False):
                if isinstance(stmt, ast.Try) and ast.unparse(before).endswith(".execute('BEGIN IMMEDIATE')"):
                    inside.update(id(n) for part in stmt.body for n in ast.walk(part))
    exempt = {id(n) for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and (label, f.name) in _WRITE_HELPERS
              for n in ast.walk(f)}
    writes = [n for n in ast.walk(tree) if id(n) not in exempt and _is_stamped_write(n)]
    return len(writes), [f"{label}:{n.lineno}" for n in writes if id(n) not in inside]


def test_stamped_write_scanner_accepts_and_refuses_forms():
    locked = 'conn.execute("BEGIN IMMEDIATE")\ntry:\n    {}\nexcept Exception:\n    raise\n'
    for write in ("self._append_journal(conn)", "ctrl._append_journal(conn)", "failure_policy.record(conn)",
                  'conn.execute("INSERT INTO refusals (code) VALUES (?)", row)'):
        assert _scan_stamped_writes(locked.format(write), "x.py") == (1, []), write
        for unlocked in (write, locked.format("pass") + write, locked.format(write).replace(" IMMEDIATE", "")):
            count, problems = _scan_stamped_writes(unlocked, "x.py")
            assert count == 1 and len(problems) == 1, unlocked


_EVENT_TYPE_LITERAL = re.compile(r"[A-Z][A-Z_]+")


def _scan_append_journal_calls(source: str, label: str = "<source>") -> tuple[int, list[str]]:
    """Return (number of self._append_journal calls, problems). Each call must pass event_type as a
    keyword whose value is an upper-case string literal or the name `event_type`."""
    count = 0
    problems: list[str] = []
    for node in ast.walk(ast.parse(source)):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                and node.func.attr == "_append_journal"
                and isinstance(node.func.value, ast.Name) and node.func.value.id == "self"):
            continue
        count += 1
        where = f"{label}:{node.lineno}"
        if any(k.arg is None for k in node.keywords):
            problems.append(f"{where} passes **kwargs")
            continue
        kws = [k for k in node.keywords if k.arg == "event_type"]
        if not kws:
            problems.append(f"{where} has no keyword event_type")
            continue
        value = kws[0].value
        ok = (isinstance(value, ast.Constant) and isinstance(value.value, str)
              and _EVENT_TYPE_LITERAL.fullmatch(value.value)) or (isinstance(value, ast.Name) and value.id == "event_type")
        if not ok:
            problems.append(f"{where} event_type is {ast.unparse(value)}")
    return count, problems


_CONTROLLER_MODULE = "agentic_pipeline.controller"


def _patched_globals_in_source(source: str) -> set[str]:
    """Names of agentic_pipeline.controller globals that a test source patches (AST scan)."""
    tree = ast.parse(source)
    aliases: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            aliases |= {a.asname for a in node.names if a.name == _CONTROLLER_MODULE and a.asname}
        elif isinstance(node, ast.ImportFrom) and node.module == "agentic_pipeline" and node.level == 0:
            aliases |= {a.asname or a.name for a in node.names if a.name == "controller"}
        elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
            call = node.value
            fn = call.func
            if (isinstance(fn, ast.Attribute) and fn.attr == "import_module" or isinstance(fn, ast.Name) and fn.id == "import_module") \
                    and call.args and isinstance(call.args[0], ast.Constant) and call.args[0].value == _CONTROLLER_MODULE:
                aliases |= {t.id for t in node.targets if isinstance(t, ast.Name)}

    def string_target(arg: ast.expr) -> str | None:
        if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
            head, _, tail = arg.value.partition(_CONTROLLER_MODULE + ".")
            if not head and tail and "." not in tail:
                return tail
        return None

    def is_module(expr: ast.expr) -> bool:
        if isinstance(expr, ast.Name):
            return expr.id in aliases
        return isinstance(expr, ast.Attribute) and ast.unparse(expr) == _CONTROLLER_MODULE

    found: set[str] = set()
    for node in ast.walk(tree):
        # `controller.X = ...`, `controller.X += ...`, `del controller.X`
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
            targets = [node.target]
        elif isinstance(node, ast.Delete):
            targets = list(node.targets)
        for t in targets:
            if isinstance(t, ast.Attribute) and is_module(t.value):
                found.add(t.attr)
        if not (isinstance(node, ast.Call) and node.args):
            continue
        fn = node.func
        fname = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
        first = node.args[0]
        if fname in {"setattr", "delattr", "patch"}:
            target = string_target(first)
            if target:
                found.add(target)
        if fname in {"setattr", "delattr", "object"} and isinstance(first, ast.Name) and first.id in aliases \
                and len(node.args) > 1 and isinstance(node.args[1], ast.Constant) and isinstance(node.args[1].value, str):
            # `alias.Controller` / instances are not module globals: only a bare alias as target counts.
            found.add(node.args[1].value)
    return found


def _derive_patched_globals() -> set[str]:
    found: set[str] = set()
    for path in sorted(TESTS.rglob("*.py")):
        if path.name in {"test_controller_import_surface.py", "test_controller_split_invariants.py"}:
            continue
        try:
            source = path.read_text(encoding="utf-8")
            found |= _patched_globals_in_source(source)
        except (SyntaxError, UnicodeDecodeError):
            continue
    return found


def test_patched_globals_scanner_finds_every_form():
    source = '''
import importlib
import agentic_pipeline.controller as a
from agentic_pipeline import controller
from agentic_pipeline import controller as c
from unittest import mock
from unittest.mock import patch
m = importlib.import_module("agentic_pipeline.controller")

def t(monkeypatch):
    monkeypatch.setattr("agentic_pipeline.controller.s1", 1)
    monkeypatch.setattr(a, "s2", 1)
    monkeypatch.setattr(controller, "s3", 1)
    monkeypatch.setattr(c, "s4", 1)
    monkeypatch.setattr(m, "s5", 1)
    mock.patch("agentic_pipeline.controller.s6")
    patch("agentic_pipeline.controller.s7", new=1)
    patch.object(controller, "s8")
    mock.patch.object(a, "s9", 1)
    monkeypatch.setattr(a.Controller, "not_global", 1)
    monkeypatch.setattr(other, "not_alias", 1)
    patch("agentic_pipeline.controller.Controller.method")
'''
    assert _patched_globals_in_source(source) == {f"s{i}" for i in range(1, 10)}


def test_patched_globals_scanner_finds_direct_assignment_forms():
    source = '''
from agentic_pipeline import controller
import agentic_pipeline.controller

controller.a1 = 1
controller.a2 += 1
del controller.a3
agentic_pipeline.controller.a4 = 1
other.not_global = 1
controller.Controller.attr = 1
'''
    assert _patched_globals_in_source(source) == {"a1", "a2", "a3", "a4"}


def test_patched_globals_scanner_ignores_unrelated_patches():
    source = '''
from unittest import mock
from unittest.mock import patch
mock.patch("agentic_pipeline.other.X")
patch.object(thing, "Y")
mock.patch("os.path.exists")
'''
    assert _patched_globals_in_source(source) == set()


def test_patched_globals_scanner_ignores_a_local_named_controller():
    source = '''
def t(tmp):
    controller = Controller(tmp)
    controller.x = 1
    del controller.y
'''
    assert _patched_globals_in_source(source) == set()


def test_append_journal_scanner_accepts_and_refuses_forms():
    padding = "x=1, " * 200  # event_type sits more than 600 characters into the call
    ok = f'self._append_journal(conn, {padding} event_type="FEATURE_CREATED")\nself._append_journal(c, event_type=event_type)'
    assert _scan_append_journal_calls(ok) == (2, [])
    far = ok.splitlines()[0]
    assert far.index("event_type") > 600
    for bad in (
        'self._append_journal(conn, "FEATURE_CREATED")',
        'self._append_journal(conn, event_type=f"X_{y}")',
        'self._append_journal(conn, event_type=other)',
        'self._append_journal(conn, event_type="lower")',
        'self._append_journal(conn, **kwargs)',
        'self._append_journal(conn, **{"event_type": "A_B"})',
    ):
        count, problems = _scan_append_journal_calls(bad)
        assert count == 1 and len(problems) == 1, bad


def _wrapper_tuple_names(source: str) -> list[str]:
    for node in ast.walk(ast.parse(source)):
        if (isinstance(node, ast.For) and isinstance(node.target, ast.Name) and node.target.id == "_cls"
                and isinstance(node.iter, ast.Tuple)):
            return [e.id for e in node.iter.elts if isinstance(e, ast.Name)]
    raise AssertionError("no `for _cls in (...)` wrapper loop found")


def _missing_from_wrapper_tuple(class_names: list[str], tuple_names: list[str]) -> list[str]:
    return [n for n in class_names if n not in tuple_names]


def test_wrapper_tuple_check_reports_a_missing_mixin_by_name():
    source = "for _cls in (_AMixin, Controller):\n    pass\n"
    names = _wrapper_tuple_names(source)
    assert names == ["_AMixin", "Controller"]
    assert _missing_from_wrapper_tuple(["_AMixin", "_BMixin", "Controller"], names) == ["_BMixin"]


def test_every_controller_mixin_with_public_methods_is_in_the_refusal_wrapper_tuple():
    from agentic_pipeline import controller as ctl

    in_tuple = _wrapper_tuple_names((PKG / "controller.py").read_text(encoding="utf-8"))
    defining = [c.__name__ for c in ctl.Controller.__mro__ if c is not object
                and any(not n.startswith("_") and inspect.isfunction(v) for n, v in vars(c).items())]
    assert defining, "no Controller class defines a public function"
    missing = _missing_from_wrapper_tuple(defining, in_tuple)
    assert not missing, (
        f"class(es) {missing} define public methods but are not in the `for _cls in (...)` tuple in "
        "src/agentic_pipeline/controller.py, so their methods skip the refusal journal. Add them to that tuple."
    )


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
