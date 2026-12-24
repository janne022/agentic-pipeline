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
# The kinds `patterns` groups.
PATTERN_KINDS = ("finding", "refusal", "failure", "stop", "intervention", "ci", "misuse")
_PR = re.compile(r"(?:pr[:#]?|#)?(\d{1,7})", re.I)
_SHA = re.compile(r"[0-9a-f]{7,40}")
# how a link reads when a trail goes against it: "<the case above> follows <this one>"
INVERSE = {"belongs-to": "contains", "found-in": "found", "followed-by": "follows", "repaired-by": "repairs"}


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
    file: str = ""  # a path or its end
    path: tuple[str, ...] = ()  # one of these, exactly as recorded
    unit: str = ""
    since: str = ""  # inclusive
    until: str = ""  # exclusive
    timed: str = ""
    attribution: str = ""
    undated: bool = False
    flow: bool = False
    late: bool = False
    with_unit: bool = False
    pattern_cases: bool = False  # what `patterns` looks at: its kinds, and of ci only what was sent back
    outside: bool = False  # the dated cases before `since` or from `until`, instead of those between
    duplicates: bool = False  # only the possible duplicates, which are in no other filter
    distinct: str = ""  # "item" or "unit": one case per item or sample unit

    def but(self, **changes) -> "Filter":
        return dataclasses.replace(self, **changes)

    def flags(self) -> list[str]:
        """The `list` options that rebuild this filter."""
        out: list[str] = []
        for field in dataclasses.fields(self):
            value = getattr(self, field.name)
            name = f"--{field.name.replace('_', '-')}"
            if value is True:
                out.append(name)
            elif value not in ("", None, False, ()):
                for one in value if isinstance(value, tuple) else (value,):  # a repeated option
                    # a value from a source may start with "-", which argparse takes as an option unless joined
                    out.extend([f"{name}={one}"] if str(one).startswith("-") else [name, str(one)])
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


def in_window(e: Event, f: Filter) -> bool:
    before, from_until = bool(f.since and e.at < f.since), bool(f.until and e.at >= f.until)
    if f.outside:
        return bool(e.at) and (before or from_until)
    if f.since or f.until:
        return bool(e.at) and not (before or from_until)
    return True


def in_patterns(e: Event) -> bool:
    return e.kind in PATTERN_KINDS and (e.kind != "ci" or e.outcome == "sent-back")


def matches(e: Event, f: Filter) -> bool:
    if bool(e.duplicate_of) != f.duplicates:
        return False
    if f.pattern_cases and not in_patterns(e):
        return False
    if f.station and not station_is(f.station, e.station):
        return False
    if f.kind and e.kind not in f.kind.split(","):
        return False
    if f.undated and e.at:
        return False
    for name in ("key", "outcome", "source", "feature", "unit", "timed", "attribution"):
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
    if f.path and not set(f.path) & set(e.files):
        return False
    if not in_window(e, f):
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
        """Depth-first (depth, link, id) along the named link types; each event once. The link reads from the
        case above: the stored type, or its inverse when the trail goes against it."""
        seen = {start}
        found: list[tuple[int, str, str]] = []

        def near(node: str, depth: int) -> list[tuple[int, str, str]]:
            next_ = {x.dst: x.type for x in self.out.get(node, []) if x.type in outgoing}
            next_.update({x.src: INVERSE[x.type] for x in self.into.get(node, []) if x.type in incoming})
            return [(depth, next_[other], other) for other in reversed(self.order(next_))]

        stack = near(start, 1)  # a stack, not recursion: a chain can be longer than Python's limit
        while stack:
            depth, kind, node = stack.pop()
            if node not in seen:
                seen.add(node)
                found.append((depth, kind, node))
                stack.extend(near(node, depth + 1))
        return found

    def came_from(self, start: str) -> list[tuple[int, str, str]]:
        return self.walk(start, ("belongs-to", "found-in"), ("followed-by", "repaired-by"))

    def after(self, start: str) -> list[tuple[int, str, str]]:
        """Repairs and what followed; a review or contract also gives what was found or done under it.

        A finding also gives what followed the review it was found in: that is recorded, though it need not be
        about this finding, so it keeps the link type followed-by."""
        if self.events[start].kind != "finding":
            return self.walk(start, ("repaired-by", "followed-by"), ("belongs-to", "found-in"))
        rows = self.walk(start, ("repaired-by", "followed-by"), ())
        seen = {start, *(r[2] for r in rows)}
        for link in self.out.get(start, []):
            if link.type == "found-in":
                for row in self.walk(link.dst, ("followed-by",), ()):
                    if row[2] not in seen:
                        seen.add(row[2])
                        rows.append(row)
        return rows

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
        parent_of: dict[str, str] = {}
        for i in ids:
            targets = {x.type: x.dst for x in self.out.get(i, []) if x.dst in chosen}
            parent = targets.get("belongs-to") or targets.get("found-in")
            if parent:
                parent_of[i] = parent
        children: dict[str, list[str]] = {}
        for child, parent in parent_of.items():
            children.setdefault(parent, []).append(child)
        out: list[tuple[int, str]] = []
        seen: set[str] = set()

        roots = [i for i in ids if i not in parent_of]
        for root in [*roots, *ids]:  # the second pass: a cycle would have no root
            stack = [(0, root)]
            while stack:
                depth, node = stack.pop()
                if node not in seen:
                    seen.add(node)
                    out.append((depth, node))
                    stack.extend((depth + 1, c) for c in reversed(self.order(children.get(node, []))))
        return out
