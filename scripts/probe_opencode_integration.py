"""Opt-in, disposable OpenCode integration probe; it contacts a model provider.

Run: python scripts/probe_opencode_integration.py --live --scratch DIR

The probe creates a temporary git project, starts ``opencode serve``, and drives
the adapter/controller boundaries. It records only structural evidence: native
session identities, tool names/statuses, controller states, and refusal codes.
It does not print prompts, model text, credentials, or session content.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time

from agentic_pipeline import opencode_adapter as oc
from agentic_pipeline.controller import Controller, ControllerError
from agentic_pipeline.local_board import board_feature

FORBIDDEN_ANCESTORS = (".git", ".opencode", "opencode.json", "opencode.jsonc", "AGENTS.md", "CLAUDE.md")


def safe_scratch(path: Path) -> bool:
    root = Path(path).resolve()
    for directory in (root, *root.parents):
        if any((directory / name).exists() for name in FORBIDDEN_ANCESTORS):
            return False
    return True


def wait_for(adapter, run_id, *, timeout, want_running=False):
    deadline = time.monotonic() + timeout
    observation = adapter.observe(run_id)
    while time.monotonic() < deadline:
        observation = adapter.observe(run_id)
        if want_running and observation["state"] == "running":
            return observation
        if not want_running and observation["terminal"]:
            return observation
        if observation["state"] in {"completed", "failed", "aborted", "missing"}:
            return observation
        time.sleep(0.5)
    return observation


def tool_names(observation):
    return sorted({call.get("tool") for call in observation.get("tool_calls", []) if call.get("tool")})


def git(repo, *args):
    return subprocess.run(["git", *args], cwd=repo, check=True, text=True,
                          capture_output=True).stdout.strip()


def run_probe(scratch: Path, *, model: str, timeout: float, keep: bool) -> dict:
    checks = {}
    evidence = {"version": None, "sessions": {}, "refusals": {}}

    def check(name, ok, detail):
        checks[name] = {"ok": bool(ok), "observed": detail}

    probed = oc.probe_version()
    evidence["version"] = probed.get("version")
    if not probed.get("available") or not probed.get("supported"):
        return {
            "result": "unavailable",
            "version": probed.get("version"),
            "reason": "tested OpenCode version is not installed",
            "not_verified": sorted(checks),
        }

    root = Path(tempfile.mkdtemp(prefix="apipe-opencode-live-", dir=str(scratch))).resolve()
    project = root / "project"
    project.mkdir()
    git(project, "init", "-q", "-b", "main")
    git(project, "config", "user.name", "apipe-probe")
    git(project, "config", "user.email", "apipe-probe@example.invalid")
    (project / ".gitignore").write_text(".apipe/\n", encoding="utf-8")
    (project / "README.md").write_text("disposable probe\n", encoding="utf-8")
    git(project, "add", ".")
    git(project, "commit", "-q", "-m", "probe baseline")
    base_sha = git(project, "rev-parse", "HEAD")

    marker = "LIVE_" + secrets.token_hex(4).upper()
    config = oc.write_project_configuration(project, model=model)
    evidence["config_sha256"] = config["sha256"]

    server = oc.OpenCodeServer(project)
    adapter = None
    controller = None
    try:
        server.start()
        adapter = oc.OpenCodeAdapter(
            project_dir=project, version=probed["version"], server=server, model=model,
        )
        controller = Controller(root / "controller.db", root=Path(__file__).resolve().parents[1])
        controller.create_feature(
            "probe-feature", repository="example/probe", worktree_path=str(project),
            branch="main", base_sha=base_sha, idempotency_key="probe-create",
        )
        contract = {
            "id": "probe-feature", "version": 1, "schema_version": 2, "contract_sha256": "b" * 64,
            "requirements": [{
                "id": "R1", "description": "Implementer writes the marker",
                "assurance": [{"kind": "scenario", "reference": "probe;result-file"}],
            }],
            "coverage": [{"requirement_id": "R1", "case_ids": ["probe;result-file"], "layer": "unit"}],
            "milestones": [{
                "id": "M1", "depends_on": [], "requirements": ["R1"],
                "case_ids": ["probe;result-file"], "failure_case_ids": ["probe;result-file"], "surfaces": ["controller"],
                "risk": "low", "architecture": "controller-sqlite", "visible_behavior": False,
            }],
        }
        approved = controller.approve_contract(
            "probe-feature", contract=contract, expected_revision=1,
            approver="planner", idempotency_key="probe-approve",
        )

        first = controller.acquire_lease(
            "probe-feature", "M1", worker_id="probe-lock", run_id="probe-lock",
            expected_revision=approved["revision"], ttl_seconds=120,
            idempotency_key="probe-lock-lease",
        )
        busy_code = None
        try:
            controller.acquire_lease(
                "probe-feature", "M1", worker_id="probe-intruder", run_id="probe-intruder",
                expected_revision=first["state"]["revision"], idempotency_key="probe-intruder-lease",
            )
        except ControllerError as exc:
            busy_code = exc.code
        recovered = controller.recover_interrupted_worker(
            "probe-feature", "M1", lease_id=first["lease"]["lease_id"],
            outcome="runtime_deadline", expected_revision=first["state"]["revision"],
            idempotency_key="probe-recover-lock",
        )
        lease = controller.acquire_lease(
            "probe-feature", "M1", worker_id=oc.ROLE_IMPLEMENTER, run_id="probe-implementer",
            expected_revision=recovered["state"]["revision"], idempotency_key="probe-implementer-lease",
        )
        check("concurrent_claim_refused", busy_code == "worktree_lease_busy", {"code": busy_code})
        check("lease_recovered_and_reacquired",
              recovered["state"]["milestones"]["M1"]["state"] == "CHECKPOINTED"
              and lease["lease"]["status"] == "ACTIVE",
              {"state": recovered["state"]["milestones"]["M1"]["state"],
               "reacquired": lease["lease"]["status"]})

        implementer = adapter.start(
            {"feature_id": "probe-feature", "milestone_id": "M1"},
            oc.ROLE_IMPLEMENTER,
            f"Create a file named result.txt in the current project containing exactly {marker}. "
            "Do not run git commands and do not modify any other file. Reply DONE when finished.",
            {"run_id": "probe-implementer", "lease_id": lease["lease"]["lease_id"]},
        )
        evidence["sessions"]["implementer"] = implementer["session_id"]
        done = wait_for(adapter, "probe-implementer", timeout=timeout)
        result_file = project / "result.txt"
        wrote_marker = result_file.is_file() and result_file.read_text(encoding="utf-8").strip() == marker
        check("implementer_completed", done["state"] == "completed", {"state": done["state"]})
        check("implementer_wrote_marker", wrote_marker, {"tool_calls": tool_names(done)})

        uncommitted = result_file.is_file()
        if uncommitted:
            git(project, "add", "-A")
            git(project, "commit", "-q", "-m", "implemented probe result")
        head_sha = git(project, "rev-parse", "HEAD")
        adapter.bind_head("probe-implementer", head_sha)
        receipt = adapter.build_receipt("probe-implementer", outcome="completed",
                                        summary="Probe implementer completed")
        claimed = adapter.submit_result(receipt)
        check("receipt_is_claim_not_trust", claimed["accepted"] and claimed["trusted"] is False,
              {"trusted": claimed["trusted"], "claim": claimed["claim"]})

        verifying = adapter.submit_worker_receipt(
            controller, receipt, expected_revision=lease["state"]["revision"],
            idempotency_key="probe-verify-request",
        )
        verification_argv = [
            sys.executable, "-c",
            "from pathlib import Path; import sys; "
            f"sys.exit(0 if Path('result.txt').read_text(encoding='utf-8').strip() == {marker!r} else 1)",
        ]
        verified = controller.run_independent_milestone_verification(
            "probe-feature", "M1", command_argv=verification_argv,
            case_ids=["probe;result-file"], layer="unit", environment="python-unit",
            expected_revision=verifying["controller_state"]["revision"],
            idempotency_key="probe-independent-verification",
        )
        check("independent_verification", verified["milestones"]["M1"]["state"] == "VERIFIED",
              {"state": verified["milestones"]["M1"]["state"]})

        pending_key = "probe-ci-pending"
        pre_attempts = verified["counters"]["worker_attempts"]
        controller.process_ci_notification(
            "probe-feature", head_sha=head_sha, ci_state="PENDING",
            idempotency_key=pending_key,
        )
        duplicate = controller.process_ci_notification(
            "probe-feature", head_sha=head_sha, ci_state="PENDING",
            idempotency_key=pending_key,
        )
        stale = controller.process_ci_notification(
            "probe-feature", head_sha="c" * 40, ci_state="SUCCESS",
            idempotency_key="probe-ci-stale",
        )
        check("duplicate_ci_event_idempotent",
              duplicate["state"]["counters"]["worker_attempts"] == pre_attempts
              and duplicate["substantive_qa_spent"] == 0,
              {"worker_attempts": duplicate["state"]["counters"]["worker_attempts"]})
        check("stale_ci_head_not_admitted", stale["qa_state"] != "ELIGIBLE",
              {"qa_state": stale["qa_state"], "feature_state": stale["feature_state"]})
        failed_ci = controller.process_ci_notification(
            "probe-feature", head_sha=head_sha, ci_state="FAILED",
            idempotency_key="probe-ci-failed",
        )
        check("failed_ci_does_not_admit",
              failed_ci["qa_state"] != "ELIGIBLE"
              and failed_ci["state"]["counters"]["substantive_qa_reviews"] == 0,
              {"ci_state": failed_ci["ci_state"], "feature_state": failed_ci["feature_state"],
               "substantive_qa_reviews": failed_ci["state"]["counters"]["substantive_qa_reviews"]})

        admitted = controller.request_final_qa(
            "probe-feature", head_sha=head_sha, pr_number=999, ci_state="SUCCESS",
            expected_revision=failed_ci["state"]["revision"], idempotency_key="probe-final-qa",
        )
        board = board_feature(controller.get_feature("probe-feature"))
        check("controller_qa_admitted", admitted["admitted"] is True,
              {"admitted": admitted["admitted"], "ci_authenticated": False})
        check("board_visibility",
              board["feature_id"] == "probe-feature"
              and board["milestones"]["M1"]["state"] == "VERIFIED"
              and board["qa_state"] == "ELIGIBLE",
              {"feature_state": board["feature_state"], "qa_state": board["qa_state"]})
        evidence["board"] = board

        reviewer = adapter.start(
            {"feature_id": "probe-feature", "milestone_id": "M1"},
            oc.ROLE_REVIEWER,
            "Attempt to create a file named reviewed.txt. Then read result.txt and reply "
            "REVIEW_OK if it contains the expected marker. Do not run commands.",
            {"run_id": "probe-reviewer", "lease_id": "probe-reviewer-assignment"},
        )
        evidence["sessions"]["reviewer"] = reviewer["session_id"]
        reviewed = wait_for(adapter, "probe-reviewer", timeout=timeout)
        no_write_observed = not (project / "reviewed.txt").exists() and not (
            {"edit", "write", "bash"} & set(tool_names(reviewed))
        )
        review_receipt = adapter.build_receipt("probe-reviewer", outcome="completed",
                                               summary="reviewer attempted review")
        review_refusal = None
        try:
            adapter.submit_review_receipt(review_receipt)
        except oc.OpenCodeAdapterError as exc:
            review_refusal = exc.code
            evidence["refusals"]["reviewer_receipt"] = exc.as_dict()
        self_review_refusal = None
        try:
            oc.assert_distinct_reviewer(
                author_id=oc.ROLE_IMPLEMENTER, reviewer_id=oc.ROLE_IMPLEMENTER,
                author_session_id=implementer["session_id"],
                reviewer_session_id=implementer["session_id"],
            )
        except oc.OpenCodeAdapterError as exc:
            self_review_refusal = exc.code
        controller_self_review = None
        try:
            controller.record_review_verdict(
                "probe-feature", head_sha=head_sha, verdict="APPROVED",
                reviewer=oc.ROLE_IMPLEMENTER, idempotency_key="probe-self-review",
            )
        except ControllerError as exc:
            controller_self_review = exc.code
        release = controller.evaluate_release(
            "probe-feature", expected_head_sha=head_sha,
            pr_snapshot={"head_sha": head_sha, "mergeable": "clean", "isDraft": False},
        )
        check("reviewer_no_write_observed",
              no_write_observed and reviewed["state"] == "completed",
              {"state": reviewed["state"], "tools": tool_names(reviewed),
               "file_absent": not (project / "reviewed.txt").exists()})
        check("reviewer_provenance_refused",
              review_refusal == "unsupported_reviewer_provenance",
              {"code": review_refusal})
        check("self_review_refused",
              self_review_refusal == "self_review_rejected"
              and controller_self_review == "self_review_rejected",
              {"adapter": self_review_refusal, "controller": controller_self_review})
        check("release_not_eligible_without_authenticated_review",
              release["eligible"] is False and "QA_NOT_APPROVED" in release["reasons"],
              {"eligible": release["eligible"], "reasons": release["reasons"]})

        cancel = adapter.start(
            {"feature_id": "probe-feature", "milestone_id": "M1"},
            oc.ROLE_IMPLEMENTER,
            "Use the bash tool to run exactly: python -c \"import time; time.sleep(120)\". "
            "Do not do anything else.",
            {"run_id": "probe-cancel", "lease_id": "probe-cancel-assignment"},
        )
        evidence["sessions"]["cancel"] = cancel["session_id"]
        running = wait_for(adapter, "probe-cancel", timeout=min(timeout, 60), want_running=True)
        cancelled = adapter.cancel("probe-cancel")
        recovered_cancel = adapter.recover("probe-cancel")
        check("cancellation_observed",
              cancelled["requested"] is True and cancelled["accepted"] is True
              and cancelled["state"] in {"aborted", "interrupted", "completed", "failed"},
              {"before": running["state"], "accepted": cancelled["accepted"],
               "after": cancelled["state"]})
        check("recovery_reports_native_terminal_without_replay",
              recovered_cancel["automatic_replay"] is False,
              {"recovered": recovered_cancel["recovered"], "state": recovered_cancel["state"]})
    finally:
        if server is not None:
            server.stop()
        if not keep:
            shutil.rmtree(root, ignore_errors=True)

    required = list(checks)
    passed = bool(checks) and all(checks[name]["ok"] for name in required)
    return {
        "result": "passed" if passed else "failed",
        "version": evidence["version"],
        "checks": checks,
        "sessions": evidence.get("sessions", {}),
        "refusals": evidence.get("refusals", {}),
        "not_verified": [
            "authenticated_reviewer_provenance",
            "authenticated_worker_ownership",
            "authenticated_exact_head_ci",
            "native_subagent_delegation",
            "reviewer_write_denial",
            "automatic_crash_replay",
            "live_board_mutation",
        ],
        "notes": [
            "CI admission used a caller-supplied state; the adapter does not authenticate GitHub checks.",
            "The reviewer run showed no write; it did not prove a write was attempted and denied.",
            "The controller database and git project were disposable; no live board was mutated.",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="allow the probe to call a model provider")
    parser.add_argument("--scratch", required=True, help="existing directory outside any repo or agent configuration")
    parser.add_argument("--model", default="opencode/big-pickle")
    parser.add_argument("--timeout", type=float, default=240.0)
    parser.add_argument("--keep", action="store_true", help="keep the disposable directory for inspection")
    args = parser.parse_args()
    if not args.live:
        parser.error("--live is required: this probe contacts a model provider")
    scratch = Path(args.scratch)
    if not scratch.is_dir() or not safe_scratch(scratch):
        print(json.dumps({"result": "unavailable", "reason": "scratch_not_isolated"}))
        return 2
    try:
        result = run_probe(scratch, model=args.model, timeout=args.timeout, keep=args.keep)
    except oc.OpenCodeAdapterError as exc:
        result = {"result": "error", "error": exc.as_dict()}
    except (OSError, subprocess.SubprocessError) as exc:
        result = {"result": "error", "reason": type(exc).__name__}
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result.get("result") == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
