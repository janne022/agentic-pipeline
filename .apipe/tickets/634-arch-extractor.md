# Ticket 634-arch-extractor: Architecture gate: unparsable files reported; more TypeScript import forms

issue: #634
branch: claude/634-arch-extractor

## Goal
Two of the #634 follow-ups to the `architecture` gate: (a) a Python file that does not parse at head is reported as `not checked: <file> (unparsable)` instead of silently falling back to the extractor's edges; (b) TypeScript `export ... from "x"`, `require("x")` and `import("x")` become dependency edges instead of "not checked".

## Requirements
1. Find the architecture gate and its import extractor (grep src/agentic_pipeline for `architecture` gate / "not checked"). For (a), on SyntaxError when parsing a Python file at head, add `not checked: <path> (unparsable)` to the gate's report the same way other not-checked items are reported, and do not use fallback edges for it. Decide whether an unparsable file fails the gate or only warns: keep whatever "not checked" does today and say which.
2. For (b), extend the TypeScript extractor so `export { a } from "./x"`, `export * from "./x"`, `const y = require("./x")` and `await import("./x")` (string-literal specifiers only) produce edges resolved like `import ... from`. Non-literal `require(expr)` / `import(expr)` stay "not checked".
3. Tests first: fixtures for each new TS form giving the expected edge (and a layering violation detected through it), a non-literal dynamic import staying "not checked", and an unparsable Python file reported as `not checked: ... (unparsable)`.

## Acceptance
- [ ] The new tests pass, and existing architecture tests pass: `wsl_pytest tests -k architecture`.
- [ ] A layering violation reached only through `export ... from` or `require("...")` is detected (test).

## Files
- the architecture gate/extractor module(s)
- tests for them

## Out of scope
Part 2 of #601 (native-tool config generation) and the required-check decision (owner).

## Decisions
- Run the decision-citation gate and cite what it names.
