"""Library modules read tool names from data modules, not from entry points (#607)."""

from __future__ import annotations

import subprocess
import sys

import pytest

ENTRY_POINTS = ("mcp_server", "dev_mcp", "cli")


@pytest.mark.parametrize("module", ["agent_roles", "feature_surfaces"])
def test_import_and_name_lookup_load_no_entry_point(module: str) -> None:
    code = (
        f"import agentic_pipeline.{module} as m, sys\n"
        "m.apipe_tool_names() if hasattr(m, 'apipe_tool_names') else (m.mcp_ids(), m.mcp_dev_ids())\n"
        f"bad = [n for n in {ENTRY_POINTS!r} if 'agentic_pipeline.' + n in sys.modules]\n"
        "assert not bad, bad\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_names_match_entry_point_tables() -> None:
    from agentic_pipeline import dev_mcp, dev_mcp_tools, mcp_server, mcp_tools

    assert [t["name"] for t in mcp_server.TOOLS] == list(mcp_tools.TOOL_NAMES)
    assert [t["name"] for t in dev_mcp.TOOLS] == list(dev_mcp_tools.TOOL_NAMES)
