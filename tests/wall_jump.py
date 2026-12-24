"""A wall clock that a helper thread keeps moving, as on 24 December: an hour slow, then right again (#854)."""
from __future__ import annotations

import contextlib
import itertools
import threading
import time


@contextlib.contextmanager
def jumping_wall_clock(monkeypatch):
    """``time.time`` jumps by an hour both ways while the block runs; yields the offsets the program has read."""
    real, stop, offset, seen = time.time, threading.Event(), [0.0], set()

    def move():
        for value in itertools.cycle((-3600.0, 0.0, 3600.0, 0.0)):
            offset[0] = value
            if stop.wait(0.001):
                return

    def wall():
        value = offset[0]
        seen.add(value)
        return real() + value

    mover = threading.Thread(target=move, daemon=True)
    with monkeypatch.context() as patch:
        patch.setattr(time, "time", wall)
        mover.start()
        try:
            yield seen
        finally:
            stop.set()
            mover.join()
