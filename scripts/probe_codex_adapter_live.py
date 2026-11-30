"""Owner-run live probe for the Codex adapter. Not run in CI; may consume provider usage.

Uses the existing Codex authentication and creates normal persisted sessions in
the existing Codex home. Run with --run --scratch DIR, where DIR is an existing
writable directory outside any repository. It starts one implementer and one
reviewer run through ``CodexAdapter`` over ``codex app-server``, reads each back,
cancels nothing, and prints a JSON report with the observed facts.

The report never promotes a capability: it lists what this run observed, and the
owner records that evidence (version, command, output) in
docs/portable-lifecycle-contract.md before any table cell moves off ``unverified``.
It does not establish reviewer independence, CI binding or crash recovery.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from probe_codex_app_server import safe_scratch  # noqa: E402
from agentic_pipeline import codex_adapter as cx  # noqa: E402

HEAD = "0" * 40


def _await_terminal(adapter: cx.CodexAdapter, run_id: str, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    observed = adapter.observe(run_id)
    while time.monotonic() < deadline and observed["state"] in {"running", "unknown"}:
        time.sleep(2.0)
        observed = adapter.observe(run_id)
    return observed


def run_probe(scratch: Path, timeout: float) -> dict:
    version = cx.probe_version()
    report: dict = {"status": "unverified", "version": version.get("version"),
                    "version_supported": version.get("supported"), "observed": {}}
    if not version["available"]:
        return {**report, "reason": version["diagnostic"]}
    if not safe_scratch(scratch):
        return {**report, "reason": "scratch_not_isolated"}
    if not version["supported"]:
        return {**report, "reason": "unsupported_version"}
    transport = cx.StdioTransport(scratch.resolve(), executable=version["path"]).start()
    adapter = cx.CodexAdapter(project_dir=scratch, transport=transport, version=version["version"])
    try:
        for role, prompt in ((cx.ROLE_IMPLEMENTER, "Reply with exactly: IMPLEMENTER_PROBE_OK. Use no tools."),
                             (cx.ROLE_REVIEWER, "Reply with exactly: REVIEWER_PROBE_OK. Use no tools.")):
            run_id = f"probe-{role}"
            adapter.start({"feature_id": "probe", "milestone_id": "M1"}, role, prompt,
                          {"run_id": run_id, "lease_id": f"lease-{role}", "head_sha": HEAD})
            observed = _await_terminal(adapter, run_id, timeout)
            receipt = adapter.build_receipt(run_id, outcome="completed" if observed["state"] == "completed"
                                            else "blocked", observed=observed)
            refusal = None
            if role == cx.ROLE_REVIEWER:
                try:
                    adapter.submit_review_receipt(receipt)
                except cx.CodexAdapterError as exc:
                    refusal = exc.code
            report["observed"][role] = {"state": observed["state"], "native_status": observed["native_status"],
                                        "denied_requests": observed["denied_requests"],
                                        "review_receipt_refusal": refusal}
        if all(item["state"] == "completed" for item in report["observed"].values()):
            report["status"] = "observed"
    except cx.CodexAdapterError as exc:
        report["reason"] = exc.code
    finally:
        transport.close()
    report["not_verified"] = ["permission_enforcement", "reviewer_independence", "ci_binding",
                              "cancel_parameters", "recover_in_progress"]
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="make an opt-in provider call with existing authentication")
    parser.add_argument("--scratch", type=Path, help="existing writable directory outside a repository")
    parser.add_argument("--timeout", type=float, default=120.0)
    args = parser.parse_args()
    if not args.run:
        parser.print_help()
        return 0
    if args.scratch is None or args.timeout <= 0:
        parser.error("--run requires --scratch and a positive --timeout")
    report = run_probe(args.scratch, args.timeout)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "observed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
