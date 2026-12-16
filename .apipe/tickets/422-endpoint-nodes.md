# Ticket 422-endpoint-nodes: Graph: endpoint nodes with EXPOSES and CALLS edges (first slice)

issue: #422
branch: claude/422-endpoint-nodes

## Goal
First slice of #422: the graph build emits `endpoint` nodes with `EXPOSES` edges from server route declarations and `CALLS` edges from client call sites, reusing the route reader that `impact.py` uses today at query time. `apipe impact` output stays exactly the same.

## Requirements
1. Find the route identity rule and readers in src/agentic_pipeline/impact.py (`route:<VERB> <path>`, frontend-to-backend joins) and the graph builder/store in src/agentic_pipeline/repo_graph/. Move or expose the reader so the build and impact share one implementation (no second parser).
2. At build time, emit one `endpoint` node per route identity (id = the existing rule), an `EXPOSES` edge from the server declaration node to it, and a `CALLS` edge from each client call site node to it, with source spans and the same `resolved:` provenance style as other edges. A route whose verb cannot be read gets `route:? <path>` and joins nothing.
3. Snapshot compatibility: follow how earlier node/edge kinds were added (e.g. TESTED_BY in #561); an old snapshot without endpoint nodes must still load.
4. Requirement 3 of #422 (impact reading the nodes instead of recomputing) is optional in this slice: do it only if output stays byte-identical on the existing fixtures; otherwise leave impact as is and say so.
5. Contract nodes (`USES_CONTRACT`) are out of scope for this slice.
6. Tests first: one server route + one client call -> one endpoint node with one EXPOSES and one CALLS edge; unreadable verb -> `route:? <path>` and no join; `apipe impact` output on the existing impact fixtures unchanged (regression test comparing to current output).

## Acceptance
- [ ] The three tests pass via wsl_pytest.
- [ ] Existing graph and impact tests pass: `wsl_pytest tests -k "impact or graph" -m "not slow"` or the closest selection that finishes (state it and the counts).

## Files
- src/agentic_pipeline/impact.py
- src/agentic_pipeline/repo_graph/**
- tests

## Out of scope
Contract nodes, MCP exposure (mcp_server.py is being changed by #543).

## Decisions
- Run the decision-citation gate and cite what it names.
