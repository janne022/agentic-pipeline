"""One way to run ``gh`` with a timeout (#771).

A ``gh`` that hangs must not hang a run. On a timeout the child and everything it
started are killed (its process group on POSIX, its tree on Windows) and
``subprocess.TimeoutExpired`` is raised. Output goes to temporary files, not pipes:
a full pipe cannot block the child, and a descendant that keeps a handle open cannot
block the read. The caller decides what a timeout means: a read may be repeated, a
call that changes something on GitHub has an unknown result.
"""

from __future__ import annotations

import io
import os
import signal
import subprocess
import tempfile
from pathlib import Path
from typing import IO

GH_TIMEOUT_SECONDS = 60
TIMED_OUT = "gh timed out after"


def timeout_message(exc: subprocess.TimeoutExpired) -> str:
    return f"{TIMED_OUT} {exc.timeout:g} s"


def run(argv: list[str], *, cwd: str | Path | None = None,
        errors: str = "strict") -> subprocess.CompletedProcess[str]:
    """Run ``argv`` (never a shell) for at most ``GH_TIMEOUT_SECONDS``; output is decoded as UTF-8."""
    timeout = GH_TIMEOUT_SECONDS
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        process = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                   start_new_session=os.name == "posix")
        try:
            process.wait(timeout=timeout)
        finally:
            if process.returncode is None:  # timed out or interrupted
                _kill_tree(process)
        return subprocess.CompletedProcess(argv, process.returncode, _text(out, errors), _text(err, errors))


def _text(stream: IO[bytes], errors: str) -> str:
    stream.seek(0)
    # the wrapper translates newlines, as text mode did; detach leaves the file for its owner to close
    reader = io.TextIOWrapper(stream, encoding="utf-8", errors=errors)
    try:
        return reader.read()
    finally:
        reader.detach()


def _kill_tree(process: subprocess.Popen) -> None:
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)  # not reaped yet, so the pgid is still ours
        except (ProcessLookupError, PermissionError):
            pass
    else:
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], stdin=subprocess.DEVNULL,
                           capture_output=True, check=False, timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            pass  # the direct child is still killed below
    process.kill()
    process.wait(timeout=30)
