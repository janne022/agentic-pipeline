"""Lease and reservation lifetimes, measured with the boot clock (#753).

A lifetime is stored twice: the wall-clock ``expires_at`` of its row, and here the boot id with the
``CLOCK_BOOTTIME`` deadline. Within the same boot only the boot-time deadline counts: a wall-clock change
cannot move that clock, and it keeps counting while the machine is suspended. With another boot id, a
missing or malformed value, an injected ``now``, or on a platform without that clock, ``expires_at``
decides.

The values are in a table of their own, so a station of an older version still reads and writes the
database: it ignores the table and uses ``expires_at``.
"""
from __future__ import annotations

import math
import sqlite3
import time

from .process_supervisor import read_boot_id

SCHEMA = """
CREATE TABLE IF NOT EXISTS boot_deadlines (
    holder_id TEXT PRIMARY KEY,
    boot_id TEXT,
    boot_deadline REAL
);
"""

#: Float rounding allowed when a stored deadline is held against the lifetime it was made from.
_ROUNDING_SECONDS = 0.001

#: ``(boot id, seconds since boot)``.
BootReading = tuple[str, float]
#: One look at both clocks: ``(wall-clock now, boot reading or None)``.
Reading = tuple[float, "BootReading | None"]


def boot_now() -> BootReading | None:
    """The boot id and the boot-time clock, or None where either cannot be read."""
    clock = getattr(time, "CLOCK_BOOTTIME", None)
    boot_id = read_boot_id() if clock is not None else None
    if boot_id is None:
        return None
    try:
        return boot_id, time.clock_gettime(clock)
    except OSError:
        return None


def read(now_epoch: float | None = None) -> Reading:
    """The current time. An injected ``now_epoch`` is the whole answer: no boot clock is consulted."""
    if now_epoch is not None:
        return float(now_epoch), None
    return time.time(), boot_now()


def record(conn: sqlite3.Connection, holder_id: str, boot: BootReading | None, lifetime_seconds: float) -> None:
    """Store the boot-time deadline of a new lease or reservation; nothing without a boot clock."""
    if boot is not None:
        conn.execute("INSERT INTO boot_deadlines (holder_id, boot_id, boot_deadline) VALUES (?, ?, ?)",
                     (holder_id, boot[0], boot[1] + lifetime_seconds))


def forget(conn: sqlite3.Connection, holder_id: str) -> None:
    conn.execute("DELETE FROM boot_deadlines WHERE holder_id = ?", (holder_id,))


def ends_at(conn: sqlite3.Connection, holder_id: str, started_at: float, expires_at: float, reading: Reading) -> float:
    """The wall-clock instant, seen at ``reading``, at which the holder ends: it is over once that is ``<= now``.

    A stored deadline further away than the holder's own lifetime is malformed, so it cannot keep it alive.
    """
    now, boot = reading
    if boot is not None:
        row = conn.execute("SELECT boot_id, boot_deadline FROM boot_deadlines WHERE holder_id = ?",
                           (holder_id,)).fetchone()
        if row is not None and row[0] == boot[0] and isinstance(row[1], float) and math.isfinite(row[1]):
            left = row[1] - boot[1]
            if left <= float(expires_at) - float(started_at) + _ROUNDING_SECONDS:
                return now + left
    return float(expires_at)


def is_over(conn: sqlite3.Connection, holder_id: str, started_at: float, expires_at: float, reading: Reading) -> bool:
    """The one expiry rule of leases and verification reservations."""
    return ends_at(conn, holder_id, started_at, expires_at, reading) <= reading[0]
