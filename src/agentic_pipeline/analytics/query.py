"""Filters and trails. A count is always ``len(cases(...))`` of a filter, and ``flags`` writes that
filter as the `list` command, so every number opens to exactly its cases."""
from __future__ import annotations

import dataclasses
import re

from .. import review_findings
from .events import Event, Link
from .index import Loaded

# Kinds that are about a station's work, not something that moved through it.
NOT_FLOW = ("finding", "intervention", "note", "edit", "spawn", "misuse", "repair")
_PR = re.compile(r"(?:pr[:#]?|#)?(\d{1,7})", re.I)
_SHA = re.compile(r"[0-9a-f]{7,40}")


@dataclasses.dataclass(frozen=True)
class Filter:
    station: str = ""
    kind: str = ""  # comma-separated
    key: str = ""
    outcome: str = ""
    found_at: str = ""
    source: str = ""
    feature: str = ""
    pr: int | None = None
    commit: str = ""
    file: str = ""
    unit: str = ""
    since: str = ""  # inclusive
    until: str = ""  # exclusive
    timed: str = ""
    flow: bool = False
    late: bool = False
    with_unit: bool = False
    distinct: str = ""  # "item" or "unit": one case per item or sample unit

    def but(self, **changes) -> "Filter":
        return dataclasses.replace(self, **changes)

    def flags(self) -> list[str]:
        """The `list` options that rebuild this filter."""
        out: list[str] = []
        for field in dataclasses.fields(self):
            value = getattr(self, field.name)
            if value is True:
                out.append(f"--{field.name.replace('_', '-')}")
            elif value not in ("", None, False):
                out.extend([f"--{field.name.replace('_', '-')}", str(value)])
        return out


def station_is(wanted: str, station: str) -> bool:
    """``gate`` covers ``gate:<name>``."""
    return station == wanted or station.startswith(wanted + ":")


def escaped(event: Event) -> bool:
    """A defect found later in the pipeline than the station that should have caught it."""
    if not event.found_at:
        return False
    label = {"found_at": event.found_at, "post_merge": event.found_at == "post-merge"}
    caught, found = review_findings._rank(event.station), review_findings._late_rank(label)
    return caught is not None and found is not None and caught < found


def same_commit(wanted: str, commit: str) -> bool:
    return len(commit) >= 7 and (commit.startswith(wanted) or wanted.startswith(commit))


def has_file(wanted: str, event: Event) -> bool:
    wanted = wanted.replace("\\", "/")
    return any(f == wanted or f.endswith("/" + wanted) for f in event.files)


def matches(e: Event, f: Filter) -> bool:
    if f.station and not station_is(f.station, e.station):
        return False
    if f.kind and e.kind not in f.kind.split(","):
        return False
    for name in ("key", "outcome", "source", "feature", "unit", "timed"):
        wanted = getattr(f, name)
        if wanted and getattr(e, name) != wanted:
            return False
    if f.found_at and not (e.found_at and station_is(f.found_at, e.found_at)):
        return False
    if f.pr is not None and e.pr != f.pr:
        return False
    if f.commit and not same_commit(f.commit, e.commit):
        return False
    if f.file and not has_file(f.file, e):
        return False
    if (f.since or f.until) and not e.at:
        return False
    if (f.since and e.at < f.since) or (f.until and e.at >= f.until):
        return False
    if f.flow and (e.kind in NOT_FLOW or e.outcome == "refused" or not e.unit):
        return False
    if f.late and not escaped(e):
        return False
    return bool(e.unit) if f.with_unit else True


def cases(events: list[Event], f: Filter) -> list:
    """The events of a filter; with ``distinct``, one (name, events) group per item or unit."""
    selected = [e for e in events if matches(e, f)]
    if not f.distinct:
        return selected
    groups: dict[str, list[Event]] = {}
    for e in selected:
        name = e.item if f.distinct == "item" else e.unit
        if name:
            groups.setdefault(name, []).append(e)
    return list(groups.items())


class Graph:
    def __init__(self, loaded: Loaded):
        self.events = {e.id: e for e in loaded.events}
        self.out: dict[str, list[Link]] = {}
        self.into: dict[str, list[Link]] = {}
        for link in loaded.links:
            self.out.setdefault(link.src, []).append(link)
            self.into.setdefault(link.dst, []).append(link)

    def order(self, ids) -> list[str]:
        return sorted(ids, key=lambda i: (self.events[i].at, i))

    def find(self, wanted: str) -> str:
        """An event id, or a prefix of exactly one; "" otherwise."""
        if wanted in self.events:
            return wanted
        if ":" not in wanted:
            return ""
        found = [i for i in self.events if i.startswith(wanted)]
        return found[0] if len(found) == 1 else ""

    def walk(self, start: str, outgoing: tuple, incoming: tuple) -> list[tuple[int, str, str]]:
        """Depth-first (depth, link type, id) along the named link types; each event once."""
        seen = {start}
        found: list[tuple[int, str, str]] = []

        def step(node: str, depth: int) -> None:
            near = {x.dst: x.type for x in self.out.get(node, []) if x.type in outgoing}
            near.update({x.src: x.type for x in self.into.get(node, []) if x.type in incoming})
            for other in self.order(near):
                if other not in seen:
                    seen.add(other)
                    found.append((depth, near[other], other))
                    step(other, depth + 1)

        step(start, 1)
        return found

    def came_from(self, start: str) -> list[tuple[int, str, str]]:
        return self.walk(start, ("belongs-to", "found-in"), ("followed-by", "repaired-by"))

    def after(self, start: str) -> list[tuple[int, str, str]]:
        """Repairs and what followed; a review or contract also gives what was found or done under it."""
        down = () if self.events[start].kind == "finding" else ("belongs-to", "found-in")
        return self.walk(start, ("repaired-by", "followed-by"), down)

    def scope(self, anchor: str) -> tuple[str, list[str]]:
        """(what the anchor is, the ids of its events and of their recorded neighbours)."""
        number = _PR.fullmatch(anchor)
        if number:
            kind, hit = "pr", lambda e: e.pr == int(number.group(1))
        elif any(e.feature == anchor for e in self.events.values()):
            kind, hit = "feature", lambda e: e.feature == anchor
        elif _SHA.fullmatch(anchor):
            kind, hit = "commit", lambda e: same_commit(anchor, e.commit)
        else:
            kind, hit = "file", lambda e: has_file(anchor, e)
        seeds = {i for i, e in self.events.items() if hit(e)}
        near = set(seeds)
        for seed in seeds:
            near.update(x.dst for x in self.out.get(seed, []))
            near.update(x.src for x in self.into.get(seed, []) if x.type in ("belongs-to", "found-in"))
        return kind, self.order(near)

    def tree(self, ids: list[str]) -> list[tuple[int, str]]:
        """(depth, id) in time order, a child under what it belongs to or was found in."""
        chosen = set(ids)
        parents: dict[str, str] = {}
        for i in ids:
            targets = {x.type: x.dst for x in self.out.get(i, []) if x.dst in chosen}
            parent = targets.get("belongs-to") or targets.get("found-in")
            if parent:
                parents[i] = parent
        children: dict[str, list[str]] = {}
        for child, parent in parents.items():
            children.setdefault(parent, []).append(child)
        out: list[tuple[int, str]] = []
        seen: set[str] = set()

        def step(node: str, depth: int) -> None:
            if node in seen:
                return
            seen.add(node)
            out.append((depth, node))
            for child in self.order(children.get(node, [])):
                step(child, depth + 1)

        for node in ids:
            if node not in parents:
                step(node, 0)
        for node in ids:  # a cycle would have no root
            step(node, 0)
        return out
