# Ticket 585-step-prefilter: Graph: prefilter for step definitions without literal text

issue: #585
branch: claude/585-step-prefilter

## Goal
Step definitions without 3 characters of literal text are tried only against steps they can match, so a project with many of them gets its steps matched instead of unknown once the budget is spent (#585).

## Requirements
1. In `src/agentic_pipeline/repo_graph/stepmatch.py`, every definition that the literal index of #583 leaves unindexed (`_required_runs` / `_grams` give no key, see `Matcher._choose_keys`) gets a cheap, sound prefilter derived from its parsed tree (`Node`): at least the minimum and maximum length of a whole-step match (maximum may be unbounded) and the set of characters a match can start with (or "any"); case folding as the matcher does it (`_fold`, `icase`, JavaScript vs Python flavour). `Matcher.match` tries such a definition only if the step passes its prefilter. Definitions that are refused, unsupported or over budget behave as today.
2. Sound: the prefilter never excludes a definition that would match the step. A random test compares the matcher with and without the prefilter (same generators as the random comparison in `tests/test_graph_steps.py`, including Cucumber expressions with `{int}`, `{float}`, `{string}`, `{word}`, alternatives, optional text, and regexes with classes, anchors and case flags): identical results.
3. Cost: building the prefilter is charged to the build's `Meter` like compiling, and it is bounded per definition.
4. No other result changes: on this repository and the fixtures, nodes, edges and `step_results` are the same as on `main`.
5. The two follow-ups of #586 recorded in #585: `TestLargeFeature` in `tests/test_graph_feature_map.py` times the `feature-map` query alone with a bound of 2 s (the build stays out of the timing); the README timings for feature-map say they are from Windows, with the WSL figures added.

## Acceptance
- [ ] A test with 1500 definitions without literal text (mixed parameter-only expressions and short-literal regexes) and 5000 steps: every step that has a match is matched (compared with the matcher run without a budget), and the build stays within a stated time; the same test fails on `main` (steps left unknown).
- [ ] The random soundness comparison of requirement 2 passes on at least 20,000 cases.
- [ ] Graph results on this repository equal `main` (state the command and the comparison in the PR body).
- [ ] `TestLargeFeature` times only the query, bound 2 s; README updated.

## Files
- src/agentic_pipeline/repo_graph/stepmatch.py, tests/test_graph_steps.py (or a new test file), tests/test_graph_feature_map.py, README.md

## Out of scope
The literal index itself, the regex engine, feature-map limits.

## Decisions
- Run the decision-citation gate and cite whatever it names.
