"""Hermes harness entry point for the pipeline-guard plugin.

The rules live in ``agentic_pipeline.guard_plugin`` (in the wheel, so an installed
package can guard). This shim only lets Hermes keep loading the plugin by path
from a checkout: it imports that module and re-exports its names, ``register``
included. If ``agentic_pipeline`` is not importable, the checkout's ``src`` is put
on ``sys.path``, found from this file's own location.

The names are copies of the canonical module's, bound at import time. A test
that monkeypatches module state must patch ``agentic_pipeline.guard_plugin``,
whose globals the functions actually read.
"""

from __future__ import annotations

import importlib
import sys
from pathlib import Path


def _canonical():
    try:
        return importlib.import_module("agentic_pipeline.guard_plugin")
    except ModuleNotFoundError as exc:
        # Only "the package itself is not importable" falls back to the checkout's
        # src; any other import failure (including inside guard_plugin) propagates.
        if exc.name != "agentic_pipeline" and not (exc.name or "").startswith("agentic_pipeline."):
            raise
        src = str(Path(__file__).resolve().parents[2] / "src")
        if src not in sys.path:
            sys.path.append(src)
        importlib.invalidate_caches()
        return importlib.import_module("agentic_pipeline.guard_plugin")


_canonical_module = _canonical()
globals().update(
    {name: value for name, value in vars(_canonical_module).items()
     if not (name.startswith("__") and name.endswith("__"))}
)
