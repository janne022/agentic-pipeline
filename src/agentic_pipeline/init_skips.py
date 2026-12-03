"""The one definition of which directories `apipe init` never looks into.

Shared by `init` (gate detection) and `init_facts` (`init --json` facts) so
that the proposed gates and the reported facts cannot disagree about
evidence under dependency, build, vendored or symlinked directories.
"""

from __future__ import annotations

import os
from pathlib import Path

from .agentdocs import DEPENDENCY_DIR_NAMES
from .manifest import ManifestError, load_validate

#: Directory names never walked, on top of the dependency directories.
SKIP_NAMES = DEPENDENCY_DIR_NAMES | {
    ".git", ".worktrees", ".tox", ".mypy_cache", ".pytest_cache", "__pycache__",
    "obj", ".next", ".nuxt",
}
SKIP_PATHS = frozenset({".apipe/artifacts"})


def vendored_dirs(repo_root: Path) -> set[str]:
    """The manifest's `vendored:` directories; empty when it cannot be read."""
    try:
        manifest = load_validate(Path(repo_root) / ".apipe" / "pipeline.yaml")
    except (ManifestError, OSError, ValueError):
        return set()
    return {v.strip("/") for v in manifest.vendored}


def skipped(rel: Path, root: Path, vendored: set[str]) -> bool:
    """Whether a repo-relative path lies under a directory the walk skips."""
    parts = rel.parts
    cur = root
    for i, part in enumerate(parts[:-1]):
        prefix = "/".join(parts[: i + 1])
        cur = cur / part
        if part in SKIP_NAMES or prefix in vendored or prefix in SKIP_PATHS \
                or cur.is_symlink():
            return True
    return False


def walk(root: Path, vendored: set[str]):
    """`os.walk` over `root` that prunes skipped directories (sorted)."""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        here = Path(dirpath)
        rel_dir = here.relative_to(root).as_posix()
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_NAMES
            and not (here / d).is_symlink()
            and (d if rel_dir == "." else f"{rel_dir}/{d}") not in vendored | SKIP_PATHS
        )
        yield here, rel_dir, filenames
