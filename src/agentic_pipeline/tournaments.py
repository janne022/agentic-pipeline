"""Prototype-tournament log and its override-rate report (#509).

One JSON line per tournament in `.apipe/tournaments.jsonl`. The log records
only the names and choices, never arguments, prompts or paths. The report
answers one question: does the tournament ever change a decision? If it
never does, the step should be removed.
"""
from __future__ import annotations

import json
from datetime import date, datetime, timezone
from pathlib import Path

from .tickets import _ID_RE

LOG = Path(".apipe/tournaments.jsonl")
NOTE_MAX = 200


def _validate(ticket, issue, options, prior, judge, owner, note) -> None:
    if not isinstance(ticket, str) or not _ID_RE.fullmatch(ticket):
        raise ValueError(f"invalid ticket id: {ticket!r}")
    if issue is not None and (isinstance(issue, bool) or not isinstance(issue, int)):
        raise ValueError(f"issue must be an int or None: {issue!r}")
    if not isinstance(options, (list, tuple)) or not 2 <= len(options) <= 3:
        raise ValueError("options must be 2 or 3 names")
    if any(not isinstance(o, str) or not o.strip() for o in options):
        raise ValueError("options must be non-empty names")
    if len(set(options)) != len(options):
        raise ValueError("options must be distinct")
    if prior not in options:
        raise ValueError(f"prior {prior!r} is not one of the options")
    if owner not in options:
        raise ValueError(f"owner {owner!r} is not one of the options")
    if judge != "NONE" and judge not in options:
        raise ValueError(f"judge {judge!r} is not one of the options or NONE")
    if note is not None:
        if not isinstance(note, str) or "\n" in note or "\r" in note:
            raise ValueError("note must be a one-line string")
        if len(note) >= NOTE_MAX:
            raise ValueError(f"note must be under {NOTE_MAX} characters")


def log_tournament(repo: Path, *, ticket, issue, options, prior, judge, owner, note=None) -> dict:
    """Append one record to the log and return it. Invalid input writes nothing."""
    _validate(ticket, issue, options, prior, judge, owner, note)
    record = {
        "ts": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "ticket": ticket,
        "issue": issue,
        "options": list(options),
        "prior": prior,
        "judge": judge,
        "owner": owner,
        "note": note,
    }
    path = Path(repo) / LOG
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    return record


def _rate(count: int, denom: int):
    return count / denom if denom else None


def _valid(rec) -> bool:
    if not isinstance(rec, dict):
        return False
    try:
        _validate(rec["ticket"], rec["issue"], rec["options"], rec["prior"],
                  rec["judge"], rec["owner"], rec.get("note"))
        datetime.fromisoformat(str(rec["ts"]).replace("Z", "+00:00"))
    except (KeyError, ValueError, TypeError):
        return False
    return True


def summarise(repo: Path, since: date | None = None) -> dict:
    """Override rates over the log; malformed lines are skipped and counted."""
    path = Path(repo) / LOG
    records: list[dict] = []
    malformed = 0
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.strip():
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                malformed += 1
                continue
            if not _valid(rec):
                malformed += 1
                continue
            records.append(rec)
    if since is not None:
        records = [r for r in records
                   if datetime.fromisoformat(r["ts"].replace("Z", "+00:00")).date() >= since]
    runs = len(records)
    differs = sum(1 for r in records if r["judge"] != r["prior"])
    judged = [r for r in records if r["judge"] != "NONE"]
    took = sum(1 for r in judged if r["owner"] == r["judge"])
    overrode = sum(1 for r in records if r["owner"] != r["prior"])
    return {
        "runs": runs,
        "judge_differs_from_prior": {"count": differs, "rate": _rate(differs, runs)},
        "owner_took_judge": {"count": took, "rate": _rate(took, len(judged))},
        "owner_overrode_prior": {"count": overrode, "rate": _rate(overrode, runs)},
        "malformed": malformed,
        "last": max((r["ts"] for r in records), default=None),
    }


def format_summary(s: dict) -> str:
    def cell(d: dict) -> str:
        r = d["rate"]
        return f"{d['count']:>3}  {'n/a' if r is None else f'{r:.0%}'}"

    return "\n".join([
        f"tournaments: {s['runs']} run(s), last {s['last'] or 'n/a'}, malformed {s['malformed']}",
        f"  judge differs from prior : {cell(s['judge_differs_from_prior'])}",
        f"  owner took judge         : {cell(s['owner_took_judge'])}",
        f"  owner overrode prior     : {cell(s['owner_overrode_prior'])}",
    ])
