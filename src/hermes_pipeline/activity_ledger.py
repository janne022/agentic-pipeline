"""Activity ledger: record which agent made each tool call, and report it.

A Claude Code hook payload (PostToolUse, SubagentStart, SubagentStop, Stop) is
reduced to a fixed set of fields and appended to
`<root>/.hermes/runs/<session_id>.jsonl`. Command text, prompts and file
contents are never stored: they may hold secrets. See docs/activity-ledger.md.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

WRITE_TOOLS = frozenset({"Write", "Edit", "MultiEdit", "NotebookEdit"})
SPAWN_TOOLS = frozenset({"Agent", "Task"})
_SESSION_RE = re.compile(r"[A-Za-z0-9_-]+")
MAX_STOP_LINES = 5000
MAX_LINE_BYTES = 4096


def git_toplevel(start: str | Path | None) -> Path | None:
    """Git toplevel of `start`, or None when it is not inside a repository."""
    if not start:
        return None
    try:
        out = subprocess.run(
            ["git", "-C", str(start), "rev-parse", "--show-toplevel"],
            capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    top = out.stdout.strip()
    return Path(top) if out.returncode == 0 and top else None


def find_root(payload: dict, env: dict | None = None) -> Path | None:
    import os

    env = os.environ if env is None else env
    return git_toplevel(env.get("CLAUDE_PROJECT_DIR")) or git_toplevel(payload.get("cwd"))


def _clean(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def build_entry(payload: dict) -> dict:
    """The ledger line for one payload: only the documented safe fields."""
    tool = _clean(payload.get("tool_name"))
    tool_input = payload.get("tool_input")
    if not isinstance(tool_input, dict):
        tool_input = {}
    agent_id = _clean(payload.get("agent_id"))
    agent_type = _clean(payload.get("agent_type"))
    actor = (agent_type or "main") if not agent_id else (agent_type or "subagent")
    path = None
    if tool in WRITE_TOOLS:
        path = _clean(tool_input.get("file_path")) or _clean(tool_input.get("notebook_path"))
    entry = {
        "ts": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "event": _clean(payload.get("hook_event_name")),
        "actor": actor,
        "agent_id": agent_id,
        "tool": tool,
        "path": path,
    }
    if tool in SPAWN_TOOLS:
        entry["spawn"] = _clean(tool_input.get("subagent_type")) or "general-purpose"
        entry["model"] = _clean(tool_input.get("model"))
    return entry


def record(payload: dict, root: Path | None = None) -> None:
    """Append one ledger line for `payload`. `root` None resolves it from env/cwd."""
    session = payload.get("session_id")
    if not isinstance(session, str) or not _SESSION_RE.fullmatch(session):
        return
    if root is None:
        root = find_root(payload)
        if root is None:
            return
    runs = Path(root) / ".hermes" / "runs"
    runs.mkdir(parents=True, exist_ok=True)
    ignore = runs / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    line = json.dumps(build_entry(payload), separators=(",", ":"))
    data = (line + "\n").encode("utf-8")
    if len(data) > MAX_LINE_BYTES:  # a pathological path; keep the append atomic
        entry = json.loads(line)
        entry["path"] = None
        data = (json.dumps(entry, separators=(",", ":")) + "\n").encode("utf-8")
    with open(runs / f"{session}.jsonl", "ab") as fh:
        fh.write(data)


def parse_lines(raw: list[str]) -> list[dict]:
    out = []
    for line in raw:
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def summarize(entries: list[dict]) -> dict:
    """Per actor: tool-call tallies by tool, write count, spawns by type."""
    result: dict[str, dict] = {}
    for e in entries:
        actor = e.get("actor") or "main"
        row = result.setdefault(actor, {"calls": {}, "writes": 0, "spawns": {}})
        tool = e.get("tool")
        if tool:
            row["calls"][tool] = row["calls"].get(tool, 0) + 1
            if tool in WRITE_TOOLS:
                row["writes"] += 1
        if e.get("spawn"):
            row["spawns"][e["spawn"]] = row["spawns"].get(e["spawn"], 0) + 1
    return result


def _fmt_counts(tallies: dict[str, int], sep: str = " ") -> str:
    return ", ".join(f"{k}{sep}{v}" for k, v in sorted(tallies.items())) or "-"


def format_table(summary: dict) -> str:
    if not summary:
        return "no activity recorded"
    header = ("actor", "calls", "writes", "tools", "spawned")
    rows = [header]
    for actor in sorted(summary, key=lambda a: (a != "main", a)):
        r = summary[actor]
        rows.append((
            actor,
            str(sum(r["calls"].values())),
            str(r["writes"]),
            _fmt_counts(r["calls"], "="),
            _fmt_counts(r["spawns"], "="),
        ))
    widths = [max(len(row[i]) for row in rows) for i in range(len(header))]
    return "\n".join(
        "  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip() for row in rows
    )


def turn_line(entries: list[dict]) -> str:
    """`this turn: main 0 edits · frontend-worker 14 edits · spawned: qa-judge×1`."""
    summary = summarize(entries)
    parts = []
    for actor in sorted(summary, key=lambda a: (a != "main", a)):
        n = summary[actor]["writes"]
        parts.append(f"{actor} {n} edit{'' if n == 1 else 's'}")
    spawned: dict[str, int] = {}
    for r in summary.values():
        for k, v in r["spawns"].items():
            spawned[k] = spawned.get(k, 0) + v
    if spawned:
        parts.append("spawned: " + ", ".join(f"{k}×{v}" for k, v in sorted(spawned.items())))
    if not parts:
        return "this turn: no recorded activity"
    return "this turn: " + " · ".join(parts)


def since_last_stop(entries: list[dict]) -> list[dict]:
    """Lines after the previous Stop, excluding the current (final) Stop line."""
    stops = [i for i, e in enumerate(entries) if e.get("event") == "Stop"]
    if stops and stops[-1] == len(entries) - 1:
        end = len(entries) - 1
        start = stops[-2] + 1 if len(stops) > 1 else 0
    else:
        end = len(entries)
        start = stops[-1] + 1 if stops else 0
    return entries[start:end]


def read_tail(path: Path, limit: int = MAX_STOP_LINES) -> list[dict]:
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        tail = deque(fh, maxlen=limit)  # streams; memory bounded to `limit` entries
    return parse_lines(tail)


def hook_main(stdin=None, stdout=None, stderr=None) -> int:
    """Hook entry point. Always returns 0: the ledger must never break a session."""
    stdin = stdin or sys.stdin
    stdout = stdout or sys.stdout
    stderr = stderr or sys.stderr
    try:
        payload = json.loads(stdin.read())
        if not isinstance(payload, dict):
            raise ValueError("payload is not a JSON object")
        root = find_root(payload)
        if root is None:
            return 0
        record(payload, root)
        session = payload.get("session_id")
        if payload.get("hook_event_name") == "Stop" and isinstance(session, str) \
                and _SESSION_RE.fullmatch(session):
            entries = read_tail(root / ".hermes" / "runs" / f"{session}.jsonl")
            print(json.dumps({"systemMessage": turn_line(since_last_stop(entries))},
                             ensure_ascii=False), file=stdout)
    except Exception as exc:  # noqa: BLE001 - never block the session
        print(f"activity-ledger: {type(exc).__name__}: {exc}"[:200], file=stderr)
    return 0


def report_main(repo: Path, session: str | None, show_all: bool) -> int:
    """`hpipe report delegation`: print the delegation table."""
    runs = Path(repo) / ".hermes" / "runs"
    files = sorted(runs.glob("*.jsonl"), key=lambda p: p.stat().st_mtime) if runs.is_dir() else []
    if session:
        if not _SESSION_RE.fullmatch(session):
            print(f"hpipe report: invalid session id {session!r}", file=sys.stderr)
            return 2
        files = [runs / f"{session}.jsonl"]
        if not files[0].is_file():
            print(f"hpipe report: no ledger for session {session}", file=sys.stderr)
            return 2
    elif not files:
        print(f"hpipe report: no ledger files under {runs}", file=sys.stderr)
        return 2
    elif not show_all:
        files = files[-1:]
    entries: list[dict] = []
    for f in files:
        entries.extend(parse_lines(f.read_text(encoding="utf-8", errors="replace").splitlines()))
    print(format_table(summarize(entries)))
    return 0


if __name__ == "__main__":
    sys.exit(hook_main())
