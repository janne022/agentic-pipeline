# Ticket 581-step-index: Graph: index step definitions so matching scales

issue: #581
branch: claude/581-step-index

## Goal
Linking scenarios to step definitions works for an ordinary project (#581): a step is compared only with the definitions that can match it, so the work limit of a build is spent on real candidates.

## Requirements
1. An index of the step definitions in `repo_graph/stepmatch.py`, built once per build: for each definition the literal text that every match must contain (for example its literal prefix, or its longest literal word), so that a step is evaluated only against definitions whose literals it contains, plus the definitions without a usable literal. The index is exact: it may let through a definition that does not match, never drop one that does. Case-insensitive patterns, Cucumber optional text and alternatives, parameter types and pytest-bdd parsers are handled, or such definitions go to the unindexed group.
2. With 1500 Cucumber expression definitions that use `{int}` and `{string}` and 5000 different steps, every step that has a match is matched within the existing work limit. The limit itself does not change.
3. Same results: wherever a build stayed within the limit before, it gives the same matches, statuses, candidates and edges with the index; a test compares both on random definitions and steps.
4. Past the limit, a step is matched only if no definition that was not evaluated could match it (with the index: no unevaluated definition of its candidate set); otherwise it is unknown with the reason. Today it can be stored as matched although an unevaluated regex definition could also match.
5. The index costs are charged to the work limit, and its size is linear in the definitions. Results do not depend on file order, hash seed or platform.
6. An incremental build without a change in a feature file, a step file or a parameter type does not derive the steps again (today it costs as much as a full build).
7. The README states measured times and how the limit is spent.

## Acceptance
- [ ] Failing first: the case of requirement 2 leaves most steps unknown on `main` and matches them all here (test with a generous time limit).
- [ ] A test for requirement 4 (a spent limit, a plain and a regex definition).
- [ ] The random comparison of requirement 3 over several seeds.
- [ ] A table of full and incremental build times on `main` and here, for 500 to 4000 definitions and the shapes plain, regex, custom parameter type, all unknown, ambiguous; and the case of requirement 6.
- [ ] On this repository, nodes, edges and query results are the same as on `main`.

## Files
- src/agentic_pipeline/repo_graph/stepmatch.py, steps.py, stepdefs.py and store.py as needed, README.md, tests/test_graph_steps.py

## Out of scope
The random test against Python's `re`, `feature-map` limits, column-level attribution of calls on one line, case ids and MCP tools of #421.

## Decisions
- Run the decision-citation gate and cite whatever it names.
