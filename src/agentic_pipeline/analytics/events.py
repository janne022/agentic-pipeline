"""The normalised event, the typed link and what a reader reports."""
from __future__ import annotations

import datetime as dt
import hashlib
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

SCHEMA_VERSION = 1
SUMMARY_MAX = 300
FIELD_MAX = 200
FILES_MAX = 20
LINK_TYPES = ("belongs-to", "found-in", "repaired-by", "followed-by")
ATTRIBUTIONS = ("reviewer", "person", "derived")


def clean(value: Any, limit: int = SUMMARY_MAX) -> str:
    """Text from a source as data: no control or format characters, one line, bounded."""
    if value is None:
        return ""
    text = str(value)[: limit * 4]
    text = "".join(" " if unicodedata.category(c)[0] == "C" else c for c in text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def digest(*parts: Any) -> str:
    """A short stable name for an id that must not be shown: the same input gives the same name everywhere."""
    text = "\x1f".join(str(p) for p in parts)
    return hashlib.sha256(text.encode("utf-8", errors="surrogateescape")).hexdigest()[:12]


def timestamp(value: Any) -> str:
    """UTC in one fixed width, so that strings sort as times; "" when unreadable."""
    if not isinstance(value, str) or not value:
        return ""
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.timezone.utc)
        # not strftime: its %Y does not pad a year before 1000, and these strings must sort and parse
        return parsed.astimezone(dt.timezone.utc).replace(tzinfo=None).isoformat(timespec="microseconds") + "Z"
    except (ValueError, OverflowError):
        return ""


@dataclass(frozen=True)
class Event:
    """One recorded thing. ``station`` is the station it belongs to; for a finding, the one that
    should have caught it, with ``found_at`` the one that did."""

    id: str
    at: str
    source: str
    station: str
    kind: str
    key: str = ""
    severity: str = ""
    outcome: str = ""
    found_at: str = ""
    feature: str = ""
    milestone: str = ""
    attempt: str = ""
    run: str = ""
    pr: int | None = None
    commit: str = ""
    files: tuple[str, ...] = ()
    summary: str = ""
    evidence: str = ""
    attribution: str = "derived"
    unit: str = ""
    seconds: float | None = None
    timed: str = ""
    # the finding this row may repeat (`maybe_posted_as`, #830); such a case is counted apart, never in a total
    duplicate_of: str = ""

    @property
    def item(self) -> str:
        """What moves through the stations: a unit, or one milestone of it."""
        base = self.unit or self.id
        return f"{base}/{self.milestone}" if self.milestone else base


@dataclass(frozen=True, order=True)
class Link:
    src: str
    type: str
    dst: str


@dataclass
class ReadResult:
    name: str
    path: str
    status: str = "ok"  # ok | partial | missing | unreadable
    events: list[Event] = field(default_factory=list)
    links: list[Link] = field(default_factory=list)
    read: dict[str, int] = field(default_factory=dict)
    skipped: dict[str, int] = field(default_factory=dict)
    # the tables and files that record something here and were not read in full: a count of 0 from them is unknown
    partly: set[str] = field(default_factory=set)
    # the wall-clock time at which what was read stops being true although no file changes; 0 is never
    stale_after: float = 0.0

    def count(self, what: str, by: int = 1) -> None:
        self.read[what] = self.read.get(what, 0) + by

    def skip(self, why: str, by: int = 1) -> None:
        self.skipped[why] = self.skipped.get(why, 0) + by


class Reader(Protocol):
    name: str

    def paths(self) -> list[Path]:
        """The files whose change makes the index stale."""

    def read(self) -> ReadResult:
        """Read the source without writing to it."""
