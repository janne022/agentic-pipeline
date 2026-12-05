# Ticket 581-step-rest: Graph: random step test, feature-map limit, index README

issue: #581
branch: claude/581-step-rest

## Goal
The rest of #581: the random comparison of the step matcher covers repeated groups with repetitions again, `feature-map` stays fast on large features, and the README describes the index exactly.

## Requirements
1. The random comparison in `tests/test_graph_steps.py` again generates repeated groups that contain repetitions. The reference (Python's `re`) runs in a subprocess with a timeout per case; a case where the reference times out is skipped and counted, never treated as a difference. The test reports the count and fails if more than a small share of cases is skipped. It stays within a few seconds.
2. `feature-map` (CLI and MCP, `repo_graph/store.py` near line 948 and its callers) loads at most a fixed number of scenarios per feature and of `step_results` rows, sorted deterministically, and says when it cut (total and shown). The byte bound of the output still holds. With 10,000 scenarios in one feature it answers in under 2 s on both backends.
3. README: the index paragraph is its own paragraph; it says that definitions with less than 3 characters of literal text (only parameters, alternatives, optional text, or short literals) are unindexed; and that a definition cut by the compile budget makes the single-hit steps of its keyword unknown.
4. No other result changes: nodes, edges, `step_results` and the other queries on this repository are the same as on `main`.

## Acceptance
- [ ] The random test with repeated groups that contain repetitions passes and reports its skipped count; a deliberately wrong matcher (in a test) is caught.
- [ ] A test of `feature-map` with 10,000 scenarios: cut stated, total right, time bound generous; the existing feature-map tests pass unchanged.
- [ ] The README statements are checked against behaviour.

## Files
- tests/test_graph_steps.py, src/agentic_pipeline/repo_graph/store.py (and the feature-map callers in the CLI and MCP server if needed), README.md, tests for feature-map

## Out of scope
A further filter for definitions without literal text, the matcher itself.

## Decisions
- Run the decision-citation gate and cite whatever it names.
