# Ticket 594-prefilter-equality: Graph: prefilter equality on fixtures, README note

issue: #594
branch: claude/594-prefilter-equality

## Goal
The step prefilter of #593 is shown to change no graph result on the feature fixtures, and the README states its one intended result change (#594).

## Requirements
1. A test that builds the graph of each feature fixture used by the graph tests (find them via tests/test_graph_steps.py, tests/test_graph_tested_by.py, tests/test_graph_feature_nodes.py) with the matcher's prefilter off and on (the switch #593 added to `Matcher` in `src/agentic_pipeline/repo_graph/stepmatch.py`) and asserts equal nodes, edges and `step_results`. If the build has no way to pass the switch, add the smallest seam (a module-level default or a keyword) that does not change the default behaviour.
2. A one-off comparison of each fixture built with main's source before #593 (commit 1032df89) against this head, stated in the PR body (command and result).
3. The README says that once the work budget is spent, a step the prefilter proves unmatchable is `unmatched`, not `unknown`; the README test of tests/test_graph_steps.py covers it if it checks index statements.
4. `self.dead:list[StepDef]` near stepmatch.py:1194 gets a space after the colon.

## Acceptance
- [ ] The equality test passes on all feature fixtures in WSL.
- [ ] The comparison with 1032df89 in the PR body: equal.
- [ ] README sentence present.

## Files
- tests (new file or tests/test_graph_step_prefilter.py), src/agentic_pipeline/repo_graph/stepmatch.py (seam and nit only), README.md

## Out of scope
The prefilter itself, the matcher, the literal index.

## Decisions
- Run the decision-citation gate and cite whatever it names.
