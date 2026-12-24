"""Role names the guard and the role renderer share (#606).

Standard library only, so the guard can import it without reaching the
renderer (agent_roles), the MCP server or yaml. agent_roles re-exports these
names; there is no second copy.
"""

from __future__ import annotations

import re

REQUIRED_ROLES: tuple[str, ...] = (
    "planner",
    "researcher",
    "spec-verifier",
    "backend-worker",
    "frontend-worker",
    "qa-judge",
)
OPTIONAL_ROLES: tuple[str, ...] = ("designer",)
# The names extensions.py accepts for gates and new roles.
KEBAB = re.compile(r"^[a-z][a-z0-9-]*$")
# Claude Code's own agents. A role a repository adds under one of these names is
# not a spawn permission: it would open the built-in agent instead. Sources,
# checked for #827: "docs" is code.claude.com/docs/en/sub-agents (read
# 2026-12-23), "program" the strings of an installed claude 2.1.346. The table
# is in docs/install-claude.md. A name is never dropped for going out of use:
# an older or newer claude may still answer to it.
CLAUDE_AGENTS = frozenset({
    "general-purpose",     # docs; program
    "claude",              # docs
    "statusline-setup",    # docs; program
    "claude-code-guide",   # docs; program
    "web-fetch",           # docs; program
    "Explore",             # docs; program
    "Plan",                # docs; program
    "fork",                # docs ("fork the current conversation"); program
    "worker",              # program only: subagent_type of coordinator mode
    "workflow-subagent",   # program only: the Workflow tool's default agent
    "output-style-setup",  # in neither today; refused on main, so kept
})


def is_added_role_name(name: object) -> bool:
    """True if `name` may be spawned when a repository lists it under `roles:` (#809)."""
    return (isinstance(name, str) and KEBAB.fullmatch(name) is not None
            and name not in CLAUDE_AGENTS)
