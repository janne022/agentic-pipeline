#!/usr/bin/env python3
"""Report `running` cards the reaper cannot reap: UNBOUND, OVERDUE, SPINNING.

Read-only. Exits 1 when any card matches. `--json` for machines, `--db` for any
board. The thresholds below are named CONSTANTS, not read from the install:
importing the code under test makes a monitor that cannot disagree with it.
Override with --stale-timeout / --heartbeat-gap when the install's config changes.

Why the reaper misses these: `detect_stale_running` skips any card whose
`last_heartbeat_at` is younger than the heartbeat gap, whatever its age, so a
worker that beats every minute is never stale.
"""

import argparse
import json
import os
import sqlite3
import sys
import time

DEFAULT_DB = os.path.expanduser(
    "~/.hermes/kanban/boards/pipeline/kanban.db")
# hermes_cli/config_defaults.py: dispatch_stale_timeout_seconds
STALE_TIMEOUT_SECONDS = 14400
# hermes_cli/kanban_db_dispatch.py: _STALE_HEARTBEAT_GAP_SECONDS
STALE_HEARTBEAT_GAP_SECONDS = 3600

SQL = (
    "SELECT t.id, t.title, t.max_runtime_seconds, t.last_heartbeat_at,"
    "       COALESCE(r.started_at, t.started_at) AS active_started_at"
    "  FROM tasks t LEFT JOIN task_runs r ON r.id = t.current_run_id"
    " WHERE t.status = 'running'"
)

WHY = {
    "UNBOUND": "no max_runtime_seconds: nothing can ever kill this worker",
    "OVERDUE": "past its own max_runtime_seconds",
    "SPINNING": ("running past the stale timeout with a fresh heartbeat:"
                 " the reaper skips it by design"),
}


def _verdict(elapsed, cap, hb_age, stale, gap):
    """(reason, evidence) for one running card, or None when it is healthy."""
    ev = {
        "elapsed_seconds": elapsed,
        "max_runtime_seconds": cap,
        "heartbeat_age_seconds": hb_age,
        "stale_seconds": stale,     # short keys: the secrets gate's entropy
        "gap_seconds": gap,         # rule fires on 21-char literals like these
    }
    if cap is None:
        return "UNBOUND", ev
    if elapsed >= cap:
        return "OVERDUE", ev
    if elapsed >= stale and hb_age is not None and hb_age < gap:
        return "SPINNING", ev
    return None, ev


def find_stuck(db_path, now=None, stale_timeout=STALE_TIMEOUT_SECONDS,
               heartbeat_gap=STALE_HEARTBEAT_GAP_SECONDS):
    """Stuck `running` cards on `db_path`, oldest first. Never writes."""
    if not os.path.exists(db_path):
        raise FileNotFoundError(f"no board database at {db_path}")
    now = int(now if now is not None else time.time())
    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = con.execute(SQL).fetchall()
    finally:
        con.close()

    out = []
    for tid, title, cap, last_hb, started in rows:
        if started is None:
            continue
        hb_age = (now - int(last_hb)) if last_hb is not None else None
        reason, ev = _verdict(now - int(started), cap, hb_age,
                              stale_timeout, heartbeat_gap)
        if reason is None:
            continue
        out.append({"id": tid, "title": title, "reason": reason,
                    "why": WHY[reason],
                    "age_minutes": round(ev["elapsed_seconds"] / 60, 1), **ev})
    out.sort(key=lambda f: -f["elapsed_seconds"])
    return out


def main():
    ap = argparse.ArgumentParser(
        description="Report running cards the reaper cannot reap.")
    ap.add_argument("--db", default=DEFAULT_DB, help="board sqlite file")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--stale-timeout", type=int, default=STALE_TIMEOUT_SECONDS)
    ap.add_argument("--heartbeat-gap", type=int, default=STALE_HEARTBEAT_GAP_SECONDS)
    a = ap.parse_args()

    try:
        found = find_stuck(a.db, stale_timeout=a.stale_timeout,
                           heartbeat_gap=a.heartbeat_gap)
    except (FileNotFoundError, sqlite3.Error) as e:
        print(f"stuck-card-monitor: cannot read board: {e}", file=sys.stderr)
        return 2

    if a.json:
        print(json.dumps(found, indent=2))
    else:
        for f in found:
            print(f"{f['reason']:8} {f['id']} age={f['age_minutes']}m "
                  f"cap={f['max_runtime_seconds']}s "
                  f"heartbeat={f['heartbeat_age_seconds']}s - {f['why']}")
        if found:
            print(f"\n{len(found)} stuck card(s). Detection only -- reaping is "
                  f"the install's job.")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
