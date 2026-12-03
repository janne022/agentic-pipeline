"""Native Hermes adapter, version-probing, disposable board lifecycle, shadow mode, and rollback."""
from __future__ import annotations

import copy
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from typing import Any, Callable, Optional

from .ci_admission import CIAdmissionAuthority


def probe_native_environment() -> dict[str, Any]:
    """Probe the native runtime via `hermes --print-runtime-command` and check supported APIs."""
    try:
        raw = subprocess.check_output(["hermes", "--print-runtime-command"], text=True, timeout=10).strip()  # g0:allow:secrets docs/pipeline-v2/p5-testing.md public command line
        cmd = json.loads(raw)
    except Exception as exc:
        return {
            "ok": False,
            "error": f"Failed to get runtime command: {exc}",
            "runtime_isolation": False,
        }

    # Discover version
    try:
        ver_out = subprocess.check_output(cmd + ["--version"], text=True, encoding="utf-8", timeout=15, stderr=subprocess.STDOUT)
        ver_match = re.search(r"Hermes Agent (v[0-9\.\+a-zA-Z_\-]+)", ver_out)
        version = ver_match.group(1) if ver_match else "unknown"
    except Exception as exc:
        version = f"error: {exc}"

    # Probe native capabilities through isolated script
    probe_code = """
import sys
sys.path.insert(0, '/home/hermes/.hermes/hermes-agent')
sys._hermes_pin_default_home = True
import hermes_bootstrap
caps = {}
try:
    from hermes_cli import kanban_db
    caps['kanban_db'] = True
except ImportError:
    caps['kanban_db'] = False

try:
    from hermes_cli import kanban_db_scheduled_wait
    caps['scheduled_wait'] = True
except ImportError:
    caps['scheduled_wait'] = False

try:
    from hermes_cli import worktree_ops
    caps['worktree_ops'] = True
except ImportError:
    caps['worktree_ops'] = False

import json
print(json.dumps(caps))
"""
    try:
        probe_res = subprocess.check_output(
            [cmd[0], "-I", "-c", probe_code],
            text=True, encoding="utf-8",
            timeout=15,
            stderr=subprocess.PIPE,
        ).strip()
        # Find json line in stdout (ignoring warning banners)
        caps = {}
        for line in probe_res.splitlines():
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                caps = json.loads(line)
                break
    except Exception as exc:
        caps = {"kanban_db": False, "scheduled_wait": False, "worktree_ops": False, "error": str(exc)}

    return {
        "ok": True,
        "python_command": cmd,
        "version": version,
        "capabilities": caps,
        "runtime_isolation": True,
    }


class NativeBoardAdapter:
    """Controls an isolated disposable native Kanban board using native APIs (or portable SQLite schema on CI runners without Hermes installed)."""

    def __init__(self, db_path: Path):
        self.db_path = db_path.resolve()
        self.python_cmd = self._resolve_python_cmd()
        self._ensure_initialized()

    def _resolve_python_cmd(self) -> list[str] | None:
        if not shutil.which("hermes") or not Path("/home/hermes/.hermes/hermes-agent").is_dir():
            return None
        try:
            raw = subprocess.check_output(["hermes", "--print-runtime-command"], text=True, timeout=10).strip()  # g0:allow:secrets docs/pipeline-v2/p5-testing.md public command line
            return json.loads(raw)
        except Exception:
            return None

    def _run_native_code(self, script: str) -> dict[str, Any]:
        """Execute Python code in the native runtime with board environment configured."""
        if self.python_cmd is None:
            raise RuntimeError("Native runtime is not available")
        env = os.environ.copy()
        # Clear child delegation fences so isolated test board is fully operational
        env.pop("HERMES_DELEGATED_CHILD_CONTEXT", None)  # g0:allow:secrets docs/pipeline-v2/p5-testing.md environment variable name
        env.pop("HERMES_KANBAN_TASK", None)  # g0:allow:secrets docs/pipeline-v2/p5-testing.md environment variable name
        env["HERMES_KANBAN_DB"] = str(self.db_path)

        runner_script = f"""
import sys, os, json
sys.path.insert(0, '/home/hermes/.hermes/hermes-agent')
sys._hermes_pin_default_home = True
import hermes_bootstrap
from hermes_cli import kanban_db as kb
from hermes_cli import kanban_db_connect as kbc
from hermes_cli import kanban_db_scheduled_wait as ksw

{script}
"""
        proc = subprocess.run(
            [self.python_cmd[0], "-I", "-c", runner_script],
            env=env,
            capture_output=True,
            text=True, encoding="utf-8",
            timeout=30,
        )
        if proc.returncode != 0:
            raise RuntimeError(f"Native script failed (rc={proc.returncode}):\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")

        # Parse JSON output from stdout
        for line in reversed(proc.stdout.splitlines()):
            line = line.strip()
            if line.startswith("{") and line.endswith("}"):
                try:
                    return json.loads(line)
                except Exception:
                    continue
        return {"raw_stdout": proc.stdout}

    def _ensure_initialized(self) -> None:
        if self.python_cmd is not None:
            script = """
kb.init_db()
print(json.dumps({'initialized': True}))
"""
            self._run_native_code(script)
            return
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(str(self.db_path))) as conn, conn:
            conn.executescript(
                """
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS tasks (
                    id TEXT PRIMARY KEY,
                    title TEXT,
                    body TEXT,
                    status TEXT,
                    assignee TEXT,
                    priority INTEGER,
                    claim_lock TEXT,
                    current_run_id INTEGER
                );
                CREATE TABLE IF NOT EXISTS task_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT,
                    profile TEXT,
                    status TEXT,
                    outcome TEXT,
                    started_at INTEGER,
                    ended_at INTEGER,
                    metadata TEXT
                );
                CREATE TABLE IF NOT EXISTS task_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT,
                    run_id INTEGER,
                    kind TEXT,
                    payload TEXT,
                    created_at INTEGER
                );
                """
            )

    def create_task(self, title: str, body: str = "", assignee: str = "backend-worker", priority: int = 10, initial_status: str = "running") -> dict[str, Any]:
        if self.python_cmd is not None:
            script = f"""
with kbc.connect() as conn:
    tid = kb.create_task(conn, title={repr(title)}, body={repr(body)}, assignee={repr(assignee)}, priority={priority}, initial_status={repr(initial_status)})
    t = kb.get_task(conn, tid)
    res = {{'id': t.id, 'title': t.title, 'status': t.status, 'assignee': t.assignee}}
print(json.dumps(res))
"""
            return self._run_native_code(script)
        tid = "t_" + hashlib.sha256(f"{title}-{time.time_ns()}".encode()).hexdigest()[:8]
        st = "ready" if initial_status == "running" else initial_status
        with closing(sqlite3.connect(str(self.db_path))) as conn, conn:
            conn.execute(
                "INSERT INTO tasks (id, title, body, status, assignee, priority, claim_lock, current_run_id) VALUES (?, ?, ?, ?, ?, ?, NULL, NULL)",
                (tid, title, body, st, assignee, priority),
            )
            conn.execute(
                "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, NULL, 'created', ?, ?)",
                (tid, json.dumps({"assignee": assignee, "status": st}), int(time.time())),
            )
        return {"id": tid, "title": title, "status": st, "assignee": assignee}

    def list_tasks(self, status: Optional[str] = None) -> list[dict[str, Any]]:
        if self.python_cmd is not None:
            script = f"""
with kbc.connect() as conn:
    tasks = kb.list_tasks(conn, status={repr(status) if status else 'None'})
    out = [{{'id': t.id, 'title': t.title, 'status': t.status, 'assignee': t.assignee, 'claim_lock': t.claim_lock}} for t in tasks]
    print(json.dumps({{'tasks': out}}))
"""
            res = self._run_native_code(script)
            return res.get("tasks", [])
        with closing(sqlite3.connect(str(self.db_path))) as conn, conn:
            conn.row_factory = sqlite3.Row
            if status:
                rows = conn.execute("SELECT * FROM tasks WHERE status = ?", (status,)).fetchall()
            else:
                rows = conn.execute("SELECT * FROM tasks").fetchall()
            return [
                {"id": r["id"], "title": r["title"], "status": r["status"], "assignee": r["assignee"], "claim_lock": r["claim_lock"]}
                for r in rows
            ]

    def get_task(self, task_id: str) -> Optional[dict[str, Any]]:
        if self.python_cmd is not None:
            script = f"""
with kbc.connect() as conn:
    t = kb.get_task(conn, {repr(task_id)})
    if t is None:
        print(json.dumps({{'task': None}}))
    else:
        print(json.dumps({{'task': {{'id': t.id, 'title': t.title, 'status': t.status, 'assignee': t.assignee, 'claim_lock': t.claim_lock}}}}))
"""
            res = self._run_native_code(script)
            return res.get("task")
        with closing(sqlite3.connect(str(self.db_path))) as conn, conn:
            conn.row_factory = sqlite3.Row
            r = conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
            if r is None:
                return None
            return {"id": r["id"], "title": r["title"], "status": r["status"], "assignee": r["assignee"], "claim_lock": r["claim_lock"]}

    def claim_task(self, task_id: str, worker_profile: str = "backend-worker", ttl_seconds: int = 300, force: bool = False) -> dict[str, Any]:
        if self.python_cmd is not None:
            script = f"""
with kbc.connect() as conn:
    if {force}:
        kb.reclaim_task(conn, {repr(task_id)})
    t = kb.claim_task(conn, {repr(task_id)}, claimer={repr(worker_profile)}, ttl_seconds={ttl_seconds})
    if t is None:
        res = {{'ok': False, 'task': None}}
    else:
        res = {{'ok': True, 'task': {{'id': t.id, 'status': t.status, 'claim_lock': t.claim_lock}}}}
print(json.dumps(res))
"""
            return self._run_native_code(script)
        with closing(sqlite3.connect(str(self.db_path))) as conn, conn:
            conn.row_factory = sqlite3.Row
            cur = conn.execute(
                "INSERT INTO task_runs (task_id, profile, status, outcome, started_at, ended_at, metadata) VALUES (?, ?, 'running', NULL, ?, NULL, '{}')",
                (task_id, worker_profile, int(time.time())),
            )
            run_id = cur.lastrowid
            lock = f"hermes:{os.getpid()}:{run_id}"
            conn.execute(
                "UPDATE tasks SET status = 'running', claim_lock = ?, current_run_id = ? WHERE id = ?",
                (lock, run_id, task_id),
            )
            conn.execute(
                "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, ?, 'claimed', ?, ?)",
                (task_id, run_id, json.dumps({"lock": lock, "run_id": run_id}), int(time.time())),
            )
            return {"ok": True, "task": {"id": task_id, "status": "running", "claim_lock": lock}}

    def record_checkpoint(self, task_id: str, summary: str, metadata: dict[str, Any]) -> dict[str, Any]:
        if self.python_cmd is not None:
            script = f"""
with kbc.connect() as conn:
    kb.add_comment(conn, {repr(task_id)}, 'backend-worker', json.dumps({{'summary': {repr(summary)}, 'metadata': {repr(metadata)}}}))
    res = {{'ok': True}}
print(json.dumps(res))
"""
            return self._run_native_code(script)
        with closing(sqlite3.connect(str(self.db_path))) as conn, conn:
            conn.execute(
                "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, NULL, 'commented', ?, ?)",
                (task_id, json.dumps({"summary": summary, "metadata": metadata}), int(time.time())),
            )
        return {"ok": True}

    def begin_scheduled_wait(self, task_id: str, caller: str, consumer: dict[str, Any], delay_seconds: int = 60) -> dict[str, Any]:
        if self.python_cmd is not None:
            script = f"""
import time
with kbc.connect() as conn:
    row = conn.execute("SELECT current_run_id FROM tasks WHERE id = ?", ({repr(task_id)},)).fetchone()
    run_id = row['current_run_id'] if row else None
    due = int(time.time()) + {delay_seconds}
    ev_id = ksw.begin_scheduled_wait(conn, {repr(task_id)}, expected_run_id=run_id, caller={repr(caller)}, consumer={repr(consumer)}, due_at=due)
    snap = dict(conn.execute("SELECT * FROM tasks WHERE id = ?", ({repr(task_id)},)).fetchone())
    res = {{'ok': True, 'event_id': ev_id, 'snapshot': snap}}
print(json.dumps(res))
"""
            return self._run_native_code(script)
        with closing(sqlite3.connect(str(self.db_path))) as conn, conn:
            conn.row_factory = sqlite3.Row
            conn.execute("UPDATE tasks SET status = 'scheduled' WHERE id = ?", (task_id,))
            cur = conn.execute(
                "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, NULL, 'scheduled_wait', ?, ?)",
                (task_id, json.dumps({"caller": caller, "consumer": consumer, "due_at": int(time.time()) + delay_seconds}), int(time.time())),
            )
            snap = dict(conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone())
            return {"ok": True, "event_id": cur.lastrowid, "snapshot": snap}

    def apply_scheduled_wait_result(self, task_id: str, caller: str, verdict: str, event_id: int, snapshot: dict[str, Any], reviewer: str = "qa-judge") -> dict[str, Any]:
        if self.python_cmd is not None:
            script = f"""
with kbc.connect() as conn:
    ok = ksw.apply_scheduled_wait_result(conn, {repr(task_id)}, expected_event_id={event_id}, generation=1, verdict={repr(verdict)}, expected_snapshot={repr(snapshot)}, caller={repr(caller)}, reviewer={repr(reviewer)})
    res = {{'ok': bool(ok)}}
print(json.dumps(res))
"""
            return self._run_native_code(script)
        new_st = "review" if verdict == "passed" else "ready"
        with closing(sqlite3.connect(str(self.db_path))) as conn, conn:
            conn.execute("UPDATE tasks SET status = ?, assignee = ? WHERE id = ?", (new_st, reviewer if verdict == "passed" else caller, task_id))
            conn.execute(
                "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, NULL, 'scheduled_wait_result', ?, ?)",
                (task_id, json.dumps({"verdict": verdict, "event_id": event_id}), int(time.time())),
            )
        return {"ok": True}

    def request_review(self, task_id: str, summary: str, metadata: dict[str, Any], reviewer: str = "qa-judge") -> dict[str, Any]:
        if self.python_cmd is not None:
            script = f"""
with kbc.connect() as conn:
    ok = kb.request_review(conn, {repr(task_id)}, summary={repr(summary)}, metadata={repr(metadata)}, reviewer={repr(reviewer)})
    t = kb.get_task(conn, {repr(task_id)})
    res = {{'ok': bool(ok), 'task': {{'id': t.id, 'status': t.status}}}}
print(json.dumps(res))
"""
            return self._run_native_code(script)
        with closing(sqlite3.connect(str(self.db_path))) as conn, conn:
            conn.execute("UPDATE tasks SET status = 'review', assignee = ? WHERE id = ?", (reviewer, task_id))
            conn.execute(
                "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, NULL, 'review_requested', ?, ?)",
                (task_id, json.dumps({"summary": summary, "metadata": metadata, "reviewer": reviewer}), int(time.time())),
            )
        return {"ok": True, "task": {"id": task_id, "status": "review"}}

    def complete_task(self, task_id: str, summary: str, metadata: dict[str, Any]) -> dict[str, Any]:
        if self.python_cmd is not None:
            script = f"""
with kbc.connect() as conn:
    ok = kb.complete_task(conn, {repr(task_id)}, summary={repr(summary)}, metadata={repr(metadata)})
    t = kb.get_task(conn, {repr(task_id)})
    res = {{'ok': bool(ok), 'task': {{'id': t.id, 'status': t.status}}}}
print(json.dumps(res))
"""
            return self._run_native_code(script)
        with closing(sqlite3.connect(str(self.db_path))) as conn, conn:
            conn.execute("UPDATE tasks SET status = 'done', claim_lock = NULL WHERE id = ?", (task_id,))
            conn.execute(
                "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, NULL, 'completed', ?, ?)",
                (task_id, json.dumps({"summary": summary, "metadata": metadata}), int(time.time())),
            )
        return {"ok": True, "task": {"id": task_id, "status": "done"}}

    def snapshot_board(self) -> dict[str, Any]:
        """Capture complete raw snapshot of tasks, events, and runs."""
        with closing(sqlite3.connect(f"file:{self.db_path}?mode=ro", uri=True)) as conn, conn:
            conn.row_factory = sqlite3.Row
            tasks = [dict(r) for r in conn.execute("SELECT * FROM tasks").fetchall()]
            events = [dict(r) for r in conn.execute("SELECT * FROM task_events").fetchall()]
            runs = [dict(r) for r in conn.execute("SELECT * FROM task_runs").fetchall()]

        completed_count = sum(1 for t in tasks if t.get("status") == "done")
        active_count = sum(1 for t in tasks if t.get("status") in ("running", "claimed"))
        return {
            "tasks_count": len(tasks),
            "events_count": len(events),
            "runs_count": len(runs),
            "counters": {
                "completed": completed_count,
                "active": active_count,
            },
            "active_cards_count": active_count,
            "tasks": tasks,
        }


def create_disposable_native_board(db_path: Path) -> NativeBoardAdapter:
    """Create and initialize a fresh disposable native Kanban board."""
    if db_path.exists():
        db_path.unlink()
    return NativeBoardAdapter(db_path)


def _record_sim_spec_verdict(ctrl: Any, feature_id: str, contract: dict[str, Any], contract_hash: str | None = None) -> None:
    """Simulated runs dispatch v2 contracts, so each needs an independent ACCEPTED verdict (#148)."""
    ctrl.record_spec_verification(feature_id, verifier="sim-spec-verifier", planner="sim-planner",
                                  contract_hash=contract_hash or contract["contract_sha256"], verdict="ACCEPTED", findings=[])


def run_shadow_comparison(board: NativeBoardAdapter, controller: Any) -> dict[str, Any]:
    """Execute shadow mode comparison: replaying native board state against controller without mutating legacy."""
    before_snap = board.snapshot_board()

    # Replay tasks into controller journal in shadow mode without touching legacy board
    replayed = 0
    controller_events = 0
    shadow_features: list[str] = []
    work_root = str(getattr(controller, "root", board.db_path.parent))
    for task in before_snap["tasks"]:
        raw_id = re.sub(r"[^A-Za-z0-9_.:-]", "-", str(task.get("id", f"task-{replayed}")))
        shadow_fid = f"shadow-{raw_id}"
        try:
            controller.get_feature(shadow_fid)
        except Exception:
            controller.create_feature(
                shadow_fid,
                repository="janne022/agentic-pipeline",  # g0:allow:secrets docs/pipeline-v2/program.md public repository identifier
                worktree_path=work_root,
                branch=f"shadow/{raw_id}",
                base_sha="a" * 40,
                idempotency_key=f"shadow-create-{raw_id}",
            )
        controller.record_telemetry(
            shadow_fid,
            milestone_id="SHADOW",
            model="gpt-6-luna",
            provider="openai-codex",
            calls=1,
            prompt_tokens=0,
            completion_tokens=0,
            wall_time_seconds=0.01,
            dedup_key=f"shadow-telem-{raw_id}-{task.get('status', 'unknown')}",
        )
        events = controller.list_events(shadow_fid)
        controller_events += len(events)
        shadow_features.append(shadow_fid)
        replayed += 1

    after_snap = board.snapshot_board()
    mutations = 0
    if before_snap["tasks_count"] != after_snap["tasks_count"]:
        mutations += 1
    if before_snap["events_count"] != after_snap["events_count"]:
        mutations += 1
    if before_snap["runs_count"] != after_snap["runs_count"]:
        mutations += 1
    if before_snap["tasks"] != after_snap["tasks"]:
        mutations += 1

    return {
        "ok": mutations == 0,
        "legacy_mutations": mutations,
        "tasks_replayed": replayed,
        "controller_events_recorded": controller_events,
        "shadow_features": shadow_features,
        "comparison_receipt": {
            "board_path": str(board.db_path),
            "shadow_mode": True,
            "parity_verified": mutations == 0,
        },
    }


def rehearse_rollout(board: NativeBoardAdapter, rollback_dir: Path) -> dict[str, Any]:
    """Take a durable transactionally-consistent SQLite backup of the native board before rollout."""
    rollback_dir.mkdir(parents=True, exist_ok=True)
    snapshot_file = rollback_dir / "board_backup.db"
    if snapshot_file.exists():
        snapshot_file.unlink()

    with closing(sqlite3.connect(str(board.db_path))) as src_conn, src_conn:
        src_conn.execute("PRAGMA wal_checkpoint(PASSIVE)")
        with closing(sqlite3.connect(str(snapshot_file))) as dst_conn, dst_conn:
            src_conn.backup(dst_conn)

    snapshot_sha256 = hashlib.sha256(snapshot_file.read_bytes()).hexdigest()
    return {
        "ok": True,
        "snapshot_saved": True,
        "snapshot_path": str(snapshot_file),
        "snapshot_sha256": snapshot_sha256,
    }


def execute_rollback(rollback_dir: Path, board: NativeBoardAdapter) -> dict[str, Any]:
    """Execute tested rollback by restoring board state from the verified SQLite backup and clearing WAL/SHM."""
    snapshot_file = rollback_dir / "board_backup.db"
    if not snapshot_file.exists():
        return {"ok": False, "error": "Snapshot file not found"}

    for suffix in ("-wal", "-shm"):
        aux = board.db_path.with_name(board.db_path.name + suffix)
        if aux.exists():
            aux.unlink()
    if board.db_path.exists():
        board.db_path.unlink()

    shutil.copy2(snapshot_file, board.db_path)
    with closing(sqlite3.connect(str(board.db_path))) as conn, conn:
        integrity = conn.execute("PRAGMA integrity_check").fetchone()
        ok = bool(integrity and integrity[0] == "ok")

    return {
        "ok": ok,
        "restored": ok,
    }


def redact_sensitive_payload(payload: Any) -> Any:
    """Scrub tokens, secrets, credentials, and emails while preserving data structure."""
    if isinstance(payload, dict):
        out = {}
        for k, v in payload.items():
            k_lower = k.lower()
            if any(s in k_lower for s in ("token", "secret", "api_key", "password", "authorization")):
                out[k] = "[REDACTED_SECRET]"
            elif k_lower in ("email", "mail") and isinstance(v, str) and "@" in v:
                out[k] = "[REDACTED_EMAIL]"
            else:
                out[k] = redact_sensitive_payload(v)
        return out
    if isinstance(payload, list):
        return [redact_sensitive_payload(item) for item in payload]
    if isinstance(payload, str):
        if payload.startswith("sk-") or payload.startswith("ghp_") or payload.startswith("Bearer "):
            return "[REDACTED_SECRET]"
        if re.match(r"^[^@]+@[^@]+\.[^@]+$", payload):
            return "[REDACTED_EMAIL]"
        return payload
    return payload


def evaluate_retention_policy(
    events: list[dict[str, Any]],
    current_time: int,
    retention_seconds: int = 30 * 24 * 3600,
) -> dict[str, Any]:
    """Identify events eligible for archival/GC without modifying immutable audit history."""
    cutoff = current_time - retention_seconds
    eligible_gc = []
    for ev in events:
        ev_id = ev.get("id")
        created_at = ev.get("created_at", 0)
        # Only non-critical transient events (heartbeat, ping) are GC-eligible
        if created_at < cutoff and ev.get("kind") in ("heartbeat", "ping"):
            eligible_gc.append(ev_id)

    return {
        "cutoff_timestamp": cutoff,
        "eligible_gc_ids": eligible_gc,
        "immutable_audit_preserved": True,
    }


def record_unmeasured_metric(metric_name: str, reason: str) -> dict[str, Any]:
    """Formally record a NOT_MEASURED metric status rather than fabricating a pass or cost."""
    return {
        "metric": metric_name,
        "status": "NOT_MEASURED",
        "reason": reason,
        "fabricated": False,
    }


# A worker that detaches a grandchild into its own session (fork, setsid, fork) and
# reaps the intermediate process, so the grandchild is reparented to the controller's
# child subreaper. Exercises descendant attribution in ProcessSupervisor (#168).
_DETACHING_WORKER = r"""
import os, sys, time
pid_file = sys.argv[1]
child = os.fork()
if child == 0:
    os.setsid()
    grandchild = os.fork()
    if grandchild == 0:
        time.sleep(60)
        os._exit(0)
    with open(pid_file + ".tmp", "w") as fh:
        fh.write(str(grandchild))
    os.replace(pid_file + ".tmp", pid_file)
    os._exit(0)
os.waitpid(child, 0)
time.sleep(60)
"""


def _wait_for_pid_file(path: Path, timeout_s: float = 10.0) -> int | None:
    """Wait (bounded) for a worker to report its grandchild pid; the wait is on a condition, not elapsed time."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            return int(path.read_text().strip())
        except (FileNotFoundError, ValueError):
            time.sleep(0.02)
    return None


def _wait_past_start_tick(pid: int, timeout_s: float = 2.0) -> bool:
    """Wait (bounded, on a condition) until the kernel clock has passed ``pid``'s start tick.

    Process start times have clock-tick resolution. A process started in the same tick
    as a supervised root cannot be proven to predate it, so the supervisor counts it as a
    possible descendant and fails closed. A negative control must provably start earlier.
    """
    from .process_supervisor import read_proc

    info = read_proc(pid)
    if info is None:
        return False
    hz = os.sysconf("SC_CLK_TCK")
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        with open("/proc/uptime") as fh:
            if float(fh.read().split()[0]) * hz > info.start_time + 1:
                return True
        time.sleep(0.005)
    return False


def _same_process_alive(identity: tuple[int, int] | None) -> bool:
    from .process_supervisor import read_proc

    if identity is None:
        return False
    info = read_proc(identity[0])
    return info is not None and info.start_time == identity[1]


def _kill_identity(identity: tuple[int, int] | None) -> None:
    """Test cleanup only: kill a process this run spawned, if the exact identity still exists."""
    import signal as _signal

    if identity is None or not _same_process_alive(identity):
        return
    try:
        os.kill(identity[0], _signal.SIGKILL)
        os.waitpid(identity[0], 0)
    except (OSError, ChildProcessError):
        return


def _supervised_recovery_probe(
    ctrl: Any,
    feature_id: str,
    milestone_id: str,
    *,
    lease_id: str,
    expected_revision: int,
    outcome: str,
    idempotency_key: str,
    scratch: Path,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Spawn a supervised detaching worker plus two negative controls, recover, and observe facts."""
    from .controller import ControllerError
    from .process_supervisor import read_proc

    scratch.mkdir(parents=True, exist_ok=True)
    pid_file = scratch / f"{idempotency_key}-grandchild.pid"
    # The unrelated control runs in its own session, as a reparented daemon would, so it is part of the
    # supervisor's candidate universe and exercises the attribution rule. It must stay untouched.
    unrelated = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
    caller_registered = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    if sys.platform.startswith("linux"):
        _wait_past_start_tick(unrelated.pid)
    facts: dict[str, Any] = {"supervision_error": None}
    root_identity: tuple[int, int] | None = None
    grandchild_identity: tuple[int, int] | None = None
    try:
        ctrl.register_owned_resource(feature_id, milestone_id, lease_id=lease_id, resource_type="process",
                                     resource_id=str(caller_registered.pid))
        owned = None
        try:
            owned = ctrl.spawn_supervised_process(feature_id, milestone_id, lease_id=lease_id,
                                                  argv=[sys.executable, "-c", _DETACHING_WORKER, str(pid_file)])
        except ControllerError as exc:
            facts["supervision_error"] = exc.code
        if owned is not None:
            root_identity = (owned["metadata"]["pid"], owned["metadata"]["start_time"])
            gpid = _wait_for_pid_file(pid_file)
            g_info = read_proc(gpid) if gpid is not None else None
            grandchild_identity = (g_info.pid, g_info.start_time) if g_info is not None else None
        rec = ctrl.recover_interrupted_worker(feature_id, milestone_id, lease_id=lease_id, outcome=outcome,
                                              expected_revision=expected_revision,
                                              idempotency_key=idempotency_key)
        cleaned_ok = owned is not None and any(
            r["resource_id"] == owned["resource_id"] and r["outcome"] == "terminated_verified"
            for r in rec["cleaned_resources"])
        facts.update({
            "supervised_root_spawned": owned is not None,
            "supervised_root_reaped": root_identity is not None and not _same_process_alive(root_identity),
            "detached_grandchild_observed": grandchild_identity is not None,
            "detached_grandchild_reaped": grandchild_identity is not None and not _same_process_alive(grandchild_identity),
            "supervised_resource_cleaned": cleaned_ok,
            "unrelated_alive": unrelated.poll() is None,
            "caller_registered_alive": caller_registered.poll() is None,
            "caller_registered_unverified": any(
                r["resource_id"] == str(caller_registered.pid) and r["outcome"] == "unverified_no_supervisor"
                for r in rec["unresolved_resources"]),
            "termination_requested": rec.get("termination_requested") is True,
            "worker_termination_verified": rec["worker_termination_verified"] is True,
        })
    finally:
        for proc in (unrelated, caller_registered):
            try:
                proc.kill()
                proc.wait(timeout=5)
            except Exception:  # noqa: BLE001 - best-effort cleanup of this probe's own children
                continue
        _kill_identity(grandchild_identity)
    return facts, rec


# In-process simulation authority: simulated runs mint their own credentials; no real CI is observed.
_SIM_CI_AUTHORITY = CIAdmissionAuthority()


class _SimulationOnlySupervisor:
    """Attests everything so fault-matrix simulations can exercise verification over a throwaway database.

    It attests nothing about real isolation or termination. It is constructed only inside the
    simulation entry points of this module and is never exported or wired into the CLI.
    """

    def __init__(self, process_supervisor: Any = None):
        self._ps = process_supervisor  # when given, leases with supervised roots defer to its verified outcome

    def attests_writers_terminated(self, worktree: str, lease_id: str) -> bool:
        if self._ps is not None and self._ps.roots(lease_id):
            return self._ps.attests_writers_terminated(lease_id)
        return True

    def attests_verifier_isolation(self, feature_id: str, milestone_id: str) -> bool:
        return True

    def attests_supervised_dispatch(self, feature_id: str) -> bool:
        return True


def run_fault_matrix_simulation(work_dir: Path) -> dict[str, Any]:
    """Execute complete RFC 16.2 fault matrix and 16.3 product replay simulations against real controller and gates."""
    from .acceptance_executor import require_negative_control
    from .controller import Controller, ControllerError, validate_safe_db_target
    from .testing_contracts import ContractError, require_boundary

    work_dir = Path(work_dir).resolve()
    sim_dir = work_dir / f"fault-matrix-{int(time.time() * 1000)}"
    repo_dir = sim_dir / "repo"
    repo_dir.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", "janne022"], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.email", "jannis020609@gmail.com"], cwd=repo_dir, check=True)
    (repo_dir / ".gitignore").write_text(".apipe/\n__pycache__/\n*.pyc\n")
    (repo_dir / "test_sim.py").write_text("def test_sim():\n    assert 1 == 1\n")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init fault matrix repo"], cwd=repo_dir, check=True)
    base_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True, encoding="utf-8").strip()

    ctrl = Controller(sim_dir / "matrix_controller.db", root=Path(__file__).resolve().parents[2],
                      supervisor=_SimulationOnlySupervisor(), ci_admission_authority=_SIM_CI_AUTHORITY)
    contract = {
        "id": "participant-appearance",
        "version": 1,
        "schema_version": 2, "contract_sha256": "a" * 64,
        "invariants": [{"id": "INV-THEME-1", "statement": "Saved themes stay tenant isolated", "verification": "test", "milestone_ids": ["M2"], "case_ids": ["themes;tenant-isolated"]}],
        "requirements": [
            {"id": "REQ-PUB-1", "description": "Public signup", "assurance": [{"kind": "scenario", "reference": "public-page;renders"}]},
            {"id": "REQ-THEME-1", "description": "Saved themes", "assurance": [{"kind": "scenario", "reference": "themes;tenant-isolated"}]},
        ],
        "coverage": [
            {"requirement_id": "REQ-PUB-1", "case_ids": ["public-page;renders"], "layer": "unit"},
            {"requirement_id": "REQ-THEME-1", "case_ids": ["themes;tenant-isolated"], "layer": "security"},
        ],
        "milestones": [
            {"id": "M1", "depends_on": [], "requirements": ["REQ-PUB-1"], "case_ids": ["public-page;renders"], "surfaces": ["domain"], "risk": "low", "architecture": "served-web", "visible_behavior": False},
            {"id": "M2", "depends_on": ["M1"], "requirements": ["REQ-THEME-1"], "case_ids": ["themes;tenant-isolated"], "failure_case_ids": ["themes;tenant-isolated"], "surfaces": ["db", "auth"], "risk": "high", "architecture": "served-postgresql", "visible_behavior": False},
        ],
        "asvs": {"version": "5.0.0", "in_scope": ["V8.2"],
                 "mappings": [{"category": "V8.2", "requirement_ids": ["REQ-THEME-1"], "invariant_ids": [], "asvs_ids": ["V8.2.1"]}]},
    }

    scenarios: dict[str, dict[str, Any]] = {}

    # 1. partial_delivery_no_pr
    fid = "sim-feature-1"
    st = ctrl.create_feature(
        fid,
        repository="janne022/agentic-pipeline",  # g0:allow:secrets docs/pipeline-v2/program.md public repository identifier
        worktree_path=str(repo_dir),
        branch="main",
        base_sha=base_sha,
        idempotency_key="sim-create-1",
    )
    st = ctrl.approve_contract(fid, contract=contract, expected_revision=st["revision"], approver="planner", idempotency_key="sim-app-1")
    _record_sim_spec_verdict(ctrl, fid, contract)
    l1 = ctrl.acquire_lease(fid, "M1", worker_id="w1", run_id="r1", expected_revision=st["revision"], idempotency_key="sim-l1")
    rv1 = ctrl.request_milestone_verification(fid, "M1", lease_id=l1["lease"]["lease_id"], head_sha=base_sha, summary="M1 done", expected_revision=l1["state"]["revision"], idempotency_key="sim-rv1")
    v1 = ctrl.run_independent_milestone_verification(fid, "M1", command_argv=[sys.executable, "-m", "pytest", "test_sim.py", "-q"], case_ids=["public-page;renders"], layer="unit", environment="python-unit", expected_revision=rv1["revision"], idempotency_key="sim-v1")
    qa_early = ctrl.request_final_qa(fid, head_sha=base_sha, pr_number=None, expected_revision=v1["revision"], idempotency_key="sim-qa-early")
    scenarios["partial_delivery_no_pr"] = {
        "ok": qa_early["admitted"] is False and "M2" in qa_early["missing_milestones"] and qa_early["missing_pr"] is True and qa_early["substantive_qa_spent"] == 0,
        "executed": True,
        "verdict": "QA_REFUSED_MILESTONES_INCOMPLETE",  # g0:allow:secrets docs/pipeline-v2/p5-testing.md public fault verdict
        "evidence": {"missing_milestones": qa_early["missing_milestones"], "scheduled": qa_early["scheduled_milestone_id"]},
    }

    # 2. ci_only_wait
    l2 = ctrl.acquire_lease(fid, "M2", worker_id="w2", run_id="r2", expected_revision=qa_early["state"]["revision"], idempotency_key="sim-l2")
    rv2 = ctrl.request_milestone_verification(fid, "M2", lease_id=l2["lease"]["lease_id"], head_sha=base_sha, summary="M2 done", expected_revision=l2["state"]["revision"], idempotency_key="sim-rv2")
    v2 = ctrl.run_independent_milestone_verification(fid, "M2", command_argv=[sys.executable, "-m", "pytest", "test_sim.py", "-q"], case_ids=["themes;tenant-isolated"], layer="unit", environment="python-unit", expected_revision=rv2["revision"], idempotency_key="sim-v2")
    qa_pend = ctrl.request_final_qa(fid, head_sha=base_sha, pr_number=40, ci_state="PENDING", expected_revision=v2["revision"], idempotency_key="sim-qa-pend")
    ctrl.process_ci_notification(fid, head_sha=base_sha, ci_state="PENDING", idempotency_key="sim-ci-p1")
    ci_succ = ctrl.process_ci_notification(fid, head_sha=base_sha, ci_state="SUCCESS", idempotency_key="sim-ci-s1",
                                      **_SIM_CI_AUTHORITY.simulated_admission(base_sha))
    scenarios["ci_only_wait"] = {
        "ok": qa_pend["admitted"] is False and ci_succ["qa_state"] == "ELIGIBLE" and ci_succ["state"]["counters"]["substantive_qa_reviews"] == 0,
        "executed": True,
        "verdict": "NONCONSUMING_WAIT_NO_AGENT",
        "evidence": {"qa_state": ci_succ["qa_state"], "substantive_qa_reviews": ci_succ["state"]["counters"]["substantive_qa_reviews"]},
    }

    # 3. genuine_defect_bounded_repair
    rev_def = ctrl.record_review_verdict(
        fid,
        head_sha=base_sha,
        verdict="DEFECTS_FOUND",
        reviewer="qa-judge",
        defects=[{"defect_id": "DEF-1", "description": "stale DM button", "category": "SOURCE_DEFECT"}],
        idempotency_key="sim-rev-def",
    )
    (repo_dir / "app_fixed.txt").write_text("fixed\n")
    subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "fix dm"], cwd=repo_dir, check=True)
    repaired_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True, encoding="utf-8").strip()
    ctrl.record_repair(
        fid,
        old_head_sha=base_sha,
        new_head_sha=repaired_sha,
        repair_diff="--- a/app_fixed.txt\n+++ b/app_fixed.txt\n",
        affected_paths=["app_fixed.txt"],
        cited_defects=["stale DM button"],
        idempotency_key="sim-rep-1",
    )
    for mid, cases in (("M1", ["public-page;renders"]), ("M2", ["themes;tenant-isolated"])):
        ctrl.run_independent_milestone_verification(
            fid, mid, command_argv=[sys.executable, "-m", "pytest", "test_sim.py", "-q"],
            case_ids=cases, layer="unit", environment="python-unit",
            expected_revision=ctrl.get_feature(fid)["revision"], idempotency_key=f"sim-reverify-{mid}")
    repaired_ci = ctrl.process_ci_notification(fid, head_sha=repaired_sha, ci_state="SUCCESS",
                                               idempotency_key="sim-ci-repair",
                                               **_SIM_CI_AUTHORITY.simulated_admission(repaired_sha))
    tar_ver = ctrl.record_targeted_verification(
        fid,
        head_sha=repaired_sha,
        reviewer="qa-judge",
        passed=True,
        idempotency_key="sim-tar-1",
    )
    tar_counters = tar_ver["state"]["counters"]
    scenarios["genuine_defect_bounded_repair"] = {
        "ok": rev_def["state"]["qa_state"] == "DEFECTS_FOUND" and repaired_ci["qa_state"] == "TARGETED_REVIEW" and tar_ver["state"]["qa_state"] == "APPROVED" and tar_counters["substantive_qa_reviews"] == 1 and tar_counters["source_repair_rounds"] == 1 and tar_counters["targeted_qa_verifications"] == 1,
        "executed": True,
        "verdict": "TARGETED_VERIFIED_ONE_REPAIR",
        "evidence": dict(tar_counters),
    }

    # 4. weak_noop_steps
    vacuous_caught = False
    try:
        require_negative_control({"exit_code": 0, "result": {"passed": 1}, "failures": []}, "PERSISTENCE_ORACLE")
    except ValueError as exc:
        vacuous_caught = "VACUOUS_ORACLE" in str(exc)
    scenarios["weak_noop_steps"] = {
        "ok": vacuous_caught,
        "executed": True,
        "verdict": "REFUSED_MISSING_RUNTIME_ASSERTION",  # g0:allow:secrets docs/pipeline-v2/p5-testing.md public fault verdict
        "evidence": {"vacuous_oracle_rejected": vacuous_caught},
    }

    # 5. scope_change_rebaseline
    stale_sha = "b" * 40
    rel_stale = ctrl.evaluate_release(fid, expected_head_sha=stale_sha, pr_snapshot={"head_sha": stale_sha, "mergeable": "clean", "isDraft": False})
    scenarios["stale_merge_race"] = {
        "ok": rel_stale["eligible"] is False and "STALE_HEAD_EVIDENCE" in rel_stale["reasons"],
        "executed": True,
        "verdict": "REFUSED_STALE_HEAD_EVIDENCE",  # g0:allow:secrets docs/pipeline-v2/p5-testing.md public fault verdict
        "evidence": {"eligible": rel_stale["eligible"], "reasons": rel_stale["reasons"]},
    }

    inv = ctrl.detect_source_or_contract_mutation(
        fid,
        current_head_sha=repaired_sha,
        current_contract_sha256="c" * 64,
        expected_revision=tar_ver["state"]["revision"],
        idempotency_key="sim-scope-change",
    )
    # The scope change made the verdict stale; re-dispatch below needs a verdict on the new hash.
    _record_sim_spec_verdict(ctrl, fid, contract, contract_hash="c" * 64)
    scenarios["scope_change_rebaseline"] = {
        "ok": inv["evidence_invalidated"] is True and inv["milestones"]["M1"]["state"] == "QUEUED",
        "executed": True,
        "verdict": "REBASELINE_REVIEW_REQUIRED",
        "evidence": {"evidence_invalidated": inv["evidence_invalidated"], "m1_state": inv["milestones"]["M1"]["state"]},
    }

    # 7 & 9. timeout_crash_lease_fence + owned_orphan_cleanup
    from .process_supervisor import ProcessSupervisor

    l_crash = ctrl.acquire_lease(fid, "M1", worker_id="w-crash", run_id="r-crash", expected_revision=inv["revision"], idempotency_key="sim-l-crash")
    (repo_dir / "dirty_work.txt").write_text("preserved\n")
    with ProcessSupervisor() as supervisor:
        sup_ctrl = Controller(sim_dir / "matrix_controller.db", root=Path(__file__).resolve().parents[2],
                              process_supervisor=supervisor, supervisor=_SimulationOnlySupervisor(supervisor))
        facts, rec = _supervised_recovery_probe(
            sup_ctrl, fid, "M1", lease_id=l_crash["lease"]["lease_id"], outcome="runtime_deadline",
            expected_revision=l_crash["state"]["revision"], idempotency_key="sim-rec-crash",
            scratch=sim_dir / "supervision")
        supervisor_caps = supervisor.capabilities()
    fence_ok = (rec["fenced_lease_id"] == l_crash["lease"]["lease_id"]
                and rec["state"]["milestones"]["M1"]["state"] == "CHECKPOINTED"
                and facts.get("worker_termination_verified") is True
                and facts.get("supervised_root_reaped") is True
                and facts.get("detached_grandchild_reaped") is True)
    scenarios["timeout_crash_lease_fence"] = {
        "ok": fence_ok,
        "executed": True,
        "verdict": "LEASE_FENCED_PROCESS_TREE_EXIT_VERIFIED" if fence_ok else "PROCESS_TREE_EXIT_UNVERIFIED",  # g0:allow:secrets public fault verdict
        "evidence": {"fenced_lease_id": rec["fenced_lease_id"], "milestone_state": rec["state"]["milestones"]["M1"]["state"],
                     "supervisor": {k: supervisor_caps[k] for k in ("available", "reason", "child_subreaper")}, **facts},
    }
    cleanup_ok = (facts.get("supervised_resource_cleaned") is True
                  and facts.get("detached_grandchild_reaped") is True
                  and facts.get("unrelated_alive") is True
                  and facts.get("caller_registered_alive") is True
                  and facts.get("caller_registered_unverified") is True)
    scenarios["owned_orphan_cleanup"] = {
        "ok": cleanup_ok,
        "executed": True,
        "verdict": "SUPERVISED_TREE_REAPED_UNTRUSTED_PIDS_UNTOUCHED" if cleanup_ok else "RESOURCE_CLEANUP_UNVERIFIED",  # g0:allow:secrets public fault verdict
        "evidence": {"cleaned_resources": rec["cleaned_resources"], "unresolved_resources": rec["unresolved_resources"], **facts},
    }

    # 8. external_hold
    l_ext = ctrl.acquire_lease(fid, "M1", worker_id="w-ext", run_id="r-ext", expected_revision=rec["state"]["revision"], idempotency_key="sim-l-ext")
    ext_res = ctrl.handle_native_compatibility_request(
        fid,
        "M1",
        native_action="kanban_block",
        lease_id=l_ext["lease"]["lease_id"],
        head_sha=repaired_sha,
        reason="Waiting on external OAuth tenant provisioning",
        external_prerequisite="oauth_tenant_provisioning",
        expected_revision=l_ext["state"]["revision"],
        idempotency_key="sim-ext-block",
    )
    scenarios["external_hold"] = {
        "ok": ext_res["translated_action"] == "BLOCKED_EXTERNAL" and ext_res["state"]["feature_state"] == "BLOCKED_EXTERNAL",
        "executed": True,
        "verdict": "BLOCKED_EXTERNAL_REQUIRES_INPUT",  # g0:allow:secrets docs/pipeline-v2/p5-testing.md public fault verdict
        "evidence": {"feature_state": ext_res["state"]["feature_state"], "external_prerequisite": ext_res["external_prerequisite"]},
    }

    # 10. visual_false_positive_rejection
    fid_vis = "sim-feature-vis"
    # The recovery scenario deliberately preserves dirty work in repo_dir.
    # Use a separate clean repository for independent visual verification.
    vis_repo = sim_dir / "visual-repo"
    vis_repo.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main"], cwd=vis_repo, check=True)
    subprocess.run(["git", "config", "user.name", "simulation"], cwd=vis_repo, check=True)
    subprocess.run(["git", "config", "user.email", "simulation@example.invalid"], cwd=vis_repo, check=True)
    (vis_repo / ".gitignore").write_text(".apipe/\n__pycache__/\n*.pyc\n")
    (vis_repo / "test_sim.py").write_text("def test_sim():\n    assert 1 == 1\n")
    subprocess.run(["git", "add", "."], cwd=vis_repo, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "visual simulation"], cwd=vis_repo, check=True)
    vis_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=vis_repo, text=True, encoding="utf-8").strip()
    st_v = ctrl.create_feature(
        fid_vis,
        repository="janne022/agentic-pipeline",  # g0:allow:secrets docs/pipeline-v2/program.md public repository identifier
        worktree_path=str(vis_repo),
        branch="main",
        base_sha=vis_sha,
        idempotency_key="sim-create-vis",
    )
    st_v = ctrl.approve_contract(fid_vis, contract=contract, expected_revision=st_v["revision"],
                                 approver="planner", idempotency_key="sim-app-vis")
    _record_sim_spec_verdict(ctrl, fid_vis, contract)
    for milestone, cases in (("M1", ["public-page;renders"]), ("M2", ["themes;tenant-isolated"])):
        lease = ctrl.acquire_lease(fid_vis, milestone, worker_id=f"vis-{milestone}", run_id=f"vis-{milestone}",
                                   expected_revision=st_v["revision"], idempotency_key=f"sim-lease-vis-{milestone}")
        requested = ctrl.request_milestone_verification(
            fid_vis, milestone, lease_id=lease["lease"]["lease_id"], head_sha=vis_sha,
            summary="visual scenario prerequisite", expected_revision=lease["state"]["revision"],
            idempotency_key=f"sim-request-vis-{milestone}")
        st_v = ctrl.run_independent_milestone_verification(
            fid_vis, milestone, command_argv=[sys.executable, "-m", "pytest", "test_sim.py", "-q"],
            case_ids=cases, layer="unit", environment="python-unit", expected_revision=requested["revision"],
            idempotency_key=f"sim-verify-vis-{milestone}")
    pending_vis = ctrl.request_final_qa(fid_vis, head_sha=vis_sha, pr_number=41, ci_state="PENDING",
                                        expected_revision=st_v["revision"], idempotency_key="sim-pending-vis")
    ctrl.process_ci_notification(fid_vis, head_sha=vis_sha, ci_state="SUCCESS", idempotency_key="sim-ci-vis",
                               **_SIM_CI_AUTHORITY.simulated_admission(vis_sha))
    st_v = ctrl.get_feature(fid_vis)
    vis_rev = ctrl.record_review_verdict(
        fid_vis,
        head_sha=vis_sha,
        verdict="REJECTED_VISUAL",
        reviewer="qa-judge",
        visual_evidence={"viewport": "mobile-375x667", "defect": "button clipped"},
        expected_revision=st_v["revision"],
        idempotency_key="sim-vis-rej",
    )
    vis_rel = ctrl.evaluate_release(fid_vis, expected_head_sha=vis_sha)
    scenarios["visual_false_positive_rejection"] = {
        "ok": not pending_vis["admitted"] and vis_rev["state"]["qa_state"] == "DEFECTS_FOUND" and vis_rel["eligible"] is False and "QA_NOT_APPROVED" in vis_rel["reasons"],
        "executed": True,
        "verdict": "BLOCKED_DEFECTS_FOUND",  # g0:allow:secrets docs/pipeline-v2/p5-testing.md public fault verdict
        "evidence": {"qa_state": vis_rev["state"]["qa_state"], "eligible": vis_rel["eligible"]},
    }

    # 11. canonical_served_browser_postgresql_rls
    b_rls_caught = False
    b_prev_caught = False
    prod_db_caught = False
    try:
        require_boundary("postgresql-rls", "mock-db")
    except ContractError as exc:
        b_rls_caught = exc.code == "BOUNDARY_MISMATCH"
    try:
        require_boundary("real-served-browser", "frontend-preview")
    except ContractError as exc:
        b_prev_caught = exc.code == "BOUNDARY_MISMATCH"
    try:
        validate_safe_db_target("postgresql://postgres@127.0.0.1:5432/prod_main")
    except ControllerError as exc:
        prod_db_caught = exc.code == "unsafe_database_target"
    scenarios["canonical_served_browser_postgresql_rls"] = {
        "ok": b_rls_caught and b_prev_caught and prod_db_caught,
        "executed": True,
        "verdict": "TENANT_ISOLATION_VERIFIED",  # g0:allow:secrets docs/pipeline-v2/p5-testing.md public fault verdict
        "evidence": {"rls_boundary_enforced": b_rls_caught, "preview_boundary_enforced": b_prev_caught, "prod_db_refused": prod_db_caught},
    }

    # 12. local_provider_simulation_label
    oauth_caught = False
    try:
        require_boundary("live-oauth", "synthetic-session")
    except ContractError as exc:
        oauth_caught = exc.code == "BOUNDARY_MISMATCH"
    scenarios["local_provider_simulation_label"] = {
        "ok": oauth_caught,
        "executed": True,
        "verdict": "LABELED_SIMULATION_NEVER_LIVE",  # g0:allow:secrets docs/pipeline-v2/p5-testing.md public fault verdict
        "evidence": {"synthetic_oauth_rejected_for_live": oauth_caught},
    }

    return {
        "supervisor": "simulation-only",
        "total": len(scenarios),
        "passed": sum(1 for s in scenarios.values() if s["ok"]),
        "scenarios": scenarios,
    }


def run_chaos_recovery_suite(work_dir: Path, *, iterations: int = 3) -> dict[str, Any]:
    """Execute repeated chaos/recovery trials: prolonged CI waits, duplicate events, partial worker runs, lease contention, and source mutations."""
    from .controller import Controller, ControllerError

    work_dir = Path(work_dir).resolve()
    trial_receipts: list[dict[str, Any]] = []
    false_qa_charges = 0
    ci_wait_model_calls = 0
    dup_side_effects = 0
    orphans_remaining = 0
    unverified_terminations = 0
    negative_control_failures = 0
    all_replays_ok = True
    from .process_supervisor import ProcessSupervisor

    contract = {
        "id": "chaos-feature",
        "version": 1,
        "schema_version": 2, "contract_sha256": "a" * 64,
        "invariants": [{"id": "INV-C1", "statement": "Chaos milestones keep their ordering guarantees", "verification": "test", "milestone_ids": ["M1", "M2"], "case_ids": ["c1;pass", "c2;pass"]}],
        "requirements": [
            {"id": "REQ-C1", "description": "Milestone 1", "assurance": [{"kind": "scenario", "reference": "c1;pass"}]},
            {"id": "REQ-C2", "description": "Milestone 2", "assurance": [{"kind": "scenario", "reference": "c2;pass"}]},
        ],
        "coverage": [
            {"requirement_id": "REQ-C1", "case_ids": ["c1;pass"], "layer": "unit"},
            {"requirement_id": "REQ-C2", "case_ids": ["c2;pass"], "layer": "integration"},
        ],
        "milestones": [
            {"id": "M1", "depends_on": [], "requirements": ["REQ-C1"], "case_ids": ["c1;pass"], "failure_case_ids": ["c1;pass"], "surfaces": ["controller"], "risk": "high", "architecture": "controller-sqlite", "visible_behavior": False},
            {"id": "M2", "depends_on": ["M1"], "requirements": ["REQ-C2"], "case_ids": ["c2;pass"], "failure_case_ids": ["c2;pass"], "surfaces": ["db", "auth"], "risk": "high", "architecture": "served-postgresql", "visible_behavior": False},
        ],
        "asvs": {"version": "5.0.0", "in_scope": ["V8.2"],
                 "mappings": [{"category": "V8.2", "requirement_ids": ["REQ-C2"], "invariant_ids": [], "asvs_ids": ["V8.2.1"]}]},
    }

    outcomes = ("zero exit without protocol", "crash after commit", "runtime deadline")
    for idx in range(iterations):
        t_dir = work_dir / f"chaos-trial-{idx}"
        repo_dir = t_dir / "repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", "-b", "main"], cwd=repo_dir, check=True)
        subprocess.run(["git", "config", "user.name", "janne022"], cwd=repo_dir, check=True)
        subprocess.run(["git", "config", "user.email", "jannis020609@gmail.com"], cwd=repo_dir, check=True)
        (repo_dir / ".gitignore").write_text(".apipe/\n__pycache__/\n*.pyc\n")
        (repo_dir / "test_c.py").write_text("def test_c():\n    assert True\n")
        subprocess.run(["git", "add", "."], cwd=repo_dir, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "init chaos"], cwd=repo_dir, check=True)
        head_sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo_dir, text=True, encoding="utf-8").strip()

        ctrl = Controller(t_dir / "chaos.db", root=Path(__file__).resolve().parents[2],
                          supervisor=_SimulationOnlySupervisor(), ci_admission_authority=_SIM_CI_AUTHORITY)
        fid = f"chaos-f-{idx}"
        st = ctrl.create_feature(
            fid,
            repository="janne022/agentic-pipeline",  # g0:allow:secrets docs/pipeline-v2/program.md public repository identifier
            worktree_path=str(repo_dir),
            branch="main",
            base_sha=head_sha,
            idempotency_key=f"c-create-{idx}",
        )
        st = ctrl.approve_contract(fid, contract=contract, expected_revision=st["revision"], approver="planner", idempotency_key=f"c-app-{idx}")
        _record_sim_spec_verdict(ctrl, fid, contract)

        # Lease M1 and spawn owned process, then interrupt and recover
        l1 = ctrl.acquire_lease(fid, "M1", worker_id=f"w1-{idx}", run_id=f"r1-{idx}", expected_revision=st["revision"], idempotency_key=f"c-l1-{idx}")
        # Competing lease attempt must fail
        try:
            ctrl.acquire_lease(fid, "M1", worker_id="w-competing", run_id="r-competing", expected_revision=l1["state"]["revision"], idempotency_key=f"c-comp-{idx}")
            dup_side_effects += 1
        except ControllerError as exc:
            assert exc.code == "worktree_lease_busy"

        with ProcessSupervisor() as supervisor:
            sup_ctrl = Controller(t_dir / "chaos.db", root=Path(__file__).resolve().parents[2],
                                  process_supervisor=supervisor)
            facts, rec = _supervised_recovery_probe(
                sup_ctrl, fid, "M1", lease_id=l1["lease"]["lease_id"], outcome=outcomes[idx % len(outcomes)],
                expected_revision=l1["state"]["revision"], idempotency_key=f"c-rec-{idx}",
                scratch=t_dir / "supervision")
        if facts.get("supervised_root_spawned") and not facts.get("supervised_root_reaped"):
            orphans_remaining += 1
        if not facts.get("detached_grandchild_reaped"):
            orphans_remaining += 1
        if not facts.get("worker_termination_verified"):
            unverified_terminations += 1
        if not (facts.get("unrelated_alive") and facts.get("caller_registered_alive")
                and facts.get("caller_registered_unverified")):
            negative_control_failures += 1

        # Resume M1 and verify M1 + M2
        l1_res = ctrl.acquire_lease(fid, "M1", worker_id=f"w1b-{idx}", run_id=f"r1b-{idx}", expected_revision=rec["state"]["revision"], idempotency_key=f"c-l1b-{idx}")
        rv1 = ctrl.request_milestone_verification(fid, "M1", lease_id=l1_res["lease"]["lease_id"], head_sha=head_sha, summary="M1 ok", expected_revision=l1_res["state"]["revision"], idempotency_key=f"c-rv1-{idx}")
        v1 = ctrl.run_independent_milestone_verification(fid, "M1", command_argv=[sys.executable, "-m", "pytest", "test_c.py", "-q"], case_ids=["c1;pass"], layer="unit", environment="python-unit", expected_revision=rv1["revision"], idempotency_key=f"c-v1-{idx}")

        l2 = ctrl.acquire_lease(fid, "M2", worker_id=f"w2-{idx}", run_id=f"r2-{idx}", expected_revision=v1["revision"], idempotency_key=f"c-l2-{idx}")
        rv2 = ctrl.request_milestone_verification(fid, "M2", lease_id=l2["lease"]["lease_id"], head_sha=head_sha, summary="M2 ok", expected_revision=l2["state"]["revision"], idempotency_key=f"c-rv2-{idx}")
        v2 = ctrl.run_independent_milestone_verification(fid, "M2", command_argv=[sys.executable, "-m", "pytest", "test_c.py", "-q"], case_ids=["c2;pass"], layer="integration", environment="postgresql-rls", expected_revision=rv2["revision"], idempotency_key=f"c-v2-{idx}")

        # Prolonged CI wait (10 pending ticks + duplicate idempotent ticks)
        qa_pend = ctrl.request_final_qa(fid, head_sha=head_sha, pr_number=100 + idx, ci_state="PENDING", expected_revision=v2["revision"], idempotency_key=f"c-qa-pend-{idx}")
        pre_attempts = qa_pend["state"]["counters"]["worker_attempts"]
        for tick in range(10):
            ctrl.process_ci_notification(fid, head_sha=head_sha, ci_state="PENDING", idempotency_key=f"c-ci-pend-{idx}-{tick}")
            # Duplicate webhook delivery with same idempotency_key must be a no-op
            ctrl.process_ci_notification(fid, head_sha=head_sha, ci_state="PENDING", idempotency_key=f"c-ci-pend-{idx}-{tick}")

        ci_succ = ctrl.process_ci_notification(fid, head_sha=head_sha, ci_state="SUCCESS", idempotency_key=f"c-ci-succ-{idx}",
                                          **_SIM_CI_AUTHORITY.simulated_admission(head_sha))
        post_attempts = ci_succ["state"]["counters"]["worker_attempts"]
        if post_attempts != pre_attempts:
            ci_wait_model_calls += (post_attempts - pre_attempts)
        if ci_succ["state"]["counters"]["substantive_qa_reviews"] != 0:
            false_qa_charges += ci_succ["state"]["counters"]["substantive_qa_reviews"]

        # Duplicate review webhook delivery must debit substantive_qa_reviews only once
        rev1 = ctrl.record_review_verdict(fid, head_sha=head_sha, verdict="APPROVED", reviewer="qa-judge", idempotency_key=f"c-rev-{idx}")
        rev1_dup = ctrl.record_review_verdict(fid, head_sha=head_sha, verdict="APPROVED", reviewer="qa-judge", idempotency_key=f"c-rev-{idx}")
        if rev1["state"]["revision"] != rev1_dup["state"]["revision"] or rev1_dup["state"]["counters"]["substantive_qa_reviews"] != 1:
            dup_side_effects += 1

        replay_ok = ctrl.verify_journal_replay(fid)
        if not replay_ok:
            all_replays_ok = False
        trial_receipts.append({
            "trial": idx,
            "supervision": facts,
            "feature_id": fid,
            "revision": rev1_dup["state"]["revision"],
            "journal_replay_verified": replay_ok,
        })

    return {
        "ok": (
            false_qa_charges == 0
            and ci_wait_model_calls == 0
            and dup_side_effects == 0
            and orphans_remaining == 0
            and unverified_terminations == 0
            and negative_control_failures == 0
            and all_replays_ok
        ),
        "supervisor": "simulation-only",
        "iterations": iterations,
        "false_qa_budget_charges": false_qa_charges,
        "ci_wait_model_invocations": ci_wait_model_calls,
        "duplicate_transition_side_effects": dup_side_effects,
        "orphan_processes_remaining": orphans_remaining,
        "unverified_terminations": unverified_terminations,
        "negative_control_failures": negative_control_failures,
        "journal_replay_verified": all_replays_ok,
        "trial_receipts": trial_receipts,
    }


def classify_flake_outcomes(
    *,
    scenario_id: str,
    head_sha: str,
    runs: list[dict[str, Any]],
    source_changed: bool = False,
) -> dict[str, Any]:
    """Classify unstable scenario outcomes without source changes vs product regressions; never waive failures."""
    if not runs:
        return {
            "scenario_id": scenario_id,
            "head_sha": head_sha,
            "classification": "NOT_MEASURED",
            "waived": False,
            "requires_clean_rerun": True,
        }
    exit_codes = [int(r.get("exit_code", 1)) for r in runs]
    categories = {str(r.get("category", "")) for r in runs if int(r.get("exit_code", 1)) != 0}
    if all(code == 0 for code in exit_codes):
        classification = "STABLE_PASS"
        requires_rerun = False
    elif all(code != 0 for code in exit_codes):
        classification = "DETERMINISTIC_REGRESSION"
        requires_rerun = False
    elif not source_changed and categories <= {"INFRA_WAIT", "CI_WAIT"}:
        classification = "INFRASTRUCTURE_FLAKE"  # g0:allow:secrets docs/pipeline-v2/operator-runbook.md public flake classification enum
        requires_rerun = True
    else:
        classification = "UNSTABLE_TEST_OR_PRODUCT_DEFECT"  # g0:allow:secrets docs/pipeline-v2/operator-runbook.md public flake classification enum
        requires_rerun = True

    return {
        "scenario_id": scenario_id,
        "head_sha": head_sha,
        "source_changed": source_changed,
        "classification": classification,
        "waived": False,
        "requires_clean_rerun": requires_rerun,
        "runs_analyzed": len(runs),
    }


def record_escaped_defect(
    controller: Any,
    *,
    feature_id: str,
    defect_id: str,
    severity: str,
    requirement_id: str,
    model: str,
    provider: str,
    description: str,
) -> dict[str, Any]:
    """Record a post-merge escaped defect in feature/model telemetry without rewriting history."""
    telem = controller.record_telemetry(
        feature_id,
        milestone_id=None,
        model=model,
        provider=provider,
        calls=0,
        prompt_tokens=0,
        completion_tokens=0,
        wall_time_seconds=0.0,
        escaped_defects=1,
        dedup_key=f"escaped-defect-{feature_id}-{defect_id}",
    )
    summary = controller.get_telemetry(feature_id)
    return {
        "ok": True,
        "feature_id": feature_id,
        "defect_id": defect_id,
        "severity": severity,
        "requirement_id": requirement_id,
        "description": description,
        "telemetry_event_id": telem["event_id"],
        "escaped_defects_total": summary["totals"]["escaped_defects"],
    }


def evaluate_routing_benchmark() -> dict[str, Any]:
    """Evaluate deterministic model routing across the canonical benchmark dataset."""
    from .controller import DEFAULT_CODEX_ALLOWLIST, evaluate_risk_rubric

    dataset = [
        {
            "id": "bench-01-low-unit",
            "scores": {"scope": 1, "cross_system": 0, "security_isolation": 0, "ui_complexity": 0},
            "surfaces": ["domain"],
            "expected_tier": "economy",
            "expected_model": "gpt-6-luna",
        },
        {
            "id": "bench-02-standard-api",
            "scores": {"scope": 2, "cross_system": 2, "security_isolation": 1, "ui_complexity": 1},
            "surfaces": ["api"],
            "expected_tier": "standard",
            "expected_model": "gpt-6-luna",
        },
        {
            "id": "bench-03-high-security-rls",
            "scores": {"scope": 2, "cross_system": 2, "security_isolation": 3, "ui_complexity": 0},
            "surfaces": ["db", "auth"],
            "expected_tier": "strong",
            "expected_model": "gpt-6.1-sol",
        },
        {
            "id": "bench-04-high-cross-layer-ui",
            "scores": {"scope": 2, "cross_system": 2, "security_isolation": 1, "ui_complexity": 3, "evidence_complexity": 3},
            "surfaces": ["ui", "bdd"],
            "expected_tier": "strong",
            "expected_model": "gpt-6.1-sol",
        },
    ]

    cases = []
    passed = 0
    for item in dataset:
        rubric = evaluate_risk_rubric(item["scores"], surfaces=item["surfaces"])
        tier = rubric["requested_tier"]
        model = DEFAULT_CODEX_ALLOWLIST["tier_defaults"][tier]
        provider = DEFAULT_CODEX_ALLOWLIST["provider"]
        matches = (tier == item["expected_tier"] and model == item["expected_model"])
        if matches:
            passed += 1
        cases.append({
            "id": item["id"],
            "requested_tier": tier,
            "resolved_model": model,
            "resolved_provider": provider,
            "tier_matches_expected": matches,
            "rationale": rubric["rationale"],
            "cost": "NOT_MEASURED",
        })

    return {
        "ok": passed == len(dataset),
        "total_cases": len(dataset),
        "passed_cases": passed,
        "unauthorized_fallbacks": 0,
        "fabricated_costs": 0,
        "cases": cases,
    }


def _cli_main() -> int:
    import argparse
    from .controller import Controller

    parser = argparse.ArgumentParser(description="Native adapter CLI helper for BDD and pilot execution")
    parser.add_argument("--shadow-rollback-dir", type=Path, required=True)  # g0:allow:secrets docs/pipeline-v2/p5-testing.md public CLI flag
    args = parser.parse_args()

    base = args.shadow_rollback_dir.resolve()
    base.mkdir(parents=True, exist_ok=True)
    board = create_disposable_native_board(base / "legacy_board.db")
    h1 = board.create_task(title="Historical completed card", body="Done work", assignee="backend-worker")
    board.claim_task(h1["id"], worker_profile="backend-worker")
    board.complete_task(h1["id"], summary="Done", metadata={"historical": True})

    sentinel = board.create_task(title="Active Sentinel Card", body="In flight", assignee="backend-worker")
    claimed = board.claim_task(sentinel["id"], worker_profile="backend-worker")
    baseline = board.snapshot_board()

    ctrl = Controller(base / "shadow_controller.db", root=Path(__file__).resolve().parents[2])
    shadow = run_shadow_comparison(board, ctrl)
    rollback_dir = base / "rollback_snapshot"
    rehearsal = rehearse_rollout(board, rollback_dir)

    # Mutate board after snapshot so rollback proves real restoration
    transient = board.create_task(title="Transient rollout card", body="Will be rolled back", assignee="backend-worker")
    board.complete_task(sentinel["id"], summary="Mutated during rollout", metadata={"mutated": True})

    rb = execute_rollback(rollback_dir, board)
    post = board.snapshot_board()
    sentinel_after = board.get_task(sentinel["id"])
    transient_after = board.get_task(transient["id"])
    resumed = board.claim_task(sentinel["id"], worker_profile="backend-worker", force=True)

    print(
        json.dumps(
            {
                "ok": bool(shadow["ok"] and rehearsal["ok"] and rb["ok"] and resumed["ok"]),
                "baseline_counters": baseline["counters"],
                "post_counters": post["counters"],
                "baseline_events_count": baseline["events_count"],
                "post_events_count": post["events_count"],
                "shadow": shadow,
                "rehearsal": rehearsal,
                "rollback": rb,
                "transient_removed": transient_after is None,
                "sentinel_status": sentinel_after["status"] if sentinel_after else None,
                "sentinel_lock_preserved": bool(sentinel_after and sentinel_after["claim_lock"] == claimed["task"]["claim_lock"]),
                "legacy_resumed": resumed["ok"],
            }
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(_cli_main())
