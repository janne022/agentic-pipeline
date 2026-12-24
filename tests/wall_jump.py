"""A wall clock that goes forward by an hour with every read: any lifetime timed by it is over at the check (#854)."""
from __future__ import annotations

import itertools
import time

from agentic_pipeline.ci_admission import CIAdmissionAuthority


def jump_wall_clock_on_every_read(monkeypatch, *authorities):
    """``time.time`` is an hour further ahead at each read, also where an authority holds it as its clock.

    ``authorities`` are the ones built before this call; later ones take the class default.
    """
    real, reads = time.time, itertools.count(1)

    def wall():
        return real() + 3600.0 * next(reads)

    monkeypatch.setattr(time, "time", wall)
    # A ``clock=time.time`` default is bound when the class is made: patching the module alone does not reach it.
    defaults = CIAdmissionAuthority.__init__.__kwdefaults__
    if defaults["clock"] is real:
        monkeypatch.setitem(defaults, "clock", wall)
    for authority in authorities:
        if authority._clock is real:
            monkeypatch.setattr(authority, "_clock", wall)
