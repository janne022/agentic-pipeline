"""Pipeline 2.0 durable controller, milestone leases, DAG scheduling, and recovery.

Uses stdlib sqlite3 with an append-only event journal, materialized state,
optimistic revision compare-and-swap, idempotency payload binding, canonical
worktree writer leases, independent executor reproduction, and atomic outbox.
Model text and worker-supplied verified flags are never transition authorities.

This module is the hub; the Controller methods live in mixins:
``_controller_base`` constants, schema and helpers; ``_controller_core`` connection, journal and replay;
``_controller_features`` features, contracts, direction, spec verification and failures;
``_controller_dispatch`` scheduling, leases, checkpoints, recovery, routing and quota;
``_controller_verification`` milestone verification; ``_controller_ci`` CI admission and observation;
``_controller_release`` QA, review, repair, release, landing, outbox and native compatibility.
The hub keeps the re-exports, the ``Controller`` composition, the refusal journal and ``controller_cli_main``.
"""
from __future__ import annotations

import functools
import inspect
import json
import logging
from pathlib import Path
import threading
from typing import Any, Callable

from . import spec_verification
from .acceptance_executor import freeze  # noqa: F401  (re-exported: tests patch freeze on this module; _FeaturesMixin reads it via _hub)
from .landing import verify_github_landing  # noqa: F401  (re-exported: tests patch it on this module; _ReleaseMixin reads it via _hub)
from .testing_contracts import (
    ContractError,
    require_boundary,
)


from ._controller_approvals import demanding_roots  # noqa: F401  (public: the belt asks before it starts a reviewer, #794)
from ._controller_ci import _CIMixin
from ._controller_core import _CoreMixin
from ._controller_dispatch import _DispatchMixin
from ._controller_features import _FeaturesMixin
from ._controller_release import AutoMerge, _ReleaseMixin, auto_merge_policy, release_running  # noqa: F401  (for belt)
from ._controller_verification import _VerificationMixin
from ._controller_base import (  # noqa: F401  (re-exported: tests and callers import these from .controller)
    FEATURE_STATES,
    MILESTONE_STATES,
    QA_STATES,
    CI_STATES,
    ERROR_CATEGORIES,
    FEATURE_TRANSITIONS,
    MILESTONE_TRANSITIONS,
    QA_TRANSITIONS,
    CI_TRANSITIONS,
    can_transition_feature,
    can_transition_milestone,
    can_transition_qa,
    can_transition_ci,
    TrustedSupervisor,
    ProcessSupervisorAttestation,
    REQUEST_ACTOR_ROLES,
    MAX_REPAIRS,
    _require_request_actor,
    _require_valid_findings,
    ControllerError,
    canonical_worktree_path,
    VERIFICATION_RESERVATION_TTL,
    _worktree_paths_overlap,
    validate_safe_db_target,
    validate_milestone_dag,
    validate_native_review_metadata,
    SCHEMA_SQL,
    PRODUCT_DIRECTION_FILES,
    product_direction_hash,
    _contract_requires_product_direction,
    product_direction_projection,
    format_product_direction,
    DEFAULT_CODEX_ALLOWLIST,
    evaluate_risk_rubric,
    read_observed_model_configuration,
    _now_iso,
    _is_supervised_metadata,
    _payload_digest,
    _require_current_review_receipt,
    _milestone_evidence_current,
    _traceability_reason,
    _invalidate_stale_milestones,
    _git_source_is_current,
    _generated_receipt_paths,
    _require_safe_receipt_path,
    _ClosingConnection,
)


class Controller(_ReleaseMixin, _CIMixin, _VerificationMixin, _DispatchMixin, _FeaturesMixin, _CoreMixin):
    """Transactional SQLite workflow controller for Pipeline 2.0."""


_REFUSAL_LOG = logging.getLogger(__name__)
_REFUSAL_CALL_DEPTH = threading.local()
_REFUSAL_ACTOR_PARAMS = ("actor_role", "reviewer_role", "reviewer", "approver", "decider", "verifier", "recorded_by")


def _refusal_call_context(signature: inspect.Signature, args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, str | None]:
    """feature_id, milestone_id and actor from a call's arguments; never any other value."""
    try:
        bound = signature.bind(*args, **kwargs).arguments
    except TypeError:
        return {"feature_id": None, "milestone_id": None, "actor": None}

    def text(name: str) -> str | None:
        value = bound.get(name)
        return value[:200] if isinstance(value, str) and value else None

    actor = next((found for found in (text(n) for n in _REFUSAL_ACTOR_PARAMS) if found), None)
    return {"feature_id": text("feature_id"), "milestone_id": text("milestone_id"), "actor": actor}


def _journal_refusal(controller: "Controller", method: str, exc: ControllerError, context: dict[str, str | None]) -> None:
    """Record one refusal in the ``refusals`` side table, in its own short transaction.

    Runs after the method's transaction rolled back. It stores the code, path, category,
    retryable flag, method name, feature, milestone and actor, never ``provided`` or any
    payload value. A failure here is logged and swallowed so the original error survives.
    """
    try:
        with controller._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                conn.execute(
                    "INSERT INTO refusals (occurred_at, code, field_path, category, retryable, method,"
                    " feature_id, milestone_id, actor) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (_now_iso(), exc.code, exc.field_path, exc.category, int(exc.retryable), method,
                     context["feature_id"], context["milestone_id"], context["actor"]))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
    except Exception:
        _REFUSAL_LOG.warning("could not journal refusal %s from %s", exc.code, method, exc_info=True)


def _with_refusal_journal(func: Callable[..., Any]) -> Callable[..., Any]:
    signature = inspect.signature(func)

    @functools.wraps(func)
    def wrapper(self: "Controller", *args: Any, **kwargs: Any) -> Any:
        depth = getattr(_REFUSAL_CALL_DEPTH, "value", 0)
        _REFUSAL_CALL_DEPTH.value = depth + 1
        try:
            return func(self, *args, **kwargs)
        except ControllerError as exc:
            if depth == 0:  # only the outermost public call records, so nested calls count once
                _journal_refusal(self, func.__name__, exc, _refusal_call_context(signature, (self, *args), kwargs))
            raise
        finally:
            _REFUSAL_CALL_DEPTH.value = depth

    return wrapper


for _cls in (_CoreMixin, _FeaturesMixin, _DispatchMixin, _VerificationMixin, _CIMixin, _ReleaseMixin, Controller):  # wrap each public method on the class that defines it
    for _name, _member in list(vars(_cls).items()):
        if not _name.startswith("_") and inspect.isfunction(_member):
            setattr(_cls, _name, _with_refusal_journal(_member))
del _cls, _name, _member


def _write_stdout_bytes(data: bytes) -> None:
    """Write exact bytes to stdout: no added newline, no CRLF translation (the owner signs these bytes)."""
    import sys
    sys.stdout.flush()
    sys.stdout.buffer.write(data)
    sys.stdout.buffer.flush()


def _require_pending_correction(ctrl: "Controller", args: Any) -> None:
    """Read-only precondition of ``approve-test-correction --print-payload``: the same refusals as
    ``approve_test_correction`` (``correction_not_pending``, ``stale_test_correction``), with no write."""
    from . import test_correction
    # Private reads on one connection: the public get_feature/list_test_corrections journal a refusal (a write).
    with ctrl._connect() as conn:
        feature = ctrl._require_feature_row(conn, args.feature)
        corrections = test_correction.list_corrections(conn, args.feature)
    row = next((c for c in corrections if c["correction_id"] == args.correction_id), None)
    if row is None or row["status"] != "REQUESTED":
        raise ControllerError("correction_not_pending", "$.correction_id", "pending correction request",
                              row["status"] if row else None, category="RUN_PROTOCOL_ERROR", retryable=False)
    current = Controller._correction_hash(feature, row["paths"])
    contract = feature["contract_sha256"]
    if (args.contract_hash != contract or row["contract_hash"] != contract
            or args.diff_hash != current or row["diff_hash"] != current):
        raise ControllerError("stale_test_correction", "$.diff_hash", [current, contract],
                              [args.diff_hash, args.contract_hash], category="RUN_PROTOCOL_ERROR", retryable=False,
                              required_action="review the current diff and contract and use their hashes")


def _read_review_report(args: Any) -> tuple[str, str, list]:
    """Head, verdict and defects of ``record-review --report-file``; refuses before any database access."""
    import sys
    from .review_findings import FindingsError, report_to_review

    def refuse(code: str, field: str, what: str) -> ControllerError:
        return ControllerError(code, field, what, None, category="RUN_PROTOCOL_ERROR", retryable=False,
                               required_action=what)

    if args.verdict is not None or args.defects_json is not None:
        raise refuse("report_conflicts_with_verdict", "$.report_file",
                     "use --report-file alone: it gives the verdict and the defects (drop --verdict and --defects-json)")
    limit = 1024 * 1024 + 1
    try:
        if args.report_file == "-":
            data = sys.stdin.buffer.read(limit)
        else:
            with open(args.report_file, "rb") as fh:
                data = fh.read(limit)
    except OSError as exc:
        raise refuse("report_unreadable", "$.report_file", f"cannot read report file: {exc}") from exc
    try:
        head, verdict, defects = report_to_review(data)
    except FindingsError as exc:
        raise refuse("invalid_review_report", "$.report_file", str(exc)) from exc
    if args.head_sha is not None and args.head_sha != head:
        raise refuse("report_head_mismatch", "$.head_sha",
                     f"--head-sha {args.head_sha} differs from the report's HEAD {head}; drop --head-sha or fix it")
    return head, verdict, defects


def _review_parser_class() -> type:
    """Parser of `record-review`: it behaves as before --report-file existed, except that --head-sha and
    --verdict are optional with a report. Abbreviations of --report-file are refused (as unknown options),
    and a missing required option gives argparse's own message, listing every missing option at once."""
    import argparse

    class ReviewParser(argparse.ArgumentParser):
        def _get_option_tuples(self, option_string):
            return [t for t in super()._get_option_tuples(option_string) if t[1] != "--report-file"]

        def _set_required(self, actions, value):
            for action in actions:
                action.required = value

        def error(self, message):  # the usage line of an error shows the options as required again
            self._set_required(getattr(self, "_relaxed", ()), True)
            super().error(message)

        def parse_known_args(self, args=None, namespace=None):
            required = [a for a in self._actions if a.required]
            self._relaxed = required
            self._set_required(required, False)
            try:
                ns, extras = super().parse_known_args(args, namespace)
            finally:
                self._set_required(required, True)
                self._relaxed = ()
            missing = [a for a in required if getattr(ns, a.dest) is None
                       and not (ns.report_file is not None and a.dest in ("head_sha", "verdict"))]
            if missing:
                self.error("the following arguments are required: " + ", ".join("/".join(a.option_strings) for a in missing))
            return ns, extras

    return ReviewParser


def controller_cli_main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for `apipe controller <subcommand>`."""
    import argparse
    import subprocess
    import sys
    import yaml

    parser = argparse.ArgumentParser(prog="apipe controller")
    parser.add_argument(
        "--db",
        type=Path,
        default=Path(".apipe/artifacts/pipeline-v2/controller.db"),
        help="path to controller SQLite database",
    )
    parser.add_argument("--repo", type=Path, default=Path("."), help="pipeline root path")
    sub = parser.add_subparsers(dest="subcommand", required=True)

    p_init = sub.add_parser("create-feature", help="create a new feature record")
    p_init.add_argument("--feature", required=True)
    p_init.add_argument("--repository", required=True)
    p_init.add_argument("--worktree", required=True)
    p_init.add_argument("--branch", required=True)
    p_init.add_argument("--base-sha", required=True)
    p_init.add_argument("--idempotency-key", required=True)

    p_deps = sub.add_parser("set-dependencies", help="set draft feature dependencies (omit --depends-on to clear)")
    p_deps.add_argument("--feature", required=True)
    p_deps.add_argument("--depends-on", action="append", default=[])
    p_deps.add_argument("--expected-revision", type=int, required=True)
    p_deps.add_argument("--idempotency-key", required=True)

    p_app = sub.add_parser("approve-contract", help="validate and approve a feature contract")
    p_app.add_argument("--feature", required=True)
    p_app.add_argument("--contract-file", type=Path, required=True)
    p_app.add_argument("--expected-revision", type=int, required=True)
    p_app.add_argument("--approver", default="planner")
    p_app.add_argument("--idempotency-key", required=True)

    p_sv = sub.add_parser("record-spec-verification", help="record an independent spec-verification verdict (name is not authenticated)")
    p_sv.add_argument("--feature", required=True)
    p_sv.add_argument("--verifier", required=True)
    p_sv.add_argument("--planner", required=True)
    p_sv.add_argument("--contract-hash", required=True)
    p_sv.add_argument("--verdict", required=True, choices=list(spec_verification.VERDICTS))
    p_sv.add_argument("--finding", action="append", dest="findings", default=[])

    p_rtc = sub.add_parser("request-test-correction",
                           help="file a correction request for protected tests (name is not authenticated)")
    p_rtc.add_argument("--feature", required=True)
    p_rtc.add_argument("--requester", required=True)
    p_rtc.add_argument("--reason", required=True)
    p_rtc.add_argument("--path", action="append", dest="paths", required=True, help="protected test path (repeatable)")
    p_rtc.add_argument("--case-id", action="append", dest="case_ids", default=[])
    p_rtc.add_argument("--diff-hash", default=None,
                       help="hash of the proposed diff of --path; default: the current diff")

    p_atc = sub.add_parser("approve-test-correction",
                           help="approve a correction request; the approver must differ from requester and workers")
    p_atc.add_argument("--feature", required=True)
    p_atc.add_argument("--correction-id", type=int, required=True)
    p_atc.add_argument("--approver", required=True)
    p_atc.add_argument("--diff-hash", required=True, help="hash of the diff you reviewed")
    p_atc.add_argument("--contract-hash", required=True, help="hash of the contract you reviewed")
    p_atc.add_argument("--signature-file", default=None, help="SSH signature, when approvals.require_signature lists test_correction")
    p_atc.add_argument("--print-payload", action="store_true",
                       help="print the canonical payload to sign (read only; refused when the request is stale) and exit")

    p_rjc = sub.add_parser("reject-test-correction", help="reject a pending correction request")
    p_rjc.add_argument("--feature", required=True)
    p_rjc.add_argument("--correction-id", type=int, required=True)
    p_rjc.add_argument("--decider", required=True)
    p_rjc.add_argument("--reason", required=True)

    p_ltc = sub.add_parser("list-test-corrections", help="read-only list of a feature's test-correction requests")
    p_ltc.add_argument("--feature", required=True)
    p_ltc.add_argument("--open", action="store_true", dest="open_only", help="only requests awaiting a decision")

    p_status = sub.add_parser("status", help="get current feature state and journal replay check")
    p_status.add_argument("--feature", required=True)

    p_pds = sub.add_parser("product-direction-status", help="read-only product-direction checkpoint state")
    p_pds.add_argument("--feature", required=True)
    p_pds.add_argument("--json", action="store_true", help="print JSON instead of text")

    p_pda = sub.add_parser("approve-product-direction",
                           help="record a product-direction approval (name is not authenticated)")
    p_pda.add_argument("--feature", required=True)
    p_pda.add_argument("--approver", required=True)
    p_pda.add_argument("--requester", required=True)
    p_pda.add_argument("--artifact-hash", required=True)

    p_sched = sub.add_parser("schedule", help="schedule earliest ready milestone")
    p_sched.add_argument("--feature", required=True)
    p_sched.add_argument("--expected-revision", type=int, required=True)
    p_sched.add_argument("--idempotency-key", required=True)

    p_lease = sub.add_parser("acquire-lease", help="acquire exclusive canonical worktree lease")
    p_lease.add_argument("--feature", required=True)
    p_lease.add_argument("--milestone", required=True)
    p_lease.add_argument("--worker", required=True)
    p_lease.add_argument("--run-id", required=True)
    p_lease.add_argument("--expected-revision", type=int, required=True)
    p_lease.add_argument("--ttl", type=int, default=1800)
    p_lease.add_argument("--idempotency-key", required=True)

    p_exp = sub.add_parser("expire-leases", help="expire leases past TTL")
    p_exp.add_argument("--now-epoch", type=float, default=None)

    p_pkg = sub.add_parser("session-package", help="build pinned session package for a milestone")
    p_pkg.add_argument("--feature", required=True)
    p_pkg.add_argument("--milestone", required=True)

    p_reqv = sub.add_parser("request-verification", help="worker requests milestone verification")
    p_reqv.add_argument("--feature", required=True)
    p_reqv.add_argument("--milestone", required=True)
    p_reqv.add_argument("--lease-id", required=True)
    p_reqv.add_argument("--head-sha", required=True)
    p_reqv.add_argument("--summary", required=True)
    p_reqv.add_argument("--expected-revision", type=int, required=True)
    p_reqv.add_argument("--idempotency-key", required=True)

    p_ver = sub.add_parser("verify-milestone", help="independently execute and verify milestone")
    p_ver.add_argument("--feature", required=True)
    p_ver.add_argument("--milestone", required=True)
    p_ver.add_argument("--layer", required=True)
    p_ver.add_argument("--environment", required=True)
    p_ver.add_argument("--case-id", action="append", dest="case_ids", required=True)
    p_ver.add_argument("--expected-revision", type=int, required=True)
    p_ver.add_argument("--idempotency-key", required=True)
    p_ver.add_argument("command_argv", nargs=argparse.REMAINDER)

    p_rec = sub.add_parser("recover-worker", help="recover interrupted worker and preserve dirty work")
    p_rec.add_argument("--feature", required=True)
    p_rec.add_argument("--milestone", required=True)
    p_rec.add_argument("--lease-id", required=True)
    p_rec.add_argument("--outcome", required=True)
    p_rec.add_argument("--expected-revision", type=int, required=True)
    p_rec.add_argument("--idempotency-key", required=True)

    p_qa = sub.add_parser("request-qa", help="check pre-QA admission eligibility")
    p_qa.add_argument("--feature", required=True)
    p_qa.add_argument("--head-sha", required=True)
    p_qa.add_argument("--pr", type=int, default=None)
    p_qa.add_argument("--ci-state", default=None)
    p_qa.add_argument("--artifacts-json", default=None)
    p_qa.add_argument("--expected-revision", type=int, required=True)
    p_qa.add_argument("--idempotency-key", required=True)

    p_mut = sub.add_parser("invalidate-mutation", help="invalidate evidence after source or contract mutation")
    p_mut.add_argument("--feature", required=True)
    p_mut.add_argument("--head-sha", required=True)
    p_mut.add_argument("--contract-sha256", default=None)
    p_mut.add_argument("--expected-revision", type=int, required=True)
    p_mut.add_argument("--idempotency-key", required=True)

    p_res = sub.add_parser("register-resource", help="register owned resource on active lease")
    p_res.add_argument("--feature", required=True)
    p_res.add_argument("--milestone", required=True)
    p_res.add_argument("--lease-id", required=True)
    p_res.add_argument("--resource-type", required=True)
    p_res.add_argument("--resource-id", required=True)

    p_bcheck = sub.add_parser("check-boundary", help="validate required vs observed testing boundary")
    p_bcheck.add_argument("--required", required=True)
    p_bcheck.add_argument("--observed", required=True)

    p_dbcheck = sub.add_parser("check-db-target", help="validate safe disposable database target")
    p_dbcheck.add_argument("--target", required=True)

    p_pci = sub.add_parser("process-ci", help="process CI notification")
    p_pci.add_argument("--feature", required=True)
    p_pci.add_argument("--head-sha", required=True)
    p_pci.add_argument("--ci-state", required=True)
    p_pci.add_argument("--expected-revision", type=int, default=None)
    p_pci.add_argument("--idempotency-key", required=True)

    p_obs = sub.add_parser(
        "observe-ci",
        help="run the ci_verdict observer for the feature's exact head and admit CI SUCCESS "
             "with an in-process credential (Linux only; process-ci SUCCESS is refused)")
    p_obs.add_argument("--feature", required=True)
    p_obs.add_argument("--pr", type=int, required=True)

    p_rrev = sub.add_parser("record-review", help="record review verdict")
    p_rrev.add_argument("--feature", required=True)
    p_rrev.__class__ = _review_parser_class()
    p_rrev.add_argument("--head-sha", required=True, help="not needed with --report-file; must then equal the report's HEAD")
    p_rrev.add_argument("--verdict", required=True, help="not needed with --report-file")
    p_rrev.add_argument("--report-file", default=None,
                        help="final message of qa-judge (the `apipe ticket check-report --role qa-judge` format; "
                             "- reads stdin): gives head, verdict and defects; excludes --verdict and --defects-json")
    p_rrev.add_argument("--reviewer", required=True)
    p_rrev.add_argument("--reviewer-role", default="independent_reviewer")
    p_rrev.add_argument("--author", default=None)
    p_rrev.add_argument("--defects-json", default=None)
    p_rrev.add_argument("--visual-json", default=None)
    p_rrev.add_argument("--review-url", default=None)
    p_rrev.add_argument("--expected-revision", type=int, default=None)
    p_rrev.add_argument("--idempotency-key", required=True)
    p_rrev.add_argument("--signature-file", default=None,
                        help="ssh-keygen -Y sign signature (namespace apipe-approval); required when "
                             "approvals.require_signature lists review_verdict")
    p_rrev.add_argument("--print-payload", action="store_true",
                        help="print the canonical payload to sign for this verdict and exit")

    p_rrep = sub.add_parser("record-repair", help="record repair on cited defects")
    p_rrep.add_argument("--feature", required=True)
    p_rrep.add_argument("--old-head-sha", required=True)
    p_rrep.add_argument("--new-head-sha", required=True)
    p_rrep.add_argument("--repair-diff", required=True,
                        help="description of the repair; the controller reads the real diff from git and records its sha256")
    p_rrep.add_argument("--affected-path", action="append", dest="affected_paths", required=True,
                        help="repo-relative POSIX path; repeat until the set equals the paths changed between "
                             "--old-head-sha and --new-head-sha (checked in the feature worktree)")
    p_rrep.add_argument("--cited-defect", action="append", dest="cited_defects", required=True)
    p_rrep.add_argument("--defects-json", default=None, help="structured findings (list) for this repair")
    p_rrep.add_argument("--expected-revision", type=int, default=None)
    p_rrep.add_argument("--idempotency-key", required=True)

    p_rtar = sub.add_parser("verify-targeted", help="record targeted verification")
    p_rtar.add_argument("--feature", required=True)
    p_rtar.add_argument("--head-sha", required=True)
    p_rtar.add_argument("--reviewer", required=True)
    p_rtar.add_argument("--original-reviewer", default=None, help="deprecated; ignored as authority")
    p_rtar.add_argument("--passed", action="store_true", default=False)
    p_rtar.add_argument("--metadata-json", default=None)
    p_rtar.add_argument("--defects-json", default=None,
                        help="the defects (list) of a failed verification; a further repair needs them")
    p_rtar.add_argument("--expected-revision", type=int, default=None)
    p_rtar.add_argument("--idempotency-key", required=True)
    p_rtar.add_argument("--signature-file", default=None,
                        help="ssh-keygen -Y sign signature (namespace apipe-approval); required when "
                             "approvals.require_signature lists review_verdict")
    p_rtar.add_argument("--print-payload", action="store_true",
                        help="print the canonical payload to sign for this verification and exit")

    p_eval = sub.add_parser("evaluate-release", help="evaluate release eligibility")
    p_eval.add_argument("--feature", required=True)
    p_eval.add_argument("--expected-head-sha", required=True)
    p_eval.add_argument("--pr-json", default=None)

    p_srel = sub.add_parser("submit-release", help="merge via merge-exec when release.enabled is true in .apipe/pipeline.yaml; otherwise refused with release_disabled")
    p_srel.add_argument("--feature", required=True)
    p_srel.add_argument("--expected-head-sha", required=True)
    p_srel.add_argument("--expected-revision", type=int, default=None)
    p_srel.add_argument("--idempotency-key", required=True)

    p_land = sub.add_parser("verify-landing", help="verify landing on target branch: of a MERGING feature, or of a "
                                                 "QA_APPROVED one whose pull request was merged by hand")
    p_land.add_argument("--feature", required=True)
    p_land.add_argument("--landing-sha", required=True)
    p_land.add_argument("--target-branch", default="main")
    p_land.add_argument("--expected-present", action="append", dest="expected_files_present", default=None)
    p_land.add_argument("--expected-deleted", action="append", dest="expected_files_deleted", default=None)
    p_land.add_argument("--expected-revision", type=int, default=None)
    p_land.add_argument("--idempotency-key", required=True)

    p_res = sub.add_parser("resolve-unmerged", help="return a MERGING feature to QA_APPROVED after reads of the PR show its merge did not happen")
    p_res.add_argument("--feature", required=True)
    p_res.add_argument("--expected-revision", type=int, required=True)
    p_res.add_argument("--approver", required=True)
    p_res.add_argument("--idempotency-key", required=True)

    p_route = sub.add_parser("route-milestone", help="resolve authorized model routing for milestone")
    p_route.add_argument("--feature", required=True)
    p_route.add_argument("--milestone", required=True)
    p_route.add_argument("--risk-json", default=None)
    p_route.add_argument("--tier", default=None)
    p_route.add_argument("--model", default=None)
    p_route.add_argument("--provider", default=None)
    p_route.add_argument("--surfaces-json", default=None)
    p_route.add_argument("--override-json", default=None)
    p_route.add_argument("--rationale", default=None)
    p_route.add_argument("--idempotency-key", default=None)

    p_trec = sub.add_parser("record-telemetry", help="record telemetry event")
    p_trec.add_argument("--feature", required=True)
    p_trec.add_argument("--milestone", default=None)
    p_trec.add_argument("--model", default="gpt-6-luna")
    p_trec.add_argument("--provider", default="openai-codex")
    p_trec.add_argument("--calls", type=int, default=1)
    p_trec.add_argument("--prompt-tokens", type=int, default=0)
    p_trec.add_argument("--completion-tokens", type=int, default=0)
    p_trec.add_argument("--total-tokens", type=int, default=None)
    p_trec.add_argument("--wall-time", type=float, default=0.0)
    p_trec.add_argument("--cost", type=float, default=None)
    p_trec.add_argument("--retries-admin", type=int, default=0)
    p_trec.add_argument("--retries-sub", type=int, default=0)
    p_trec.add_argument("--human-interventions", type=int, default=0)
    p_trec.add_argument("--first-pass-verified", action="store_true", default=None)
    p_trec.add_argument("--first-pass-qa", action="store_true", default=None)
    p_trec.add_argument("--escaped-defects", type=int, default=0)
    p_trec.add_argument("--landed-outcome", action="store_true", default=False)
    p_trec.add_argument("--dedup-key", required=True)

    p_telem = sub.add_parser("telemetry", help="get aggregated telemetry")
    p_telem.add_argument("--feature", required=True)

    p_eesc = sub.add_parser("evaluate-escalation", help="evaluate model escalation on trigger event")
    p_eesc.add_argument("--feature", required=True)
    p_eesc.add_argument("--milestone", required=True)
    p_eesc.add_argument("--trigger-event", required=True)
    p_eesc.add_argument("--details-json", default=None)

    p_ceil = sub.add_parser("check-ceilings", help="check quota/time/token ceilings for milestone")
    p_ceil.add_argument("--feature", required=True)
    p_ceil.add_argument("--milestone", required=True)
    p_ceil.add_argument("--ceilings-json", default=None)

    args = parser.parse_args(argv)
    review_report: tuple[str, str, list] | None = None
    if args.subcommand == "record-review":
        if args.report_file is not None:
            try:
                review_report = _read_review_report(args)
            except ControllerError as exc:
                print(json.dumps({"ok": False, "error": exc.to_dict()}, sort_keys=True), file=sys.stderr)
                return 1
    # Linux only: other platforms get no supervisor, so verify-milestone keeps
    # refusing with verification_supervision_unsupported (#276).
    from .process_supervisor import ProcessSupervisor
    supervisor = ProcessSupervisor() if sys.platform.startswith("linux") else None
    ctrl = Controller(args.db, root=args.repo, process_supervisor=supervisor)
    try:
        if args.subcommand == "create-feature":
            out = ctrl.create_feature(
                args.feature,
                repository=args.repository,
                worktree_path=args.worktree,
                branch=args.branch,
                base_sha=args.base_sha,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "set-dependencies":
            out = ctrl.set_feature_dependencies(args.feature, dependencies=args.depends_on,
                                                expected_revision=args.expected_revision,
                                                idempotency_key=args.idempotency_key)
        elif args.subcommand == "record-spec-verification":
            out = ctrl.record_spec_verification(args.feature, verifier=args.verifier, planner=args.planner,
                                                contract_hash=args.contract_hash, verdict=args.verdict, findings=args.findings)
        elif args.subcommand == "approve-contract":
            contract_data = yaml.safe_load(args.contract_file.read_text(encoding="utf-8"))
            out = ctrl.approve_contract(
                args.feature,
                contract=contract_data,
                expected_revision=args.expected_revision,
                approver=args.approver,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "request-test-correction":
            diff_hash = args.diff_hash
            if diff_hash is None:
                from .test_correction import correction_diff_hash
                feature = ctrl.get_feature(args.feature)
                try:
                    diff_hash = correction_diff_hash(feature["canonical_worktree"], feature["base_sha"], args.paths)
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    raise ControllerError("invalid_correction_scope", "$.paths", "diffable paths", str(exc)) from exc
            out = ctrl.request_test_correction(args.feature, requester=args.requester, reason=args.reason,
                                               paths=args.paths, case_ids=args.case_ids, diff_hash=diff_hash)
        elif args.subcommand == "approve-test-correction":
            if args.print_payload:
                from ._controller_approvals import payload_for
                _require_pending_correction(ctrl, args)  # read only; never helps sign a stale request
                _write_stdout_bytes(payload_for(ctrl.root, "test_correction", feature_id=args.feature,
                                                correction_id=args.correction_id, diff_hash=args.diff_hash,
                                                contract_hash=args.contract_hash, signer=args.approver.strip()))
                return 0
            signature = Path(args.signature_file).read_text(encoding="utf-8") if args.signature_file else None
            out = ctrl.approve_test_correction(args.feature, args.correction_id, approver=args.approver,
                                               diff_hash=args.diff_hash, contract_hash=args.contract_hash,
                                               signature=signature)
        elif args.subcommand == "reject-test-correction":
            out = ctrl.reject_test_correction(args.feature, args.correction_id, decider=args.decider, reason=args.reason)
        elif args.subcommand == "list-test-corrections":
            out = {"feature_id": args.feature,
                   "corrections": ctrl.list_test_corrections(args.feature, open_only=args.open_only)}
        elif args.subcommand == "status":
            out = ctrl.get_feature(args.feature)
            out["journal_replay_verified"] = ctrl.verify_journal_replay(args.feature)
            out["product_direction"] = ctrl.get_product_direction(args.feature)
        elif args.subcommand == "product-direction-status":
            pd = ctrl.get_product_direction(args.feature)
            if not args.json:
                print(format_product_direction(pd))
                return 0
            out = pd
        elif args.subcommand == "approve-product-direction":
            out = ctrl.approve_product_direction(args.feature, approver=args.approver, requester=args.requester,
                                                 artifact_hash=args.artifact_hash)
        elif args.subcommand == "schedule":
            out = ctrl.schedule_next_milestone(
                args.feature,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "acquire-lease":
            out = ctrl.acquire_lease(
                args.feature,
                args.milestone,
                worker_id=args.worker,
                run_id=args.run_id,
                expected_revision=args.expected_revision,
                ttl_seconds=args.ttl,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "expire-leases":
            out = {"expired_leases": ctrl.expire_leases(now_epoch=args.now_epoch)}
        elif args.subcommand == "session-package":
            out = ctrl.build_session_package(args.feature, args.milestone)
        elif args.subcommand == "request-verification":
            out = ctrl.request_milestone_verification(
                args.feature,
                args.milestone,
                lease_id=args.lease_id,
                head_sha=args.head_sha,
                summary=args.summary,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "verify-milestone":
            cmd = list(args.command_argv)
            if cmd and cmd[0] == "--":
                cmd = cmd[1:]
            out = ctrl.run_independent_milestone_verification(
                args.feature,
                args.milestone,
                command_argv=cmd,
                case_ids=args.case_ids,
                layer=args.layer,
                environment=args.environment,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "recover-worker":
            out = ctrl.recover_interrupted_worker(
                args.feature,
                args.milestone,
                lease_id=args.lease_id,
                outcome=args.outcome,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "request-qa":
            arts = json.loads(args.artifacts_json) if args.artifacts_json else None
            out = ctrl.request_final_qa(
                args.feature,
                head_sha=args.head_sha,
                pr_number=args.pr,
                ci_state=args.ci_state,
                artifacts=arts,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "invalidate-mutation":
            out = ctrl.detect_source_or_contract_mutation(
                args.feature,
                current_head_sha=args.head_sha,
                current_contract_sha256=args.contract_sha256,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "register-resource":
            out = ctrl.register_owned_resource(
                args.feature,
                args.milestone,
                lease_id=args.lease_id,
                resource_type=args.resource_type,
                resource_id=args.resource_id,
            )
        elif args.subcommand == "check-boundary":
            boundary_map = {
                "integration": "integration",
                "unit": "unit",
                "PostgreSQL RLS": "postgresql-rls",
                "mocked database": "mock-db",
                "real-served browser E2E": "real-served-browser",
                "frontend preview": "frontend-preview",
                "live external OAuth": "live-oauth",
                "synthetic session": "synthetic-session",
            }
            req = str(boundary_map.get(args.required, args.required) or "")
            obs = str(boundary_map.get(args.observed, args.observed) or "")
            try:
                require_boundary(req, obs)
            except ContractError as exc:
                raise ControllerError(
                    exc.code,
                    exc.field_path,
                    exc.expected_schema,
                    obs,
                    category="ACCEPTANCE_GAP",
                    retryable=False,
                    required_action="supply evidence from the required real testing boundary",
                ) from exc
            out = {"ok": True, "required": req, "observed": obs}
        elif args.subcommand == "check-db-target":
            out = {"ok": True, "database": validate_safe_db_target(args.target)}
        elif args.subcommand == "observe-ci":
            out = ctrl.observe_ci(args.feature, pr_number=args.pr)
        elif args.subcommand == "process-ci":
            out = ctrl.process_ci_notification(
                args.feature,
                head_sha=args.head_sha,
                ci_state=args.ci_state,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "record-review":
            defects = json.loads(args.defects_json) if args.defects_json else None
            visual = json.loads(args.visual_json) if args.visual_json else None
            if review_report is not None:
                args.head_sha, args.verdict, defects = review_report
            if args.print_payload:
                from ._controller_approvals import demanding_roots, payload_for
                roots = demanding_roots("review_verdict", root=ctrl.root,
                                        worktree=ctrl.get_feature(args.feature)["canonical_worktree"])
                _write_stdout_bytes(payload_for((roots or [ctrl.root])[0], "review_verdict", feature_id=args.feature,
                                                head_sha=args.head_sha, verdict=args.verdict, findings=defects or [],
                                                signer=args.reviewer.strip()))
                return 0
            signature = Path(args.signature_file).read_text(encoding="utf-8") if args.signature_file else None
            out = ctrl.record_review_verdict(
                args.feature,
                head_sha=args.head_sha,
                verdict=args.verdict,
                reviewer=args.reviewer,
                reviewer_role=args.reviewer_role,
                author=args.author,
                defects=defects,
                visual_evidence=visual,
                review_url=args.review_url,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
                signature=signature,
            )
        elif args.subcommand == "record-repair":
            out = ctrl.record_repair(
                args.feature,
                old_head_sha=args.old_head_sha,
                new_head_sha=args.new_head_sha,
                repair_diff=args.repair_diff,
                affected_paths=args.affected_paths,
                cited_defects=args.cited_defects,
                defects=json.loads(args.defects_json) if args.defects_json else None,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "verify-targeted":
            meta = json.loads(args.metadata_json) if args.metadata_json else None
            targeted_defects = json.loads(args.defects_json) if args.defects_json else None
            if args.print_payload:
                from ._controller_approvals import demanding_roots, payload_for
                feature = ctrl.get_feature(args.feature)
                roots = demanding_roots("targeted_verification", root=ctrl.root,
                                        worktree=feature["canonical_worktree"])
                _write_stdout_bytes(payload_for(
                    (roots or [ctrl.root])[0], "targeted_verification", feature_id=args.feature,
                    head_sha=args.head_sha, contract_sha256=feature["contract_sha256"],
                    verdict="APPROVED" if args.passed else "DEFECTS_FOUND", signer=args.reviewer.strip(),
                    findings=targeted_defects))
                return 0
            out = ctrl.record_targeted_verification(
                args.feature,
                head_sha=args.head_sha,
                reviewer=args.reviewer,
                original_reviewer=args.original_reviewer,
                passed=args.passed,
                defects=targeted_defects,
                metadata=meta,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
                signature=Path(args.signature_file).read_text(encoding="utf-8") if args.signature_file else None,
            )
        elif args.subcommand == "evaluate-release":
            pr_snap = json.loads(args.pr_json) if args.pr_json else None
            out = ctrl.evaluate_release(
                args.feature,
                expected_head_sha=args.expected_head_sha,
                pr_snapshot=pr_snap,
            )
        elif args.subcommand == "submit-release":
            out = ctrl.submit_release(
                args.feature,
                expected_head_sha=args.expected_head_sha,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "verify-landing":
            out = ctrl.verify_landing(
                args.feature,
                landing_sha=args.landing_sha,
                target_branch=args.target_branch,
                expected_files_present=args.expected_files_present,
                expected_files_deleted=args.expected_files_deleted,
                expected_revision=args.expected_revision,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "resolve-unmerged":
            out = ctrl.resolve_unmerged(args.feature, expected_revision=args.expected_revision,
                                        approver=args.approver, idempotency_key=args.idempotency_key)
        elif args.subcommand == "route-milestone":
            risk = json.loads(args.risk_json) if args.risk_json else None
            surfaces = json.loads(args.surfaces_json) if args.surfaces_json else None
            user_override = json.loads(args.override_json) if args.override_json else None
            out = ctrl.resolve_milestone_routing(
                args.feature,
                args.milestone,
                risk_scores=risk,
                requested_tier=args.tier,
                requested_model=args.model,
                requested_provider=args.provider,
                surfaces=surfaces,
                user_override=user_override,
                rationale=args.rationale,
                idempotency_key=args.idempotency_key,
            )
        elif args.subcommand == "record-telemetry":
            out = ctrl.record_telemetry(
                args.feature,
                milestone_id=args.milestone,
                model=args.model,
                provider=args.provider,
                calls=args.calls,
                prompt_tokens=args.prompt_tokens,
                completion_tokens=args.completion_tokens,
                total_tokens=args.total_tokens,
                wall_time_seconds=args.wall_time,
                known_cost_dollars=args.cost,
                retries_administrative=args.retries_admin,
                retries_substantive=args.retries_sub,
                human_interventions=args.human_interventions,
                first_pass_verified=args.first_pass_verified,
                first_pass_qa=args.first_pass_qa,
                escaped_defects=args.escaped_defects,
                landed_outcome=args.landed_outcome,
                dedup_key=args.dedup_key,
            )
        elif args.subcommand == "telemetry":
            out = ctrl.get_telemetry(args.feature)
        elif args.subcommand == "evaluate-escalation":
            details = json.loads(args.details_json) if args.details_json else None
            out = ctrl.evaluate_escalation(
                args.feature,
                args.milestone,
                trigger_event=args.trigger_event,
                details=details,
            )
        elif args.subcommand == "check-ceilings":
            ceilings = json.loads(args.ceilings_json) if args.ceilings_json else None
            out = ctrl.check_quota_ceilings(
                args.feature,
                args.milestone,
                ceilings=ceilings,
            )
        else:
            return 2
        print(json.dumps(out, sort_keys=True))
        return 0
    except ControllerError as exc:
        print(json.dumps({"ok": False, "error": exc.to_dict()}, sort_keys=True), file=sys.stderr)
        return 1
    finally:
        if supervisor is not None:
            supervisor.close()

