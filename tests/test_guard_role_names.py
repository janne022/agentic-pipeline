"""The guard's subagent allow-list equals the renderer's role set (#606)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from agentic_pipeline import agent_roles, guard_hook, role_names

SRC = Path(__file__).resolve().parents[1] / "src"
# The names ALLOWED_SPAWNS held on main: REQUIRED + OPTIONAL from agent_roles.
MAIN_REQUIRED = {"planner", "researcher", "spec-verifier", "backend-worker",
                 "frontend-worker", "qa-judge"}
MAIN_OPTIONAL = {"designer"}
BUILTIN = {"Explore", "Plan", "claude-code-guide", "web-fetch"}


def test_single_source_of_truth() -> None:
    assert agent_roles.REQUIRED_ROLES is role_names.REQUIRED_ROLES
    assert agent_roles.OPTIONAL_ROLES is role_names.OPTIONAL_ROLES


def test_guard_default_and_optional_roles_equal_agent_roles() -> None:
    allowed = set(guard_hook.ALLOWED_SPAWNS) - BUILTIN
    assert allowed == set(agent_roles.REQUIRED_ROLES) | set(agent_roles.OPTIONAL_ROLES)
    assert set(agent_roles.REQUIRED_ROLES) <= allowed
    assert set(agent_roles.OPTIONAL_ROLES) <= allowed


def test_guard_name_set_unchanged_from_main() -> None:
    assert set(guard_hook.ALLOWED_SPAWNS) == MAIN_REQUIRED | MAIN_OPTIONAL | BUILTIN


def test_guard_does_not_import_agent_roles() -> None:
    code = ("import sys, agentic_pipeline.guard_hook; "
            "print('agentic_pipeline.agent_roles' in sys.modules)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True,
                         text=True, check=True, env={"PYTHONPATH": str(SRC)})
    assert out.stdout.strip() == "False"
