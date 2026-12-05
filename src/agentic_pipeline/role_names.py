"""Role names the guard and the role renderer share (#606).

Standard library only, so the guard can import it without reaching the
renderer (agent_roles), the MCP server or yaml. agent_roles re-exports these
names; there is no second copy.
"""

from __future__ import annotations

REQUIRED_ROLES: tuple[str, ...] = (
    "planner",
    "researcher",
    "spec-verifier",
    "backend-worker",
    "frontend-worker",
    "qa-judge",
)
OPTIONAL_ROLES: tuple[str, ...] = ("designer",)
