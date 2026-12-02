"""`apipe report usage`: calls per pipeline tool and role from the activity ledger.

A pipeline tool is an `apipe` subcommand (the `apipe` field of a Bash/PowerShell
ledger line) or a tool of the `apipe` / `apipe-dev` MCP servers. Only
`PostToolUse` lines are calls: `guard_refusal` lines are refused calls and a
`PreToolUse` line would count the same call twice. Not imported by the hook.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

from .activity_ledger import parse_lines

CALL_EVENT = "PostToolUse"
NOTE = ("calls recorded before the `apipe` field existed have no subcommand names, "
        "so they are not counted; one Bash call that runs two subcommands counts both; "
        "mcp__* tools appear only if the ledger hook's PostToolUse matcher includes them "
        "(for example `mcp__apipe.*`), else they read as never called; failed calls "
        "(PostToolUseFailure) are not counted, so a tool that only ever failed reads as "
        "never called")
_MCP_PREFIXES = (("mcp__apipe-dev__", "mcp-dev:"), ("mcp__apipe__", "mcp:"))


def _parse_ts(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        ts = datetime.fromisoformat(value)
    except ValueError:
        return None
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts.astimezone(timezone.utc)


def _pipeline_ids(entry: dict) -> list[str]:
    tool = entry.get("tool")
    if not isinstance(tool, str):
        return []
    for prefix, kind in _MCP_PREFIXES:
        if tool.startswith(prefix) and len(tool) > len(prefix):
            return [kind + tool[len(prefix):]]
    names = entry.get("apipe")
    if not isinstance(names, list):
        return []
    return [f"cli:{n}" for n in sorted({n for n in names if isinstance(n, str) and n})]


def parse_since(value: str | None) -> date | None:
    """`YYYY-MM-DD` as a date; raises ValueError otherwise."""
    if value is None:
        return None
    if len(value) != 10:
        raise ValueError(value)
    return date.fromisoformat(value)


def _known_ids() -> set[str]:
    from . import feature_surfaces as surfaces

    return surfaces.cli_call_ids() | surfaces.mcp_ids() | surfaces.mcp_dev_ids()


def _zero_calls(used: set[str]) -> list[str]:
    """Known ids never called; a bare dispatcher with expanded subcommands is left out.

    A dispatcher is an id that is the first word of a longer id: its subcommands
    are the real tools, so the bare name is not a tool that was never called.
    """
    ids = _known_ids()
    dispatchers = {i.rsplit(" ", 1)[0] for i in ids if i.startswith("cli:") and " " in i}
    return sorted(ids - used - dispatchers)


def build_report(repo: Path, since: str | None) -> dict:
    """The usage report as a dict; `since` is `YYYY-MM-DD` (UTC, inclusive) or None."""
    start = parse_since(since)
    runs = Path(repo) / ".apipe" / "runs"
    files = sorted(runs.glob("*.jsonl")) if runs.is_dir() else []
    tools: dict[str, dict] = {}
    roles: dict[str, int] = {}
    sessions: set[str] = set()
    refusals = 0
    bounds: list[tuple[datetime, str]] = []
    for f in files:
        try:
            entries = parse_lines(f.read_text(encoding="utf-8", errors="replace").splitlines())
        except OSError:
            continue
        for e in entries:
            ts = _parse_ts(e.get("ts"))
            if start is not None and (ts is None or ts.date() < start):
                continue
            if e.get("event") == "guard_refusal":
                refusals += 1
                continue
            if e.get("event") != CALL_EVENT or not isinstance(e.get("tool"), str):
                continue
            sessions.add(f.stem)
            if ts is not None:
                bounds.append((ts, e["ts"]))
            actor = e.get("actor") if isinstance(e.get("actor"), str) and e.get("actor") else "main"
            for tool_id in _pipeline_ids(e):
                row = tools.setdefault(tool_id, {"calls": 0, "roles": {}})
                row["calls"] += 1
                row["roles"][actor] = row["roles"].get(actor, 0) + 1
                roles[actor] = roles.get(actor, 0) + 1
    report: dict = {"since": since, "sessions": len(sessions), "note": NOTE,
                    "first_ts": min(bounds)[1] if bounds else None,
                    "last_ts": max(bounds)[1] if bounds else None}
    if not sessions and not refusals:
        report["status"] = "no-data"
        report["message"] = ("no ledger data" + (f" since {since}" if since else "")
                             + f" under {runs}")
        return report
    if not sessions:
        report["status"] = "no-tool-calls"
        report["message"] = ("the ledger has only guard refusals and no tool calls: the activity "
                             "hook seems not to be registered (see docs/activity-ledger.md)")
        return report
    report["status"] = "ok"
    report["tools"] = {k: {"calls": v["calls"], "roles": dict(sorted(v["roles"].items()))}
                       for k, v in sorted(tools.items())}
    report["roles"] = dict(sorted(roles.items()))
    report["total"] = sum(v["calls"] for v in tools.values())
    report["zero_calls"] = _zero_calls(set(tools))
    return report


def format_report(report: dict) -> str:
    if report["status"] != "ok":
        return report["message"]
    rows = [("tool", "calls", "roles")]
    for tool_id, row in report["tools"].items():
        rows.append((tool_id, str(row["calls"]),
                     ", ".join(f"{k}={v}" for k, v in row["roles"].items())))
    rows.append(("total", str(report["total"]), ""))
    widths = [max(len(r[i]) for r in rows) for i in range(3)]
    table = "\n".join("  ".join(c.ljust(widths[i]) for i, c in enumerate(r)).rstrip() for r in rows)
    zero = report["zero_calls"]
    parts = [
        "apipe report usage",
        f"sessions: {report['sessions']}",
        f"covered: {report['first_ts']} .. {report['last_ts']}",
        f"note: {report['note']}",
        "",
        table,
        "",
        f"zero calls in this window ({len(zero)}):",
    ]
    parts.extend(f"  {z}" for z in zero)
    return "\n".join(parts)


def usage_report_main(repo: Path, since: str | None, as_json: bool) -> int:
    import sys

    try:
        parse_since(since)
    except ValueError:
        print("apipe report usage: --since must be YYYY-MM-DD", file=sys.stderr)
        return 2
    report = build_report(repo, since)
    print(json.dumps(report, sort_keys=True) if as_json else format_report(report))
    return 0
