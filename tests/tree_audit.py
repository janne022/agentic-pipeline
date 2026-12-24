"""Record writes into the watched directories of one source tree (#680).

Uses the interpreter's audit events, so it sees a file that exists only for a
moment. A path is read twice: as written, and as the file system reads it (through
symlinks). On Windows either may be in any case or in the extended-length form. So a
write by a name inside a watched directory counts even if a link leads it out of the
tree, and a write by a name outside counts if a link leads it in.

What stays unseen:

* what a subprocess writes (the hook belongs to this process only);
* writes made in C code, which raise no audit event: sqlite databases and their
  journals, and other extension modules;
* operations relative to a directory descriptor (``dir_fd``). An ``open`` event
  does not carry the descriptor, so that name is read against the working directory;
* a write that names the target of a link that leads out of the tree (a watched
  directory or a name in one), not the name inside it;
* a hard link made outside the tree, and Windows UNC and device paths;
* what a test makes ``realpath`` itself return by patching what it calls (``os.lstat``,
  ``os.readlink``); the path as written is still read;
* ``..`` after a symlink, which is collapsed as text before the link is read;
* metadata changes (``chmod``, ``utime``) and the creation of a junction;
* in ``conftest.py``: a fixture teardown in a run that stopped early (``-x``, which
  fails anyway), writes after the last test's teardown, and a write in a later
  fixture's teardown when the last test's own check already failed the run.
"""
from __future__ import annotations

import os
import sys

WATCHED = ("src", "tests", "scripts", ".claude", ".apipe", "docs")
# Git-ignored caches that the suite fills on purpose.
ALLOWED = (".apipe/graph",)
_WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_APPEND
# Bound at import: a test that patches os.path must not hide its own writes.
_abspath, _realpath, _isdir = os.path.abspath, os.path.realpath, os.path.isdir
_join, _split, _normcase = os.path.join, os.path.split, os.path.normcase


class TreeAudit:
    def __init__(self, root: os.PathLike[str] | str) -> None:
        self._prefix = _join(_plain(_realpath(root)), "")
        self._written: list[str] = []

    def install(self) -> None:
        """Add the hook to this process; Python has no way to remove one."""
        sys.addaudithook(self.hook)

    def drain(self) -> list[str]:
        written, self._written = self._written, []
        return list(dict.fromkeys(written))

    def hook(self, event: str, args: tuple) -> None:
        # An exception from an audit hook fails the watched operation. A test may have
        # patched what the audit calls, and a late write runs while the interpreter stops.
        try:
            self._see(event, args)
        except Exception:  # noqa: BLE001 - never fail the watched operation
            pass

    def _see(self, event: str, args: tuple) -> None:
        if event == "open":
            path, mode, flags = args
            if any(c in mode for c in "wax+") if isinstance(mode, str) else flags & _WRITE_FLAGS:
                self._record(event, path)
        elif event == "_winapi.CopyFile2":  # shutil.copy2 on Windows, Python 3.14
            self._record(event, args[1])
        elif event in ("os.remove", "os.rmdir"):
            self._record(event, args[0], args[1], follow=False)
        elif event == "os.mkdir":
            # mkdir(exist_ok=True) on a directory that is there changes nothing.
            if isinstance(args[0], (str, bytes, os.PathLike)) and not _isdir(args[0]):
                self._record(event, args[0], args[2], follow=False)
        elif event == "os.rename":
            self._record(event, args[0], args[2], follow=False)
            self._record(event, args[1], args[3], follow=False)
        elif event in ("os.link", "os.symlink"):
            self._record(event, args[1], args[-1], follow=False)
        elif event == "os.truncate":
            self._record(event, args[0])

    def _record(self, event: str, path: object, dir_fd: object = -1, follow: bool = True) -> None:
        """Keep ``path``, as written and as resolved, where it lies in a watched directory.

        ``follow`` is False for an operation on a name (remove, rename, link): a
        symlink in the last place is then the thing changed, not its target.
        """
        # An int is a file descriptor; a name relative to dir_fd cannot be resolved here.
        if not isinstance(path, (str, bytes, os.PathLike)) or dir_fd not in (-1, None):
            return
        full = _abspath(os.fsdecode(path))
        written, resolved = _plain(full), _resolve(full, follow)
        # The same name in another case is one entry, in the case the file system gave.
        if _normcase(written) != _normcase(resolved):
            self._keep(event, written)
        self._keep(event, resolved)

    def _keep(self, event: str, full: str) -> None:
        if not _normcase(full).startswith(_normcase(self._prefix)):
            return
        rel = full[len(self._prefix):].replace(os.sep, "/")
        folded = _normcase(rel).replace(os.sep, "/")
        parts = folded.split("/")
        if parts[0] not in WATCHED or "__pycache__" in parts:
            return
        if any(folded == a or folded.startswith(a + "/") for a in ALLOWED):
            return
        self._written.append(f"{event} {rel}")


def _plain(path: str) -> str:
    """``path`` without the Windows extended-length prefix."""
    if os.sep == "\\" and path.startswith("\\\\?\\"):
        rest = path[4:]
        return "\\\\" + rest[4:] if rest.upper().startswith("UNC\\") else rest
    return path


def _resolve(full: str, follow: bool) -> str:
    """The absolute path ``full`` with its symlinks resolved; ``full`` if that fails.

    A UNC or device path is left alone, because resolving it opens it.
    """
    plain = _plain(full)
    if os.sep == "\\" and plain.startswith("\\\\"):
        return plain
    try:
        if follow:
            return _plain(_realpath(full))
        head, name = _split(full)
        return _join(_plain(_realpath(head)), name)
    except Exception:  # noqa: BLE001 - what realpath calls can be patched by the running test
        return plain
