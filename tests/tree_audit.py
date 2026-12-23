"""Record writes into the watched directories of one source tree (#680).

Uses the interpreter's audit events, so it sees a file that exists only for a
moment. It sees this process only: what a subprocess writes is not recorded.
"""
from __future__ import annotations

import os
import sys

WATCHED = ("src", "tests", "scripts", ".claude", ".apipe", "docs")
# Git-ignored caches that the suite fills on purpose.
ALLOWED = (".apipe/graph",)
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND


class TreeAudit:
    def __init__(self, root: os.PathLike[str] | str) -> None:
        self._prefix = os.path.join(os.path.realpath(root), "")
        self._written: list[str] = []

    def install(self) -> None:
        """Add the hook to this process; Python has no way to remove one."""
        sys.addaudithook(self.hook)

    def drain(self) -> list[str]:
        written, self._written = self._written, []
        return list(dict.fromkeys(written))

    def hook(self, event: str, args: tuple) -> None:
        if event == "open":
            path, mode, flags = args
            if any(c in mode for c in "wax+") if isinstance(mode, str) else flags & _WRITE_FLAGS:
                self._record(event, path)
        elif event in ("os.remove", "os.rmdir"):
            self._record(event, args[0], args[1])
        elif event == "os.mkdir":
            # mkdir(exist_ok=True) on a directory that is there changes nothing.
            if isinstance(args[0], (str, bytes, os.PathLike)) and not os.path.isdir(args[0]):
                self._record(event, args[0], args[2])
        elif event == "os.rename":
            self._record(event, args[0], args[2])
            self._record(event, args[1], args[3])
        elif event in ("os.link", "os.symlink"):
            self._record(event, args[1], args[-1])
        elif event == "os.truncate":
            self._record(event, args[0])

    def _record(self, event: str, path: object, dir_fd: object = -1) -> None:
        # An int is a file descriptor; a name relative to dir_fd cannot be resolved here.
        if not isinstance(path, (str, bytes, os.PathLike)) or dir_fd not in (-1, None):
            return
        full = os.path.abspath(os.fsdecode(path))
        if not full.startswith(self._prefix):
            return
        rel = full[len(self._prefix):].replace(os.sep, "/")
        parts = rel.split("/")
        if parts[0] not in WATCHED or "__pycache__" in parts:
            return
        if any(rel == a or rel.startswith(a + "/") for a in ALLOWED):
            return
        self._written.append(f"{event} {rel}")
