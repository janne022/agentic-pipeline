"""Machine-wide slots for heavy dev-MCP test runs.

Several agents call `wsl_pytest` at once and the CI runners share the same WSL
machine, so unbounded parallel runs starve each other until the client's MCP
idle timeout fires. A slot is an OS-locked file in a per-user directory:

- Windows: `msvcrt.locking` on one byte far past the holder record, so the
  record stays readable by a waiting process;
- POSIX: `fcntl.flock`.

The OS drops the lock when the holding process dies, so a crashed run never
leaks its slot. The holder record (pid, worktree, start time) is JSON written
at offset 0 and is informational only; the lock is the truth.

Budget: wait + run must fit under Claude Code's 1800 s MCP idle timeout, so
the total is capped at `TOTAL_CAP_S` and the run limit is what is left after
the wait actually spent.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Callable

DEFAULT_SLOTS = 1
DEFAULT_WAIT_S = 1200
DEFAULT_RUN_S = 1500
TOTAL_CAP_S = 1700
MIN_RUN_S = 60
_LOCK_OFFSET = 1 << 30  # lock byte, far beyond the holder record
POLL_S = 0.5
WAIT_ENV = "APIPE_DEV_" + "SLOT_WAIT_S"


def _env_int(name: str, default: int, minimum: int = 0) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value >= minimum else default


def slot_count() -> int:
    return _env_int("APIPE_DEV_TEST_SLOTS", DEFAULT_SLOTS, 1)


def wait_limit_s() -> int:
    configured = _env_int(WAIT_ENV, DEFAULT_WAIT_S, 0)
    return clamp_wait(configured)


def run_limit_s() -> int:
    return _env_int("APIPE_DEV_TEST_TIMEOUT_S", DEFAULT_RUN_S, 1)


def clamp_wait(wait_s: float) -> float:
    """The wait may not eat the whole budget: leave `MIN_RUN_S` for the run."""
    return max(0, min(wait_s, TOTAL_CAP_S - MIN_RUN_S))


def clamp_run(run_s: float, waited_s: float) -> float:
    """Run limit for what is left after `waited_s`, so wait + run <= cap."""
    return max(1, min(run_s, TOTAL_CAP_S - max(0, waited_s)))


def lock_dir() -> Path:
    override = os.environ.get("APIPE_DEV_LOCK_DIR", "").strip()
    if override:
        return Path(override)
    if sys.platform == "win32":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
        return Path(base) / "agentic-pipeline" / "locks"
    runtime = os.environ.get("XDG_RUNTIME_DIR", "").strip()
    if runtime:
        return Path(runtime) / "agentic-pipeline" / "locks"
    return Path.home() / ".cache" / "agentic-pipeline" / "locks"


def _try_lock(fd: int) -> bool:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _unlock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, _LOCK_OFFSET, os.SEEK_SET)
        try:
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        return
    import fcntl

    fcntl.flock(fd, fcntl.LOCK_UN)


class Slot:
    """A held slot; `release()` is idempotent and the OS releases it on exit."""

    def __init__(self, fd: int, path: Path) -> None:
        self._fd: int | None = fd
        self.path = path

    def release(self) -> None:
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        try:
            os.ftruncate(fd, 0)
        except OSError:
            pass
        try:
            _unlock(fd)
        finally:
            os.close(fd)

    def __enter__(self) -> "Slot":
        return self

    def __exit__(self, *exc: Any) -> None:
        self.release()


def try_acquire(worktree: str, directory: Path | None = None, slots: int | None = None) -> Slot | None:
    directory = directory or lock_dir()
    directory.mkdir(parents=True, exist_ok=True)
    for index in range(slots if slots is not None else slot_count()):
        path = directory / f"test-slot-{index}.lock"
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        if not _try_lock(fd):
            os.close(fd)
            continue
        record = json.dumps({"pid": os.getpid(), "worktree": worktree,
                             "started": time.strftime("%Y-%m-%dT%H:%M:%S%z")})
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, record.encode("utf-8"))
        return Slot(fd, path)
    return None


def holders(directory: Path | None = None, slots: int | None = None) -> list[dict[str, Any]]:
    """Holder records of the slots (best effort; a free slot has none)."""
    directory = directory or lock_dir()
    found: list[dict[str, Any]] = []
    for index in range(slots if slots is not None else slot_count()):
        path = directory / f"test-slot-{index}.lock"
        try:
            text = path.read_bytes()[:4096].decode("utf-8", "replace").strip("\x00 \r\n")
            record = json.loads(text) if text else None
        except (OSError, ValueError):
            record = None
        if isinstance(record, dict):
            found.append(record)
    return found


def acquire(
    worktree: str,
    *,
    wait_s: float,
    is_cancelled: Callable[[], bool] = lambda: False,
    on_wait: Callable[[float], None] | None = None,
    directory: Path | None = None,
    slots: int | None = None,
    poll_s: float = POLL_S,
) -> tuple[Slot | None, float, list[dict[str, Any]]]:
    """Wait up to `wait_s` for a slot: (slot or None, seconds waited, holders).

    `on_wait(waited)` is called about every poll so the caller can send
    progress. A cancelled wait returns no slot.
    """
    start = time.monotonic()
    while True:
        slot = try_acquire(worktree, directory, slots)
        waited = time.monotonic() - start
        if slot is not None:
            return slot, waited, []
        if waited >= wait_s or is_cancelled():
            return None, waited, holders(directory, slots)
        if on_wait is not None:
            on_wait(waited)
        time.sleep(min(poll_s, max(0.0, wait_s - waited)))
