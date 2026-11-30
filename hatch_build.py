"""Build hook: ship repo files inside the wheel as package data.

The design workflow files, the ASVS data and the contract table live outside
``src/agentic_pipeline`` (``agentic_pipeline.assets`` reads them from the checkout
when running from source). A wheel build maps them to
``agentic_pipeline/assets/<repo-relative path>``; the table is
``[tool.hatch.build.targets.wheel.hooks.custom.assets]`` in ``pyproject.toml``.

Editable installs skip this: the files are already beside the source, and a
force-include would create ``site-packages/agentic_pipeline/`` and shadow the
source package with a namespace package.
"""

from __future__ import annotations

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

PREFIX = "agentic_pipeline/assets/"


class AssetsBuildHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict) -> None:
        if version == "editable":
            return
        assets = self.config.get("assets", {})
        if not assets:
            raise ValueError("hooks.custom.assets is empty: the wheel would lack its assets")
        for rel in assets:
            build_data["force_include"][rel] = PREFIX + rel
