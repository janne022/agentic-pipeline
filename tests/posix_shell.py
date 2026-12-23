"""The POSIX shells the tests start, found on Windows too.

Claude Code runs hook commands under Git Bash, which a default Git for Windows
install does not put on PATH: from PowerShell there is no `sh`, and a bare `bash`
is System32's WSL launcher. So on Windows the shells next to `git` come first.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path


def _find(name: str) -> str | None:
    if os.name != "nt":
        return shutil.which(name)
    git = shutil.which("git")
    # git.exe is in <Git>\cmd or <Git>\<toolchain>\bin; <Git>\bin sets up PATH.
    for root in list(Path(git).parents)[1:3] if git else []:
        if (root / "bin" / f"{name}.exe").is_file():
            return str(root / "bin" / f"{name}.exe")
    found = shutil.which(name)
    return None if found and "system32" in found.lower() else found


# Resolved at import: install tests replace shutil.which.
SH = _find("sh")
BASH = _find("bash")
