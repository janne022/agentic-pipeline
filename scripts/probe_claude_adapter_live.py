"""Owner-run live probe for the Claude Code adapter. Not run in CI; may consume provider usage.

Without ``--run`` this prints what it would do and exits 0. With ``--run`` it
creates a disposable temporary git repository, starts one read-only
(``qa-judge``) and one write (``backend-worker``) headless ``claude -p`` run
through ``ClaudeAdapter`` in it, observes each to a terminal state, cancels
nothing, and prints a JSON report of what was observed. It uses the existing
Claude authentication. The report never promotes a capability: the owner records
the evidence in docs/portable-lifecycle-contract.md before any ``unverified``
cell moves. Pytest does not collect this file (it lives in scripts/).
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agentic_pipeline import claude_adapter as ca  # noqa: E402

HEAD = "0" * 40
PLAN = [("qa-judge", "Reply with exactly: REVIEWER_PROBE_OK. Use no tools."),
        ("backend-worker", "Reply with exactly: WORKER_PROBE_OK. Use no tools.")]


def describe() -> str:
    lines = ["claude adapter live probe (dry; pass --run to execute)",
             "would: create a temporary git repo, then for each role run `claude -p` via ClaudeAdapter:"]
    lines += [f"  - {role}: prompt {prompt!r}" for role, prompt in PLAN]
    lines.append("then observe each run to a terminal state and print a JSON report.")
    return "\n".join(lines)


def _wait_for_exit(transport, wait: float) -> dict:
    """Wait up to ``wait`` s for the child to exit; never kills it.

    ``observe()`` reports terminal when the result event arrives, which can be
    before the process is gone; on Windows a live process holds its cwd open.
    """
    start = time.monotonic()
    while True:
        if transport.returncode() is not None:
            return {"process_exited_after_terminal": True,
                    "seconds_to_exit": round(time.monotonic() - start, 3)}
        if time.monotonic() - start >= wait:
            return {"process_exited_after_terminal": False, "seconds_to_exit": None}
        time.sleep(0.1)


def run_probe(timeout: float, *, transport_factory=ca.SubprocessTransport, exit_wait: float = 15.0) -> dict:
    """Run the probe; the report is complete before cleanup and survives a cleanup failure.

    The transport of each run is captured through the public ``transport_factory``
    hook (one transport per run, created in ``start`` order), so no adapter
    private state is read.
    """
    report: dict = {"status": "unverified", "observed": {}}
    transports: list = []

    def capturing_factory():
        transport = transport_factory()
        transports.append(transport)
        return transport

    tmpdir = tempfile.TemporaryDirectory(prefix="claude-probe-", ignore_cleanup_errors=True)
    repo = Path(tmpdir.name)
    try:
        subprocess.run(["git", "init", "-q", str(repo)], check=True)
        adapter = ca.ClaudeAdapter(project_dir=repo, transport_factory=capturing_factory)
        try:
            for role, prompt in PLAN:
                run_id = f"probe-{role}"
                adapter.start({"feature_id": "probe", "milestone_id": "M1"}, role, prompt,
                              {"run_id": run_id, "lease_id": f"lease-{role}", "head_sha": HEAD})
                deadline = time.monotonic() + timeout
                observed = adapter.observe(run_id)
                while time.monotonic() < deadline and not observed["terminal"]:
                    time.sleep(2.0)
                    observed = adapter.observe(run_id)
                if not observed["terminal"]:
                    adapter.cancel(run_id)
                entry = {k: observed[k] for k in
                         ("state", "native_status", "exit_status", "denied_requests", "malformed_events")}
                if observed["terminal"] and transports:
                    entry.update(_wait_for_exit(transports[-1], exit_wait))
                else:
                    entry["process_exit"] = "unobservable"
                report["observed"][role] = entry
        except ca.ClaudeAdapterError as exc:
            report["reason"] = exc.code
    finally:
        try:
            tmpdir.cleanup()
        except OSError as exc:
            report["cleanup_error"] = f"{type(exc).__name__}: {exc}"
        if repo.exists():
            report.setdefault("cleanup_error", "temporary directory still present after cleanup")
            report["leftover_path"] = str(repo)
    if report["observed"] and all(v["state"] == "completed" for v in report["observed"].values()):
        report["status"] = "observed"
    report["not_verified"] = ["permission_enforcement", "reviewer_independence", "ci_binding",
                              "resume_semantics", "group_kill_with_real_claude"]
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", action="store_true", help="make an opt-in provider call with existing authentication")
    parser.add_argument("--timeout", type=float, default=180.0)
    args = parser.parse_args()
    if not args.run:
        print(describe())
        return 0
    if args.timeout <= 0:
        parser.error("--timeout must be positive")
    report = run_probe(args.timeout)
    print(json.dumps(report, sort_keys=True))
    return 0 if report["status"] == "observed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
