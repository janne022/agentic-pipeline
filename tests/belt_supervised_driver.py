"""`apipe run` through the real ``belt.run_cli`` for the supervised-belt tests (#666).

Runs in its own process because the supervisor makes its process a child subreaper. Everything between
``run_cli`` and the operating system is real: the controller, the process supervisor, the claude adapter
and its transports. Only the GitHub side (``gh pr list``, CI, the merge decision) is answered here, and
the poll interval is shortened. The ``claude`` executable is found on PATH (``tests/belt_stub_claude.py``).
"""
import argparse
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

cfg = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
worktree = Path(cfg["worktree"])

import merge_guard  # noqa: E402
from agentic_pipeline import belt, belt_claude, mergeauth, mergedecide  # noqa: E402

merge_guard.install()  # this process has no conftest
if cfg.get("supervisor_unavailable"):
    from agentic_pipeline import process_supervisor

    process_supervisor._set_subreaper = lambda value: "prctl refused by the test"

if cfg.get("stop_at_defects"):  # #817: the first run of live run 4 ended after its review found defects
    belt.Belt._repair = lambda self, f: self._stop("owner_decision", None, "stopped at the defects", "run again")

if cfg.get("kill_before_hand_over"):  # #824: the CI fix worker is done, its result is not handed over
    belt.Belt._hand_over_ci_fix = lambda self, rep: os.kill(os.getpid(), signal.SIGKILL)

if cfg.get("stop_before_m2"):  # #826: the run ends once M1 is verified, before M2 is leased
    schedule = belt.Belt._schedule

    def stop_once_m1_is_verified(self, f):
        if f["milestones"]["M1"]["state"] == "VERIFIED":
            return self._stop("owner_decision", None, "stopped before M2", "run again")
        return schedule(self, f)

    belt.Belt._schedule = stop_once_m1_is_verified


if cfg.get("keep_holds"):  # #826: this run releases no hold, so a lease a killed run took stays active
    from agentic_pipeline.controller import Controller

    Controller.release_stranded_worker_holds = lambda self, feature_id, *, actor: []


if cfg.get("keep_active_holds"):  # #826: the same for the active leases only; ended workers' holds are released
    from agentic_pipeline.controller import Controller

    release = Controller._release_stranded_lease

    def keep_active(self, conn, feature_id, lease_id, *args):
        status = conn.execute("SELECT status FROM leases WHERE lease_id = ?", (lease_id,)).fetchone()[0]
        return None if status == "ACTIVE" else release(self, conn, feature_id, lease_id, *args)

    Controller._release_stranded_lease = keep_active


def die() -> None:
    os.kill(os.getpid(), signal.SIGKILL)


# #826: {"kind": "work", "repair" or "ci_fix", "point": ...}: the run is killed at that point of that kind of lease;
# with "skip": n, of the lease after the first n of that kind
kill = cfg.get("kill_at")
if kill:
    from agentic_pipeline import process_supervisor
    from agentic_pipeline.controller import Controller

    taken = []  # the lease of the wanted kind, once it was taken
    skip = [kill.get("skip", 0)]
    acquire, dispatch = Controller.acquire_lease, Controller.record_dispatch_routing
    start, spawn = Controller.spawn_supervised_process, process_supervisor.ProcessSupervisor.spawn

    def acquire_lease(self, *a, **k):
        res = acquire(self, *a, **k)
        kind = "repair" if k.get("repair") else "ci_fix" if k.get("ci_fix") else "work"
        if kind == kill["kind"] and skip[0]:
            skip[0] -= 1
        elif kind == kill["kind"]:
            taken.append(res)
            if kill["point"] == "lease-unsaved":
                die()
        return res

    def record_dispatch_routing(self, *a, **k):
        if taken and kill["point"] == "lease-saved":
            die()
        return dispatch(self, *a, **k)

    def spawn_supervised_process(self, *a, **k):
        if taken and kill["point"] == "launching":  # the run store says "launching"; no start intent exists yet
            die()
        return start(self, *a, **k)

    def supervisor_spawn(self, *a, **k):
        if taken and kill["point"] == "intent":  # the start intent is committed; no process exists yet
            die()
        return spawn(self, *a, **k)

    Controller.acquire_lease, Controller.record_dispatch_routing = acquire_lease, record_dispatch_routing
    Controller.spawn_supervised_process = spawn_supervised_process
    process_supervisor.ProcessSupervisor.spawn = supervisor_spawn

belt.POLL_SECONDS = 0.05
mergeauth.pr_merge_state = lambda repo, number: {  # #855: the belt's read at QA_APPROVED: the PR is open
    "state": "OPEN", "merged": False, "head_sha": head(), "merge_sha": None}
belt.check_claude = lambda: None  # no real claude; tested in test_belt_claude_version.py
belt.check_gh = lambda: None  # GitHub is answered here; the check itself is tested in test_belt_gh_check.py
belt.ci_events.start_gh = None  # no real `gh event listen`; tested in test_belt_ci_events.py


def head() -> str:
    return subprocess.run(["git", "rev-parse", "HEAD"], cwd=worktree, check=True, capture_output=True,
                          text=True).stdout.strip()


down = cfg.get("pr_list_down") or {}  # #792: {"after": "base" or "fix", "times": n}; -1: every time
left = [down.get("times", 0)]
failed_heads = Path(sys.argv[1]).with_name("ci-failed-head")


def ci(repo, number):
    """With ``ci_fails_once`` the first head CI is asked about fails; every other head passes."""
    if cfg.get("ci_fails_once"):
        if not failed_heads.exists():
            failed_heads.write_text(head())
        if failed_heads.read_text() == head():
            return {"state": "failed", "head": head(), "diagnostic": "unit failed",
                    "required_failures": [{"name": "unit", "conclusion": "failure", "url": "https://ci/1"}]}
    return {"state": "passed", "head": head()}


def run(argv, cwd):
    if argv[0] == "gh":  # an open PR exists once the worker moved the branch off the base
        broken = head() != cfg["base_sha"] if down.get("after") == "base" else failed_heads.exists() and (
            head() != failed_heads.read_text())
        if broken and left[0]:
            left[0] -= left[0] > 0
            return 1, ""
        return 0, json.dumps([] if head() == cfg["base_sha"] else [{"number": 7, "headRefOid": head()}])
    return belt_claude.default_run(argv, cwd)


def factory(project, state_dir=None, **kw):
    return belt_claude.claude_ports(
        project, state_dir=state_dir, run=run, repo="owner/repo", sleep=lambda s: time.sleep(min(s, 0.05)),
        ci_observe=ci,
        merge_decide=lambda repo, number, **k: {"pr": number, "repo": repo, "head_sha": head(),
                                                "decision": mergedecide.MERGEABLE, "conditions": []}, **kw)


belt.ADAPTERS["claude"] = factory
args = argparse.Namespace(harness="claude", project=None, db=Path(cfg["db"]), feature=cfg["feature"],
                          as_json=False, **{"no_merge": True, **cfg.get("args", {})})  # no real merge
sys.exit(belt.run_cli(args))
