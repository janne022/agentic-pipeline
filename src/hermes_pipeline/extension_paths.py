"""Path and section constants for user extensions, free of heavy imports.

`acceptance_executor` (the frozen harness) and `extensions` both need these;
keeping them here avoids pulling agent_roles/model_routing into the executor.
"""
from __future__ import annotations

EXTENSION_DIRS = (".hermes/roles/", ".hermes/steps/", ".hermes/extensions/")
LINE_SECTIONS = ("gates", "roles", "flow", "ports", "extensions")
