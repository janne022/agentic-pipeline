# Ticket 606-role-names: Guard reads role names from a stdlib module

issue: #606
branch: claude/606-role-names

## Goal
The guard reads the role names it needs from a standard-library-only module, so `guard_hook` no longer imports `agent_roles` and the last #606 exception goes (#606).

## Requirements
1. Find what `guard_hook` uses from `agent_roles` (role names for the subagent check). Move exactly that data (the names, not the rendering machinery) into a small module that imports only the standard library (e.g. `src/agentic_pipeline/role_names.py`); `agent_roles` imports it from there so there is one source of truth (no hand-copied list). If the names are computed from data that needs a non-stdlib import (e.g. role files parsed with yaml, or `extensions`), state it, and instead make the computation stdlib-only or keep the exception with a precise why (do not weaken the guard).
2. Threat model (state in the PR): the guard is the security boundary; the subagent check must accept exactly the same names as on `main` for every configuration (default roles, optional roles, extension roles if any reach the guard); a test compares the old and new name sets.
3. Remove the #606 `guard-stdlib-only` exception for `guard_hook -> agent_roles` in pyproject.toml; tests/test_architecture.py passes on the real tree.
4. `guard_plugin.py` is not touched (PR #590 open). The rendered `.claude/agents/**` must not change (tests/test_agent_roles.py render drift passes).
5. Lint/type ratchet does not grow (guard modules are mypy-strict; a new module imported by the guard must type-check strictly — add it to mypy `files` if the guard modules are listed there).

## Acceptance
- [ ] The #606 exception is gone (or kept with the stated reason from requirement 1).
- [ ] A test asserts the guard's role-name set equals `agent_roles`' on the real tree (default and with optional roles).
- [ ] `python -c "import agentic_pipeline.guard_hook, sys; print(sorted(m for m in sys.modules if m.startswith('agentic_pipeline')))"` before/after in the PR body.
- [ ] tests/test_guard_*.py, tests/test_agent_roles.py, tests/test_architecture.py, tests/test_lint.py, tests/test_types.py pass in WSL.

## Files
- src/agentic_pipeline/guard_hook.py, agent_roles.py, a new stdlib module, pyproject.toml, tests

## Out of scope
guard_plugin.py, #605's kept exceptions, #607's cli exception.

## Decisions
- Run the decision-citation gate and cite whatever it names (each with a one-line reason).
