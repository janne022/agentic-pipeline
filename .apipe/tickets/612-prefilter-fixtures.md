# Ticket 612-prefilter-fixtures: Prefilter equality: fixtures that exercise the prefilter and budget

issue: #612
branch: claude/612-prefilter-fixtures

## Goal
The graph prefilter equality test can catch an unsound prefilter and sees the budget change (#612).

## Requirements
1. A feature fixture (under the fixtures `tests/test_graph_prefilter_equality.py` already uses; find them) in which several steps are matched only by definitions without literal text of 3+ characters: parameter-only Cucumber expressions (`{int} {word}`, `{string}`), short-literal regexes (`^(\d+) x$`), in Python (behave/pytest-bdd) and JavaScript (cucumber-js) flavour. The equality test includes it and the fixture builds a graph with those steps matched (assert at least N matched steps via those definitions, so the fixture cannot rot into a no-op).
2. A test that monkeypatches the prefilter to reject every definition and asserts the graphs differ on at least the new fixture (the equality check would have caught it).
3. A fixture/test with the work budget lowered for the test (monkeypatch the build's limit; find the constant) so that some steps go past the budget; at graph level, a step ruled out by the prefilter is `unmatched` with the prefilter on and `unknown` with it off, and the other steps are equal.
4. No change to production code unless the budget cannot be lowered without one; then a minimal, test-only seam, stated.

## Acceptance
- [ ] The reject-everything prefilter test fails the equality (asserted difference) and passes on the real prefilter.
- [ ] The budget test shows `unmatched` on and `unknown` off for a ruled-out step.
- [ ] `tests/test_graph_prefilter_equality.py` and the graph step tests pass in WSL; runtime added < 20 s.

## Files
- tests/test_graph_prefilter_equality.py, its fixtures

## Out of scope
The prefilter algorithm itself.

## Decisions
- Run the decision-citation gate and cite whatever it names.
