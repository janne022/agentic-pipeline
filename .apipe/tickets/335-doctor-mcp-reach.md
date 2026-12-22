# Ticket 335-doctor-mcp-reach: Doctor checks that role MCP tools are reachable

issue: #335
branch: claude/335-doctor-mcp-reach

## Goal
`apipe install doctor` checks that every MCP tool a rendered role lists is actually reachable: its server is configured for the target and the tool name exists on that server (#335 item "doctor does not check role-to-MCP reachability").

## Requirements
1. Find the doctor (`apipe install doctor`, src/agentic_pipeline/install_claude.py or a doctor module) and how roles list tools (`tools:` frontmatter in the installed `.claude/agents/*.md`, names like `mcp__apipe__graph_definition`, `mcp__apipe-dev__wsl_pytest`).
2. For each installed role file in the target, parse its `tools:` list; for each `mcp__<server>__<tool>` entry: (a) the server `<server>` must be configured in the target's `.mcp.json` (read-only; do not write it); (b) for first-party servers whose tool list is known in code (`agentic_pipeline.mcp_tools.SPECS` for `apipe`, the dev MCP's tool table for `apipe-dev`), the tool must exist there. Unknown third-party servers: check (a) only.
3. Each problem is a doctor finding naming the role, the tool and what is missing; the doctor's exit status follows its existing convention for findings. A role listing no MCP tools produces nothing.
4. Tests on a tmp target: all reachable -> no finding; a role lists a tool on an unconfigured server -> finding; a role lists an `mcp__apipe__` tool that `SPECS` lacks -> finding; a third-party server configured -> no finding for its tools.
5. Read-only: never write `.mcp.json`, `.claude/settings*.json` or `.claude/agents/**`.

## Acceptance
- [ ] The four tests pass via wsl_pytest.
- [ ] Existing doctor/install tests pass: `wsl_pytest tests -k "doctor or install_claude"` (state counts).
- [ ] On this repo's own checkout, the doctor's new check reports exactly the expected state (state what it reports; note that #543's pending role render may make the apipe tool lists differ).

## Files
- the doctor module
- tests

## Out of scope
Fixing any mismatch it finds in owner-only files.

## Decisions
- Run the decision-citation gate and cite what it names.
