"""One way to run ``gh`` with a timeout (#771).

A ``gh`` that hangs must not hang a run. On a timeout the child and everything it
started are killed (its process group on POSIX, its tree on Windows) and
``subprocess.TimeoutExpired`` is raised. Output goes to temporary files, not pipes:
a full pipe cannot block the child, and a descendant that keeps a handle open cannot
block the read. The caller decides what a timeout means: a read may be repeated, a
call that changes something on GitHub has an unknown result. A SIGTERM or SIGHUP
that ends the caller while ``gh`` runs ends ``gh`` first.

The limit is per ``gh`` call, not per merge decision. A decision makes several reads,
and its mergeability poll alone can take 10 x 63 s, so a ``gh`` that stops answering
can hold one decision for about 15 minutes of waiting (the belt takes a timed-out
decision at most 3 times).

``follow`` is the one ``gh`` that stays open (``gh event listen``, #795): its limit is ``gh``'s own
``--timeout``, and its tree is killed when the block that uses it ends.
"""

from __future__ import annotations

import contextlib
import io
import os
import signal
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import IO, Callable, Iterator

GH_TIMEOUT_SECONDS = 60
TIMED_OUT = "gh timed out after"


def timeout_message(exc: subprocess.TimeoutExpired) -> str:
    return f"{TIMED_OUT} {exc.timeout:g} s"


def run(argv: list[str], *, cwd: str | Path | None = None,
        errors: str = "strict") -> subprocess.CompletedProcess[str]:
    """Run ``argv`` (never a shell) for at most ``GH_TIMEOUT_SECONDS``; output is decoded as UTF-8."""
    timeout = GH_TIMEOUT_SECONDS
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err, _ends_with_caller() as watch:
        process = subprocess.Popen(argv, cwd=cwd, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                   start_new_session=os.name == "posix")
        try:
            watch(process)
            process.wait(timeout=timeout)
        finally:
            if process.returncode is None:  # timed out or interrupted
                _kill_tree(process)
        return subprocess.CompletedProcess(argv, process.returncode, _text(out, errors), _text(err, errors))


@contextlib.contextmanager
def follow(argv: list[str], out: IO[bytes], *, timeout: int) -> Iterator[subprocess.Popen]:
    """Start a ``gh`` that stays open, output to ``out``; it and its children are killed when the block ends.

    ``--timeout`` is added, so it also ends by itself if this process is killed without a chance to end it.
    """
    with _ends_with_caller() as watch:
        process = subprocess.Popen([*argv, "--timeout", f"{timeout}s"], stdin=subprocess.DEVNULL, stdout=out,
                                   stderr=out, start_new_session=os.name == "posix")
        try:
            watch(process)
            yield process
        finally:
            if process.returncode is None:
                _kill_tree(process)


@contextlib.contextmanager
def _ends_with_caller() -> Iterator[Callable[[subprocess.Popen], None]]:
    """End the watched children's process groups when SIGTERM or SIGHUP ends this process.

    ``gh`` has its own session, so such a signal would otherwise leave it running. Only a
    signal still at its default action is taken (an ignored or handled one is left alone),
    and only on the main thread, where Python allows it. The process then ends by the same
    signal. A block inside another one (a ``gh`` read while ``follow`` is open) adds its child
    to the outer block's. Ctrl-C needs none of this: it raises, and the child is killed on the way out.
    """
    if os.name != "posix" or threading.current_thread() is not threading.main_thread():
        yield lambda _process: None
        return
    outer = next((h for h in map(signal.getsignal, (signal.SIGTERM, signal.SIGHUP)) if hasattr(h, "watched")), None)
    handle = outer or _handler()
    mine: list[subprocess.Popen] = []
    handle.starting += 1  # a signal that arrives while a child is being started waits for it

    def watch(child: subprocess.Popen) -> None:
        mine.append(child)
        handle.watched.append(child)
        handle.started()

    taken = [] if outer else [s for s in (signal.SIGTERM, signal.SIGHUP) if signal.getsignal(s) == signal.SIG_DFL]
    try:
        for signum in taken:
            signal.signal(signum, handle)
        yield watch
    finally:
        if not mine:  # the child never started: the signal still counts
            handle.started()
        for child in mine:
            handle.watched.remove(child)
        for signum in taken:
            signal.signal(signum, signal.SIG_DFL)


def _handler() -> Callable[..., None]:
    pending: list[int] = []

    def end(signum: int) -> None:
        for child in handle.watched:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                if child.returncode is None:  # not reaped, so the pgid is still ours
                    os.killpg(child.pid, signal.SIGKILL)
        signal.signal(signum, signal.SIG_DFL)
        os.kill(os.getpid(), signum)

    def handle(signum: int, _frame: object) -> None:
        if handle.starting:
            pending.append(signum)
        else:
            end(signum)

    def started() -> None:
        handle.starting -= 1
        if pending and not handle.starting:
            end(pending[0])

    handle.watched, handle.starting, handle.started = [], 0, started
    return handle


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
