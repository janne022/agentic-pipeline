"""`stations` and `patterns`: numbers that each carry the `list` command of their cases."""
from __future__ import annotations

import datetime as dt
import math
import statistics
from typing import Callable

from .. import review_findings, run_trace
from .events import Event, timestamp
from .query import Filter, cases, in_patterns, matches

# findings that nobody labelled have neither a station nor a class: they are counted apart, not as a pattern
UNLABELLED = ("unlabelled", "unclassified")
THRESHOLD = 3
WINDOW_DAYS = 30


class Counter:
    """``count(filter)`` is the number of cases with the command that lists them."""

    def __init__(self, events: list[Event], command: Callable[[Filter], str]):
        self.events, self.command = events, command

    def __call__(self, f: Filter, events: list[Event] | None = None) -> dict:
        return {"count": len(cases(self.events if events is None else events, f)), "list": self.command(f)}

    def share(self, part: dict, whole: dict) -> dict:
        return {"share": round(part["count"] / whole["count"], 3) if whole["count"] else None, "n": whole}


def blame(events: list[Event], f: Filter, count: Counter, among: list[Event] | None = None) -> dict:
    """The cases of ``f`` by who placed them at their station: reviewer, person or derived."""
    who = sorted({e.attribution for e in (events if among is None else among) if matches(e, f)})
    return {w: count(f.but(attribution=w), among) for w in who}


_FINDING_FILES = ("raw.jsonl", "manual.jsonl", "later.jsonl", "recovered.jsonl")
# the dataset's files that record a finding, or where and when it was found
_DATASET = frozenset((*_FINDING_FILES, "verdicts.jsonl", "labels.jsonl"))
# what `patterns` groups comes from these
PATTERN_SOURCES = _DATASET | {"journal_events", "refusals", "failure_attempts", "verification_runs", "lines"}
# the stations the journal moves items through, and the table that holds the rest of one station's flow
_JOURNAL_STATIONS = frozenset(run_trace.EVENT_STATIONS.values()) | {run_trace.UNKNOWN_STATION}
_SIDE_TABLES = {"worker": "failure_attempts", "milestone-verification": "verification_runs",
                "spec-verification": "spec_verifications"}
_TIMED = ("planner-contract", "worker", "milestone-verification", "ci", "qa-review", "release")


def _needs(name: str) -> dict[str, frozenset[str]]:
    """Every table and file that records a column of a station."""
    journal = frozenset({"journal_events"})
    flow = journal | ({_SIDE_TABLES[name]} if name in _SIDE_TABLES else set())
    reviews = {"verdicts.jsonl"} if name == "qa-review" else set()
    stops = journal | {"refusals"} | ({"verification_runs"} if name == "milestone-verification" else set())
    return {"entered": flow | reviews, "passed": flow | reviews, "sent_back": flow | reviews | {"refusals"},
            "found_here": journal | _DATASET, "blamed": journal | _DATASET, "escaped": journal | _DATASET,
            "repairs": journal, "interventions": journal, "time": journal,
            "stops": frozenset({"lines"}) if name == "gate" else stops}


def recorded(name: str, read: set[str], partly: set[str]) -> set[str]:
    """The columns of a station that what was read records; ``read`` holds the tables and files that were,
    ``partly`` those that were not read in full.

    A column of a station that is not in this set and counts nothing is unknown, not zero."""
    journal = "journal_events" in read
    findings = any(f in read for f in _FINDING_FILES)
    labels = findings and "labels.jsonl" in read
    side = _SIDE_TABLES.get(name)
    flow = journal and name in _JOURNAL_STATIONS and (side is None or side in read)
    reviews = name == "qa-review" and "verdicts.jsonl" in read
    out: set[str] = set()
    if flow or reviews:
        out |= {"entered", "passed"}
    if (flow and "refusals" in read) or reviews:
        out.add("sent_back")
    if journal and name in _TIMED:
        out.add("time")
    if journal:
        out |= {"found_here", "blamed", "escaped", "repairs", "interventions"}
    if labels or (findings and name == "qa-review" and "verdicts.jsonl" in read):
        out.add("found_here")
    if labels or (findings and name == run_trace.UNKNOWN_STATION):
        out.add("blamed")
    if labels:
        out.add("escaped")
    if name == "gate":  # guard refusals are in the activity ledger alone
        if "lines" in read:
            out.add("stops")
    elif journal and "refusals" in read and (name != "milestone-verification" or "verification_runs" in read):
        out.add("stops")
    needs = _needs(name)
    return {column for column in out if not needs[column] & partly}


_COLUMNS = ("entered", "passed", "sent_back", "found_here", "blamed", "escaped", "repairs", "stops",
            "interventions", "time")


def stations(events: list[Event], base: Filter, count: Counter, read: set[str],
             partly: set[str]) -> list[dict]:
    rows = [e for e in events if matches(e, base)]
    present = {run_trace.base_station(e.station) for e in rows}
    present |= {run_trace.base_station(e.found_at) for e in rows if e.found_at and e.found_at != "post-merge"}
    names = [*review_findings.PIPELINE_ORDER, *sorted(present - set(review_findings.PIPELINE_ORDER))]
    out = []
    for name in names:
        here = base.but(station=name)
        flow = here.but(flow=True, distinct="item")
        mine = [e for e in rows if matches(e, here)]
        entered = count(flow, mine)
        sent_back = count(flow.but(outcome="sent-back"), mine)
        late = base.but(station=name, kind="finding", late=True)
        where = sorted({e.found_at for e in mine if matches(e, late)})
        timed = base.but(timed=name)
        durations = sorted(e.seconds for e in rows if matches(e, timed) and e.seconds is not None)
        time = None
        if durations:
            time = {"n": count(timed, rows), "median_s": round(statistics.median(durations), 1),
                    "p90_s": round(durations[max(0, math.ceil(0.9 * len(durations)) - 1)], 1)}
        row = {
            "station": name,
            "entered": entered,
            "passed": count(flow.but(outcome="passed"), mine),
            "sent_back": sent_back,
            "sent_back_rate": count.share(sent_back, entered),
            "found_here": count(base.but(kind="finding", found_at=name), rows),
            "blamed": count(here.but(kind="finding"), mine),
            "blamed_by_attribution": blame(events, here.but(kind="finding"), count, mine),
            "escaped": count(late, mine),
            "escaped_found_at": {w: count(late.but(found_at=w), mine) for w in where},
            "escaped_by_attribution": blame(events, late, count, mine),
            "interventions": count(here.but(kind="intervention"), mine),
            "repairs": count(here.but(kind="repair"), mine),
            "stops": count(here.but(kind="stop,refusal"), mine),
            "time": time,
        }
        known = recorded(name, read, partly)
        row["not_recorded"] = [c for c in _COLUMNS if c not in known
                               and not (row[c] if c == "time" else row[c]["count"])]
        if "sent_back" in row["not_recorded"]:
            row["sent_back_rate"]["share"] = None  # no 0% of what is unknown
        out.append(row)
    return out


def _group_filter(station: str, kind: str, key: str, base: Filter) -> Filter:
    return base.but(station=station, kind=kind, key=key, outcome="sent-back" if kind == "ci" else "")


def window(since: str, until: str, days: int) -> tuple[str, str, str]:
    """(start of the period before, start, end), end exclusive."""
    def parse(value: str) -> dt.datetime:
        return dt.datetime.fromisoformat(value[:-1] + "+00:00")

    end = parse(until) if until else dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=1)
    start = parse(since) if since else end - dt.timedelta(days=days)
    return tuple(timestamp(t.isoformat()) for t in (start - (end - start), start, end))  # type: ignore[return-value]


def in_full(events: list[Event], in_repo: Callable[[str], bool]) -> Callable[[str], bool]:
    """Whether a recorded path says which file it is: a file of the repository, or one with a directory that
    is not just the end of another recorded path (it may have been removed since). Never one with ``<id>``."""
    every = {path for e in events for path in e.files}
    ends = {"/".join(parts[i:]) for parts in (p.split("/") for p in every) for i in range(1, len(parts))}
    # a path with an id taken out is not the file's own, and may stand for several
    return lambda path: "<id>" not in path and (in_repo(path) or ("/" in path and path not in ends))


def patterns(events: list[Event], since: str, until: str, days: int, threshold: int, count: Counter,
             seen: set[str] | None, in_repo: Callable[[str], bool]) -> dict:
    known = in_full(events, in_repo)
    before, start, end = window(since, until, days)
    current = Filter(since=start, until=end)
    previous = Filter(since=before, until=start)
    groups: dict[tuple[str, str, str], list[Event]] = {}
    history: dict[tuple[str, str, str], list[Event]] = {}
    for e in events:
        if not in_patterns(e) or not e.key or e.duplicate_of:
            continue
        group = (run_trace.base_station(e.station), e.kind, e.key)
        if e.kind == "finding" and e.station == run_trace.UNKNOWN_STATION and e.key in UNLABELLED:
            continue
        history.setdefault(group, []).append(e)
        if matches(e, current):
            groups.setdefault(group, []).append(e)
    of_kind = {kind: count(current.but(kind=kind, distinct="unit"), events) for kind in {g[1] for g in groups}}
    found, below = [], []
    for group in sorted(groups):
        station, kind, key = group
        rows = groups[group]
        mine = _group_filter(station, kind, key, current)
        units = count(mine.but(distinct="unit"), rows)
        earlier = count(_group_filter(station, kind, key, previous).but(distinct="unit"), history[group])
        files: dict[str, int] = {}
        partial: set[str] = set()
        for e in rows:
            for path in e.files:
                if known(path):
                    files[path] = files.get(path, 0) + 1
                else:
                    partial.add(path)
        top = sorted(files, key=lambda p: (-files[p], p))[:3]
        apart = tuple(sorted(partial))
        times = sorted(e.at for e in history[group] if e.at)
        name = "|".join(group)
        entry = {
            "attribution": blame(events, mine, count, rows),
            "id": name, "station": station, "kind": kind, "key": key, "units": units,
            "events": count(mine, rows), "share": count.share(units, of_kind[kind]), "previous": earlier,
            "trend": ("new" if not earlier["count"] else "up" if units["count"] > earlier["count"]
                      else "down" if units["count"] < earlier["count"] else "same"),
            "first_seen": times[0] if times else "", "last_seen": times[-1] if times else "",
            "files": [{"file": path, **count(mine.but(path=(path,)), rows)} for path in top],
            "files_not_in_full": {"paths": list(apart), **count(mine.but(path=apart), rows)} if apart else None,
            "new": None if seen is None else name not in seen,
        }
        (found if units["count"] >= threshold else below).append(entry)
    for entries in (found, below):
        entries.sort(key=lambda x: (-x["units"]["count"], -x["events"]["count"], x["id"]))
    unlabelled = {key: count(current.but(station=run_trace.UNKNOWN_STATION, kind="finding", key=key), events)
                  for key in UNLABELLED}
    return {"window": {"since": start, "until": end}, "previous_window": {"since": before, "until": start},
            "without_label": unlabelled,
            "without_time": count(Filter(pattern_cases=True, undated=True), events),
            "threshold": threshold, "patterns": found, "not_enough_evidence": below}


def never_fired(events: list[Event], start: str, end: str, refusals_read: bool, unread: bool) -> dict:
    """Refusal codes of this installation that no record in the window carries."""
    codes = None
    of = 0
    if refusals_read and not unread:
        in_window = Filter(since=start, until=end)
        fired = {e.key for e in events if e.kind != "finding" and matches(e, in_window)}
        defined = run_trace.defined_refusal_codes()
        of = len(defined)
        codes = [c for c in defined if c not in fired]
    return {
        "refusal_codes": {"codes": codes, "defined": of or None,
                          "note": "" if codes is not None else "a controller record was not read in full" if refusals_read
                          else "no controller database with a refusals table was read"},
        "gates": "gate results are not recorded, so no gate can be called never fired",
    }
