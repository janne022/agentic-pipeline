"""What is a link in a target's folders, and where does it lead (#861).

`apipe init` and `apipe install claude` follow a linked folder that stays in the target and
refuse one that leads outside it. The check only reads, before the first write; a link put
there between the check and the write is not caught.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Iterable

#: The bit of a Windows reparse tag saying the entry stands for another name.
_NAME_SURROGATE = 0x20000000


def is_link(st: os.stat_result) -> bool:
    """A symlink, or a Windows reparse point that stands for another name (a junction, a
    symlink made by WSL), which `islink` does not report. Other reparse points, such as
    OneDrive placeholders, are normal files and folders."""
    tag = getattr(st, "st_reparse_tag", 0)  # Windows only
    return stat.S_ISLNK(st.st_mode) or bool(tag & _NAME_SURROGATE)


def _plain(path: str) -> Path:
    """`path` for comparing: without the Windows long-path prefix, of a drive or of a network
    share, in this platform's case."""
    if path.startswith("\\\\?\\"):
        if path[4:8].upper() == "UNC\\":
            path = "\\\\" + path[8:]
        elif path[5:6] == ":":
            path = path[4:]
    return Path(os.path.normcase(path))


def leading_outside(target: Path, files: Iterable[str]) -> tuple[str, str] | None:
    """(folder, what it is) of the first folder on the way to one of `files` that must not be
    written through; None when there is none.

    `target` is resolved, `files` are relative to it with "/". Such a folder is a link that
    leads outside `target` or leads nowhere, or an entry that cannot be looked at, which may
    be such a link. The permissions of a folder are not judged here: nothing may need writing
    there. The files themselves are not looked at.
    """
    inside = _plain(os.path.realpath(target))
    for rel in files:
        parts = rel.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            here = "/".join(parts[:i])
            path = target / here
            try:
                st = os.lstat(path)
            except (FileNotFoundError, NotADirectoryError):
                break  # not there: nothing below it either
            except OSError:
                above = "/".join(parts[:i - 1])
                if above and not os.access(target / above, os.X_OK):
                    here = above  # that folder is what cannot be entered
                return here, "not readable"
            if is_link(st):
                try:
                    os.readlink(path)
                except (OSError, ValueError):  # a kind of link Python cannot follow
                    return here, "a link that leads nowhere"
                goal = os.path.realpath(path)
                if not _plain(goal).is_relative_to(inside):
                    return here, f"a link that leads outside the target, to {goal}"
                if not os.path.exists(path):  # dangling, or a loop
                    return here, "a link that leads nowhere"
    return None
