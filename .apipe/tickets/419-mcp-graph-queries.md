# Ticket 419-mcp-graph-queries: MCP tools for impact, orphans, co-change and documentation

issue: #419
branch: claude/419-mcp-graph-queries

## Goal
The graph answers impact, orphans, co-change and documentation questions, but only on the CLI. Expose them as read-only tools on the `apipe` MCP server.

## Requirements
1. Add `graph_impact`, `graph_orphans`, `graph_cochange` and `graph_documentation` to `src/agentic_pipeline/mcp_server.py`, through the existing tool table, `BOUNDS`, envelope, caveat and "no snapshot" refusal.
2. One code path per question: the tool calls the function the CLI command calls (`impact.impact_closure`; `query_graph` with kind `orphans`, `cochange` or `documentation`). If the CLI handler holds logic of its own, such as filtering or notes, move it into the shared function and leave the CLI output unchanged.
3. Arguments match the CLI: `repo` is always required; `graph_impact` takes `targets` (a non-empty list of strings); the others take what their CLI query takes, optional where it is optional there. Invalid arguments give a `ToolError`, never a traceback.
4. `graph_impact`: the module docstring says a traversal tool must declare a depth bound. Read how `impact_closure` is bounded, declare that bound in `BOUNDS`, echo it, and update the docstring. `results` is a list of rows; map the impact result to rows that each carry their kind and provenance, so cutting rows never cuts inside one. Whatever the CLI reports besides rows (unread client lines, unknown targets, caveats) is also in the response and stays inside the byte bound. Nothing is dropped silently.
5. `graph_orphans` carries the CLI's caveat that a missing edge is not proof of dead code.
6. The four tools accept `max_bytes` like the decision tools (`_SIZED_TOOLS`), default 16 KiB, up to 64 KiB. The existing graph tools keep their bounds.
7. The tools never build or write a snapshot. A missing, old-schema or corrupt store gives a typed refusal, as for the existing graph tools.
8. Register the tools where the repo tracks surfaces: `features.py` (then `uv run apipe features readme --write`), and the docs page that lists the MCP tools. `feature_surfaces.mcp_ids()` must list them.
9. Do not edit agent role files, `agent_roles_data`, `.claude/agents`, `AGENTS.md` or `install_claude.py`: PR #521 changes the roles, and adding the tools to roles follows after it. Say so in the PR, which is "Part of #419".

## Acceptance
- [ ] A parity test per tool: the same rows as the CLI equivalent on a fixture graph.
- [ ] A truncation test per tool: output over `max_bytes` is cut on whole rows, marked, and the rendered response is within the bound.
- [ ] Tests: no snapshot, unknown symbol or target, and empty or wrongly typed `targets`; the CLI output is unchanged.
- [ ] `feature_surfaces.mcp_ids()` lists the four tools and the surfaces tests pass.

## Files
- src/agentic_pipeline/mcp_server.py, impact.py or repo_graph only if logic moves, features.py, README.md (generated block), docs, tests/test_mcp_server.py

## Out of scope
Role files and tool lists; new graph queries; changes to what the queries find.

## Decisions
- Run the decision-citation gate and cite whatever it names.
