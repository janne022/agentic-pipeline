"""`apipe analytics`: arguments, text and JSON output, export."""
from __future__ import annotations

import argparse
import contextlib
import csv
import dataclasses
import datetime as dt
import io
import json
import re
import shlex
import sqlite3
import sys
import time
from pathlib import Path

from .. import review_findings, run_trace
from . import index, metrics, query, readers
from .events import Event, timestamp

OUTPUT_VERSION = 1
_TEXT_CASES = 50
_TRACE_LINES = 80
_EVENT_FIELDS = [f.name for f in dataclasses.fields(Event)]


class UsageError(ValueError):
    pass


def _time(value: str, *, end: bool = False) -> str:
    """A date, a timestamp or `30d` (that long ago). A date as the end includes that day."""
    if not value:
        return ""
    ago = re.fullmatch(r"(\d{1,4})d", value)
    if ago:
        return timestamp((dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=int(ago.group(1)))).isoformat())
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        with contextlib.suppress(ValueError):
            day = dt.date.fromisoformat(value) + dt.timedelta(days=1 if end else 0)
            return timestamp(day.isoformat())
    stamp = timestamp(value)
    if not stamp:
        raise UsageError(f"not a date, a timestamp or <days>d: {value!r}")
    return stamp


def _readers(repo: Path, dbs: list[Path]) -> list:
    default = repo / run_trace.DEFAULT_DB
    out: list = [readers.FindingsReader(repo / "data" / "review-findings", "data/review-findings")]
    for number, path in enumerate(dbs or [default]):
        reader = readers.ControllerReader(path, run_trace.DEFAULT_DB.as_posix() if path == default
                                          else path.as_posix())
        reader.tag = f"@{number}" if number else ""
        out.append(reader)
    out.append(readers.LedgerReader(repo))
    return out


def _parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--repo", default=".", help="repository whose records are read")
    common.add_argument("--db", action="append", default=[], help="controller database (repeatable)")
    common.add_argument("--json", action="store_true", dest="as_json")
    common.add_argument("--since", default="", help="date, timestamp or <days>d")
    common.add_argument("--until", default="", help="date (included), timestamp (excluded) or <days>d")

    filters = argparse.ArgumentParser(add_help=False)
    for name in ("station", "kind", "key", "outcome", "found-at", "source", "feature", "commit", "file", "unit",
                 "timed", "attribution"):
        filters.add_argument(f"--{name}", default="")
    filters.add_argument("--pr", type=int, default=None)
    for name in ("flow", "late", "with-unit", "undated"):
        filters.add_argument(f"--{name}", action="store_true")
    filters.add_argument("--distinct", default="", choices=("", "item", "unit"))

    parser = argparse.ArgumentParser(prog="apipe analytics")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("stations", parents=[common], help="how each station is doing")
    p = sub.add_parser("patterns", parents=[common], help="what keeps going wrong")
    p.add_argument("--threshold", type=int, default=metrics.THRESHOLD, help="distinct PRs or features")
    p.add_argument("--days", type=int, default=metrics.WINDOW_DAYS, help="window when --since is not given")
    p.add_argument("--mark-seen", action="store_true", help="remember these, so that `new` names later ones")
    p = sub.add_parser("list", parents=[common, filters], help="the cases behind a number")
    p.add_argument("--limit", type=int, default=None, help=f"0 is all (text default {_TEXT_CASES})")
    p = sub.add_parser("show", parents=[common], help="one case")
    p.add_argument("event")
    p = sub.add_parser("trace", parents=[common], help="where it came from and what happened after")
    p.add_argument("anchor", help="event id, PR number, feature, commit or file")
    p.add_argument("--limit", type=int, default=_TRACE_LINES, help="0 is all")
    p = sub.add_parser("export", parents=[common, filters], help="the events as CSV or JSON")
    p.add_argument("--format", choices=("csv", "json"), default=None)
    p.add_argument("--out", type=Path, default=None)
    sub.add_parser("refresh", parents=[common], help="rebuild the index from the sources")
    return parser


def _filter(args: argparse.Namespace) -> query.Filter:
    values = {f.name: getattr(args, f.name) for f in dataclasses.fields(query.Filter) if hasattr(args, f.name)}
    values["since"], values["until"] = _time(args.since), _time(args.until, end=True)
    return query.Filter(**values)


class Session:
    def __init__(self, args: argparse.Namespace):
        self.args = args
        self.repo = Path(args.repo)
        if not self.repo.is_dir():  # a mistyped path would otherwise be created, and answer "no data yet"
            raise UsageError(f"--repo is not a directory: {args.repo}")
        self.readers = _readers(self.repo, [Path(d) for d in args.db])
        if args.command == "refresh":
            index.refresh(self.repo, self.readers)
        self.data = index.ensure(self.repo, self.readers)
        self.data.refreshed = self.data.refreshed or args.command == "refresh"

    def command(self, f: query.Filter) -> str:
        words = ["apipe", "analytics", "list", *f.flags()]
        if self.args.repo != ".":
            words += ["--repo", self.repo.as_posix()]
        for db in self.args.db:
            words += ["--db", Path(db).as_posix()]
        return shlex.join(words)

    @property
    def empty(self) -> bool:
        return not self.data.events

    def envelope(self) -> dict:
        return {
            "version": OUTPUT_VERSION, "command": self.args.command,
            "index": {"built_at": timestamp(dt.datetime.fromtimestamp(self.data.built_at, dt.timezone.utc).isoformat()),
                      "age_s": max(0, int(time.time() - self.data.built_at)), "refreshed": self.data.refreshed},
            "sources": self.data.sources,
        }

    def header(self) -> list[str]:
        age = max(0, int(time.time() - self.data.built_at))
        lines = [f"index built {age}s ago{' (refreshed now)' if self.data.refreshed else ''}"]
        for source in self.data.sources:
            why = "; ".join(f"{reason} ({n})" for reason, n in sorted(source["skipped"].items()))
            read = ", ".join(f"{name} {n}" for name, n in sorted(source["read"].items()))
            lines.append(f"  {source['name']}: {source['status']} [{source['path']}]"
                         + (f" read {read}" if read else "") + (f" skipped: {why}" if why else ""))
        if self.empty:
            lines.append("no data yet")
        return lines


def _print(lines: list[str]) -> None:
    print("\n".join(lines))


def _dump(value: dict) -> None:
    print(json.dumps(value, indent=2))


def _line(e: Event) -> str:
    bits = [e.at[:19] or "(no time)", f"[{e.station}]", e.kind, e.key]
    if e.severity:
        bits.append(e.severity)
    if e.outcome:
        bits.append(e.outcome)
    return " ".join(bits) + f"  {e.id}" + (f"  {e.summary[:100]}" if e.summary else "")


_BLAME = {"reviewer": "a reviewer (one reading, not checked by a second reader)", "person": "a person",
          "derived": "nobody: derived from what was recorded"}


def _blamed(by: dict) -> str:
    return "blame placed by: " + ", ".join(f"{who} {value['count']}" for who, value in by.items())


def _record(e: Event) -> dict:
    return {**dataclasses.asdict(e), "files": list(e.files)}


def cmd_stations(s: Session) -> int:
    base = query.Filter(since=_time(s.args.since), until=_time(s.args.until, end=True))
    controller_read = any(x["name"] == "controller" and x["status"] in ("ok", "partial") for x in s.data.sources)
    rows = metrics.stations(s.data.events, base, metrics.Counter(s.data.events, s.command), controller_read)
    if s.args.as_json:
        _dump({**s.envelope(), "stations": rows})
        return 0
    out = s.header()
    if s.empty:
        _print(out)
        return 0
    for row in rows:
        rate = row["sent_back_rate"]
        absent = row["not_recorded"]

        def number(name: str) -> str:
            value = row[name]["count"]
            return "-" if name in absent and not value else str(value)

        share = "-" if rate["share"] is None else f"{rate['share']:.0%}"
        line = (f"{row['station']}: entered {number('entered')}, passed {number('passed')}, sent back "
                f"{number('sent_back')} ({share}, n={rate['n']['count']}), found here {number('found_here')}, "
                f"blamed {number('blamed')}, escaped {number('escaped')}, repairs {number('repairs')}, "
                f"stops {number('stops')}, interventions {number('interventions')}")
        if row["time"]:
            line += (f", time median {row['time']['median_s']}s p90 {row['time']['p90_s']}s "
                     f"n={row['time']['n']['count']}")
        out.append(line)
        if row["blamed_by_attribution"]:
            out.append(f"    blamed, {_blamed(row['blamed_by_attribution'])}")
        if row["escaped_by_attribution"]:
            out.append(f"    escaped, {_blamed(row['escaped_by_attribution'])}")
        opened = [(name.replace("_", " "), row[name]) for name in
                  ("entered", "passed", "sent_back", "found_here", "blamed", "escaped", "repairs", "stops", "interventions")]
        opened += [(f"escaped, found at {where}", value) for where, value in row["escaped_found_at"].items()]
        opened += [(f"blamed, placed by {who}", value) for who, value in row["blamed_by_attribution"].items()]
        opened += [(f"escaped, blamed by {who}", value) for who, value in row["escaped_by_attribution"].items()]
        if row["time"]:
            opened.append(("timed", row["time"]["n"]))
        out += [f"    {name} {value['count']}: {value['list']}" for name, value in opened if value["count"]]
    if any(row["not_recorded"] for row in rows):
        out.append("- means that no source that was read records it; it is not a zero")
    _print(out)
    return 0


def cmd_patterns(s: Session) -> int:
    args = s.args
    seen_file = index.index_path(s.repo).parent / "seen.json"
    seen = None
    with contextlib.suppress(OSError, ValueError, TypeError):
        seen = set(json.loads(seen_file.read_text(encoding="utf-8")))
    if args.days < 1 or args.threshold < 1:
        raise UsageError("--days and --threshold must be at least 1")
    events = s.data.events
    result = metrics.patterns(events, _time(args.since), _time(args.until, end=True), args.days, args.threshold,
                              metrics.Counter(events, s.command), seen)
    refusals_read = any(x["name"] == "controller" and "refusals" in x["read"] for x in s.data.sources)
    result["never_fired"] = metrics.never_fired(events, result["window"]["since"], result["window"]["until"],
                                                refusals_read)
    if args.mark_seen:
        names = {x["id"] for x in result["patterns"]} | (seen or set())
        seen_file.write_text(json.dumps(sorted(names)), encoding="utf-8")
    if args.as_json:
        _dump({**s.envelope(), **result})
        return 0
    out = s.header()
    if s.empty:
        _print(out)
        return 0
    window = result["window"]
    out.append(f"window {window['since'][:10]} to {window['until'][:10]}; a pattern is at least "
               f"{result['threshold']} distinct PRs or features")
    out.append(f"patterns: {len(result['patterns'])}")
    for p in result["patterns"]:
        share = p["share"]
        out.append(f"  {p['station']} {p['kind']} {p['key']}: {p['units']['count']} units "
                   f"({share['share']:.0%}, n={share['n']['count']}), {p['events']['count']} events, {p['trend']} "
                   f"(before {p['previous']['count']}), seen {p['first_seen'][:10]} to {p['last_seen'][:10]}"
                   + (" NEW" if p["new"] else ""))
        out.append(f"    {_blamed(p['attribution'])}")
        out.append(f"    units: {p['units']['list']}")
        out.append(f"    events: {p['events']['list']}")
        out.append(f"    all {share['n']['count']} units with a {p['kind']}: {share['n']['list']}")
        if p["previous"]["count"]:
            out.append(f"    before {p['previous']['count']}: {p['previous']['list']}")
        out += [f"    file {f['file']} {f['count']}: {f['list']}" for f in p["files"]]
    below = result["not_enough_evidence"]
    out.append(f"not enough evidence: {len(below)}")
    for p in below[:10]:
        out.append(f"  {p['units']['count']} units, {p['events']['count']} events: {p['station']} {p['kind']} "
                   f"{p['key']}: {p['events']['list']}")
        if p["units"]["count"]:
            out.append(f"    {_blamed(p['attribution'])}; units: {p['units']['list']}")
        else:
            out.append(f"    {_blamed(p['attribution'])}; names no PR or feature")
    if len(below) > 10:
        out.append(f"  cut: {len(below) - 10} more; --json shows all")
    if result["without_time"]["count"]:
        out.append(f"{result['without_time']['count']} cases have no recorded time and are in no window: "
                   f"{result['without_time']['list']}")
    for key, value in result["without_label"].items():
        if value["count"]:
            out.append(f"{value['count']} findings in the window are {key} and in no pattern: {value['list']}")
    never = result["never_fired"]["refusal_codes"]
    if never["codes"] is None:
        out.append(f"never fired: unknown, {never['note']}")
    else:
        out.append(f"refusal codes with no record in the window: {len(never['codes'])} of {never['defined']}")
        out.append("  " + ", ".join(never["codes"][:20]) + (" ... (--json shows all)" if len(never["codes"]) > 20
                                                            else ""))
    out.append(result["never_fired"]["gates"])
    _print(out)
    return 0


def cmd_list(s: Session) -> int:
    f = _filter(s.args)
    found = query.cases(s.data.events, f)
    limit = s.args.limit if s.args.limit is not None else (0 if s.args.as_json else _TEXT_CASES)
    shown = found[:limit] if limit > 0 else found
    if s.args.as_json:
        records = [{"case": c[0], "events": [_record(e) for e in c[1]]} if f.distinct else _record(c) for c in shown]
        _dump({**s.envelope(), "total": len(found), "cases": records})
        return 0
    out = s.header()
    out.append(f"{len(found)} cases")
    for case in shown:
        if f.distinct:
            out.append(f"{case[0]} ({len(case[1])} events)")
            for e in case[1]:
                out.append(f"    {_line(e)}")
                if e.evidence:
                    out.append(f"        evidence: {e.evidence}")
        else:
            out.append(_line(case))
            if case.evidence:
                out.append(f"    evidence: {case.evidence}")
    if len(found) > len(shown):
        out.append(f"cut: {len(found) - len(shown)} more; --limit 0 shows all")
    _print(out)
    return 0


def _unknown(s: Session, what: str) -> int:
    if s.empty:
        if s.args.as_json:
            _dump({**s.envelope(), "found": False})
        else:
            _print(s.header())
        return 0
    print(f"apipe analytics: nothing recorded for {what!r}", file=sys.stderr)
    return 2


def cmd_show(s: Session) -> int:
    graph = query.Graph(s.data)
    found = graph.find(s.args.event)
    if not found:
        return _unknown(s, s.args.event)
    event = graph.events[found]
    links = [{"direction": "out", "type": x.type, "id": x.dst} for x in graph.out.get(found, [])]
    links += [{"direction": "in", "type": x.type, "id": x.src} for x in graph.into.get(found, [])]
    if s.args.as_json:
        _dump({**s.envelope(), "found": True, "event": _record(event), "links": links})
        return 0
    out = s.header()
    out += [f"{name}: {', '.join(value) if name == 'files' else value}" for name, value in _record(event).items()
            if value not in ("", None, [])]
    if event.kind == "finding":
        out.append(f"blame placed by: {_BLAME.get(event.attribution, event.attribution)}")
    out.append("links:")
    out += [f"  {'->' if x['direction'] == 'out' else '<-'} {x['type']} {_line(graph.events[x['id']])}"
            for x in links] or ["  none recorded"]
    out.append(f"trace: apipe analytics trace {shlex.quote(found)}")
    _print(out)
    return 0


def cmd_trace(s: Session) -> int:
    graph = query.Graph(s.data)
    anchor, limit = s.args.anchor, s.args.limit
    since, until = _time(s.args.since), _time(s.args.until, end=True)

    def inside(i: str) -> bool:
        return query.matches(graph.events[i], query.Filter(since=since, until=until))

    def cut(rows: list) -> tuple[list, int]:
        return (rows[:limit], len(rows) - limit) if limit > 0 and len(rows) > limit else (rows, 0)

    found = graph.find(anchor)
    if found:
        back = [r for r in graph.came_from(found) if inside(r[2])]
        forward = [r for r in graph.after(found) if inside(r[2])]
        (back, cut_back), (forward, cut_forward) = cut(back), cut(forward)

        def nodes(rows: list) -> list[dict]:
            return [{"depth": d, "link": kind, "event": _record(graph.events[i])} for d, kind, i in rows]

        if s.args.as_json:
            _dump({**s.envelope(), "found": True, "anchor": {"kind": "event", "value": found}, "event": _record(graph.events[found]),
                   "came_from": nodes(back), "after": nodes(forward), "cut": cut_back + cut_forward})
            return 0
        out = [*s.header(), _line(graph.events[found])]
        for title, rows, more in (("came from", back, cut_back), ("happened after", forward, cut_forward)):
            out.append(f"{title}:")
            out += [f"{'  ' * d}{kind}: {_line(graph.events[i])}" for d, kind, i in rows] or ["  nothing recorded"]
            if more:
                out.append(f"  cut: {more} more; --limit 0 shows all")
        _print(out)
        return 0

    kind, ids = graph.scope(anchor)
    ids = [i for i in ids if inside(i)]
    if not ids:
        return _unknown(s, anchor)
    rows, more = cut(graph.tree(ids))
    if s.args.as_json:
        _dump({**s.envelope(), "found": True, "anchor": {"kind": kind, "value": anchor}, "cut": more, "nodes": [
            {"depth": d, "event": _record(graph.events[i]),
             "links": [{"type": x.type, "id": x.dst} for x in graph.out.get(i, [])]} for d, i in rows]})
        return 0
    out = [*s.header(), f"trail of {kind} {anchor}: {len(ids)} events"]
    for depth, i in rows:
        out.append("  " * (depth + 1) + _line(graph.events[i]))
        out += [f"{'  ' * (depth + 3)}{x.type} {x.dst}" for x in graph.out.get(i, [])
                if x.type in ("repaired-by", "followed-by")]
    if more:
        out.append(f"cut: {more} more; --limit 0 shows all")
    _print(out)
    return 0


def _cell(value) -> str:
    """A spreadsheet runs a cell that starts like a formula."""
    if value is None:
        return ""
    text = ";".join(value) if isinstance(value, (list, tuple)) else str(value)
    return "'" + text if text.startswith(("=", "+", "-", "@")) else text


def cmd_export(s: Session) -> int:
    args = s.args
    f = _filter(args).but(distinct="")
    found = query.cases(s.data.events, f)
    form = args.format or ("json" if args.as_json else "csv")
    if form == "json":
        chosen = {e.id for e in found}
        text = json.dumps({**s.envelope(), "events": [_record(e) for e in found], "links": [
            dataclasses.asdict(x) for x in s.data.links if x.src in chosen and x.dst in chosen]}, indent=2) + "\n"
    else:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(_EVENT_FIELDS)
        writer.writerows([_cell(getattr(e, name)) for name in _EVENT_FIELDS] for e in found)
        text = buffer.getvalue()
    if args.out:
        protected = [Path(f"{p}{suffix}") for reader in s.readers for p in reader.paths()
                     for suffix in ("", "-wal", "-shm")]
        if args.out.exists() and any(p.exists() and args.out.samefile(p) for p in protected):
            raise UsageError(f"--out names a source; analytics never writes one: {args.out}")
        args.out.write_text(text, encoding="utf-8", newline="")
        print(f"{len(found)} events written to {args.out}")
    else:
        sys.stdout.write(text)
    if s.empty:
        print("no data yet", file=sys.stderr)
    return 0


def cmd_refresh(s: Session) -> int:
    if s.args.as_json:
        _dump({**s.envelope(), "events": len(s.data.events), "links": len(s.data.links)})
    else:
        _print([*s.header(), f"{len(s.data.events)} events, {len(s.data.links)} links"])
    return 0


_COMMANDS = {"stations": cmd_stations, "patterns": cmd_patterns, "list": cmd_list, "show": cmd_show,
             "trace": cmd_trace, "export": cmd_export, "refresh": cmd_refresh}


def analytics_main(argv: list[str]) -> int:
    args = _parser().parse_args(argv)
    for stream in (sys.stdout, sys.stderr):  # summaries are not limited to the console's code page
        with contextlib.suppress(AttributeError, ValueError, OSError):
            stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        _time(args.since), _time(args.until)  # refuse a bad time before any work
        return _COMMANDS[args.command](Session(args))
    except (UsageError, OSError, sqlite3.Error, review_findings.FindingsError) as exc:
        print(f"apipe analytics: {exc}", file=sys.stderr)
        return 2
