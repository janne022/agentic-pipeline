# Ticket 634-ts-edges: TypeScript export-from, require and import() as dependency edges

issue: #634
branch: claude/634-ts-edges

## Goal
TypeScript `export ... from`, `require("...")` and `import("...")` become dependency edges, so the architecture gate checks them instead of listing them as not checked (#634 item 4).

## Requirements
1. The TypeScript/JavaScript extractor in `src/agentic_pipeline/repo_graph/` (find where `import ... from` becomes a DEPENDS_ON edge; tree-sitter queries or similar) also records: `export { x } from "m"` and `export * from "m"`; `require("m")` with a string-literal argument; dynamic `import("m")` with a string-literal argument. Each edge carries the line, like existing import edges. Non-literal arguments are not edges.
2. `archgate.py`: these forms now resolve like `import ... from` (relative, tsconfig `paths`/`baseUrl`); only non-literal `require(x)`/`import(x)` stay listed as `not checked: <file>:<line> (dynamic import)`.
3. Graph output on this repository and on the existing graph fixtures: only new edges are added (no existing edge changes); the graph equality/snapshot tests that exist pass, updated only where they pin the edge set of a fixture containing these forms (state each change).
4. Re-vendor if a vendored module changes (vendor_pipeline; LF; content-only).

## Acceptance
- [ ] Extractor tests: one per form (export-from, export-star, require literal, import() literal) produce an edge with the right line; non-literal require/import() produce none.
- [ ] archgate tests: a forbidden edge via `export ... from` and via `require("...")` fails the gate; a non-literal `require(x)` is listed as not checked.
- [ ] tests/graph_fixture, tests/test_archgate.py, tests/test_archexport.py, tests/test_lint.py, tests/test_types.py, tests/test_init.py pass in WSL.

## Files
- src/agentic_pipeline/repo_graph/ (TS/JS extraction), archgate.py, tests, docs/architecture-contracts.md (remove the TS limit note)

## Out of scope
Python extraction, the auto-required check decision (#634 item 3).

## Decisions
- Run the decision-citation gate and cite whatever it names (each with a one-line reason).
