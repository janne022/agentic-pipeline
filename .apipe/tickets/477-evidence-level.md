# Ticket 477-evidence-level: qa findings: evidence level field and harvest share

issue: #477
branch: claude/477-evidence-level

## Goal
qa-judge evidence says how strong it is (#477): an optional `level` on each finding's evidence in the structured `json findings` block, validated by the controller, and the harvest reports how much acceptance was settled at `ran` or above.

## Requirements
1. Find the `json findings` schema and its controller validation (search src/agentic_pipeline for "escaped_from" / "found_at" / findings schema, and tests/test_structured_qa_findings.py). Add an optional `level` field with values `said`, `line`, `reasoned`, `ran`, `reproduced`. Where it attaches: if evidence is a list of strings today, add `level` at the finding level (the strongest evidence for that finding) rather than changing the evidence item type; say which in the PR. Unknown values are rejected with a clear error; missing `level` stays valid (backward compatible).
2. The review-findings harvest (find the script that reads verdicts / `data/review-findings`) counts levels and reports the share of findings (or acceptance items, if the harvest tracks those) at `ran` or above. Missing level counts as `unknown`.
3. Do not edit `.claude/agents/**` or `src/agentic_pipeline/agent_roles_data/**` (role text changes force an owner re-render); document the field in the schema doc (find where the findings contract is documented in docs/) instead, and note in the PR that the qa-judge role text can mention it in a later owner-rendered change.
4. Tests first: accept each level, accept missing, reject `level: "maybe"`; harvest share computed on a small fixture.

## Acceptance
- [ ] Schema validation accepts the five values and missing, rejects unknown (tests).
- [ ] The harvest reports the share at `ran` or above on a fixture (test).
- [ ] `wsl_pytest tests -k "findings or harvest"` passes.

## Files
- the findings schema/validation module
- the harvest script
- docs for the findings contract
- tests

## Out of scope
Role text; changing existing evidence item types.

## Decisions
- Run the decision-citation gate and cite what it names.
