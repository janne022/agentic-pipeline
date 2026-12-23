"""Waiting for CI through GitHub events, with a timed read as fallback (#795, decision ``deterministic-ci-waits``).

``gh event listen --follow`` runs as a child for the length of one CI wait. Nothing it writes is parsed: any
new output (an event, or the line it prints when it is attached again after a lost connection) only means "read
the pull request now". The reading stays with the caller. Events are not replayed, so a read also happens after
``EVENT_FALLBACK_SECONDS`` without one.

A listener that cannot be started, is not attached in ``ATTACH_SECONDS``, ends or writes more than
``OUTPUT_LIMIT_BYTES`` is said once and not started again by this object: the caller then reads every
``poll_seconds``.

No threads: the output goes to a temporary file whose size is looked at every ``TICK_SECONDS``.
"""

from __future__ import annotations

import contextlib
import math
import os
import re
import sys
import tempfile
from typing import IO, Any, Callable, ContextManager, Iterator

from . import gh_run

EVENT_FALLBACK_SECONDS = 300  # with a working listener, the longest time between two reads
EVENT_GAP_SECONDS = 10  # the shortest one: a burst of events is one read
ATTACH_SECONDS = 30  # how long the listener may take to say that it is attached
TICK_SECONDS = 1
OUTPUT_LIMIT_BYTES = 1024 * 1024  # a wait sees a few hundred bytes per event
EVENTS = ("check_suite.status.changed", "state.changed", "head.changed")
_REPOSITORY = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")

#: ``start(repository, pr, limit_seconds)`` -> a context manager over a listener with ``ended()``,
#: ``size()`` and ``last_line()``.
Start = Callable[[str, int, float], ContextManager[Any]]


class _Child:
    def __init__(self, process: Any, out: IO[bytes]) -> None:
        self._process, self._out = process, out

    def ended(self) -> int | None:
        return self._process.poll()

    def size(self) -> int:
        return os.fstat(self._out.fileno()).st_size

    def last_line(self) -> str:
        """For the message about a listener that ended; only then, because reading moves the shared file offset."""
        self._out.seek(max(0, self.size() - 400))
        lines = self._out.read(400).decode("utf-8", "replace").strip().splitlines()
        return "".join(c for c in lines[-1] if c.isprintable())[:200] if lines else ""


@contextlib.contextmanager
def start_gh(repository: str, pr: int, limit_seconds: float) -> Iterator[_Child]:
    """The real listener. It gets the environment, and so the token, that every other ``gh`` call gets."""
    if not _REPOSITORY.fullmatch(repository):
        raise ValueError(f"not an OWNER/NAME repository: {repository[:100]!r}")
    kinds = ",".join(f"com.github.pull_request.{kind}.v1" for kind in EVENTS)
    with tempfile.TemporaryFile() as out, gh_run.follow(
            ["gh", "event", "listen", "--resource", f"https://github.com/{repository}/pull/{int(pr)}",
             "--event", kinds, "--follow"],  # gh ends by itself a little after the wait does
            out, timeout=math.ceil(limit_seconds) + gh_run.GH_TIMEOUT_SECONDS) as process:
        yield _Child(process, out)


class CiEvents:
    """The waits of one belt. ``start`` None: no listener, every pause is ``poll_seconds``."""

    def __init__(self, start: Start | None, *, clock: Callable[[], float], sleep: Callable[[float], None],
                 poll_seconds: float) -> None:
        self.start, self.clock, self.sleep, self.poll_seconds = start, clock, sleep, poll_seconds

    @contextlib.contextmanager
    def waiting(self, repository: str, pr: int, limit_seconds: float) -> Iterator["CiWait"]:
        """One CI wait. The listener is attached (or given up) before this yields, so the caller's first read
        comes after the subscription; it is ended when the block is left, however it is left."""
        wait = CiWait(self)
        try:
            wait.attach(repository, pr, limit_seconds)
            yield wait
        finally:
            wait.close()

    def give_up(self, why: str) -> None:
        self.start = None
        print(f"apipe run: CI events are not used ({why}); CI is read every {self.poll_seconds} s",
              file=sys.stderr, flush=True)


class CiWait:
    def __init__(self, events: CiEvents) -> None:
        self.events = events
        self._open = contextlib.ExitStack()
        self._listener: Any = None
        self._seen = 0  # the output size at the last read; more than this is a wake-up

    def attach(self, repository: str, pr: int, limit_seconds: float) -> None:
        events = self.events
        if events.start is None:
            return
        try:
            self._listener = self._open.enter_context(events.start(repository, pr, limit_seconds))
        except (OSError, ValueError) as exc:
            events.give_up(f"gh event listen cannot be started: {exc}")
            return
        deadline = events.clock() + min(ATTACH_SECONDS, limit_seconds)
        while not self._listener.size() and self._listener.ended() is None and events.clock() < deadline:
            events.sleep(TICK_SECONDS)
        attached = self._listener.size() > 0
        if attached:
            events.sleep(TICK_SECONDS)  # the rest of the message, or the exit that follows an error
        if not self._broken() and not attached:
            self._drop(f"gh event listen did not attach in {ATTACH_SECONDS} s")
        if self._listener is not None:
            self._seen = self._listener.size()

    def pause(self, left: float, *, soon: bool = False) -> None:
        """Return when the next read is due; ``left`` is what remains of the wait. ``soon``: the last read
        failed, so wait as long as without a listener. Events do not shorten that; the read at its end covers what
        arrived."""
        events = self.events
        if soon or self._listener is None:
            events.sleep(min(events.poll_seconds, left))
            if not self._broken():
                self._seen = self._listener.size()
            return
        due = events.clock() + min(EVENT_FALLBACK_SECONDS, left)
        events.sleep(min(EVENT_GAP_SECONDS, left))
        while not self._broken():  # a listener that just ended: read now, events may be lost
            size, rest = self._listener.size(), due - events.clock()
            if size > self._seen or rest <= 0:
                self._seen = size  # taken before the read: what arrives during it wakes the next pause
                return
            events.sleep(min(TICK_SECONDS, rest))

    def _broken(self) -> bool:
        """Give up a listener that ended or writes too much."""
        if self._listener is None:
            return True
        status = self._listener.ended()
        if status is not None:
            self._drop(f"gh event listen ended with status {status}: {self._listener.last_line()}")
        elif self._listener.size() > OUTPUT_LIMIT_BYTES:
            self._drop(f"gh event listen wrote more than {OUTPUT_LIMIT_BYTES} bytes")
        return self._listener is None

    def _drop(self, why: str) -> None:
        self.close()
        self.events.give_up(why)

    def close(self) -> None:
        self._listener = None
        self._open.close()
