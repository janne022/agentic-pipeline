"""Repo files the package reads at run time: one resolver for checkout and wheel.

``path("docs/portable-lifecycle-contract.md")`` names a repo-relative file or
directory. Run from a source checkout (``<root>/src/agentic_pipeline`` next to a
``pyproject.toml`` that names this project) it returns the checkout's own copy;
run from an installed wheel it returns the copy packaged under
``agentic_pipeline/assets/`` (the build maps the same repo paths there, see
``[tool.hatch.build.targets.wheel.force-include]`` in ``pyproject.toml``). The
result need not exist: callers decide what a missing asset means.
"""

from __future__ import annotations

import tomllib
from pathlib import Path, PurePosixPath

PROJECT_NAME = "agentic-pipeline"
PACKAGE_DATA = "assets"


def checkout_root() -> Path | None:
    """The source checkout this package is running from, else None.

    Identity-checked (the layout and the project name), so a wheel installed under
    some other project's ``.venv`` is never mistaken for a checkout.
    """
    here = Path(__file__).resolve()
    pkg = here.parent
    if pkg.name != "agentic_pipeline" or pkg.parent.name != "src":
        return None
    cand = here.parents[2]
    try:
        project = tomllib.loads((cand / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if project.get("project", {}).get("name") != PROJECT_NAME:
        return None
    return cand


def package_data_dir() -> Path:
    return Path(__file__).resolve().parent / PACKAGE_DATA


def path(rel: str) -> Path:
    """Repo-relative POSIX path -> the file or directory to read."""
    pure = PurePosixPath(rel)
    if pure.is_absolute() or ".." in pure.parts or not pure.parts:
        raise ValueError(f"asset path must be repo-relative without '..': {rel!r}")
    root = checkout_root()
    if root is not None and (root / pure).exists():
        return root / pure
    return package_data_dir() / pure
