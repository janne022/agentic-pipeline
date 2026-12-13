# Ticket 607-entry-point-data: Library modules stop importing entry points

issue: #607
branch: claude/607-entry-point-data

## Goal
Library modules stop importing entry-point modules: `agent_roles` and `feature_surfaces` read shared data from a module that both the entry points and they import (#607; this also removes the #606 edge guard_hook -> agent_roles -> mcp_server).

## Requirements
1. Find what `agent_roles` reads from `mcp_server` (e.g. `TOOLS`, tool names) and what `feature_surfaces` reads from `cli`, `mcp_server` and `dev_mcp`. Move that data (names, descriptions, tables; not the server/CLI machinery) into one or more data modules that import no entry point (e.g. `src/agentic_pipeline/mcp_tools.py`, `dev_mcp_tools.py`, `cli_commands.py`, or one `surfaces_data.py`: choose and state). The entry points import the data from there, so there is still one source of truth.
2. If `feature_surfaces` introspects the CLI parser itself (argparse/click objects) and the data cannot be separated without duplicating it, say so: keep that one exception with a precise `why`, and remove the others. Do not duplicate tables by hand.
3. Remove every #607 exception from `[tool.apipe.architecture]` that is fixed; if `guard_hook -> agent_roles` no longer reaches `mcp_server`, remove the #606 exceptions too (both the `guard-stdlib-only` one for agent_roles only if agent_roles is now stdlib-only within the guard contract, and the `target = "mcp_server"` one) and say which remain.
4. No change in behaviour or output: `apipe agent init` renders byte-identical role files (`tests/test_agent_roles.py` render-drift tests must pass without touching `.claude/agents/**`, which is guard-protected), the MCP tool lists, CLI help and feature-surface outputs are unchanged (their tests pass).
5. Lint/type ratchet does not grow (tests/test_lint.py, tests/test_types.py); decision `enforced_by` entries stay valid (tests/test_decision_enforcers.py).

## Acceptance
- [ ] The #607 exceptions are gone (or one remains with a stated reason); tests/test_architecture.py passes on the real tree.
- [ ] tests/test_agent_roles.py (render drift), the MCP server, dev MCP, CLI and feature-surface tests pass in WSL (name them in the report).
- [ ] `python -c "import agentic_pipeline.agent_roles, sys; assert 'agentic_pipeline.mcp_server' not in sys.modules"` passes (and the same for feature_surfaces vs cli/dev_mcp/mcp_server, if fixed).

## Files
- src/agentic_pipeline/agent_roles.py, feature_surfaces.py, mcp_server.py, dev_mcp.py, cli.py (data only), new data module(s), pyproject.toml, tests

## Out of scope
#605 (guard yaml/manifest imports), #609, other refactors of the entry points.

## Decisions
- Run the decision-citation gate and cite whatever it names (each with a one-line reason).
