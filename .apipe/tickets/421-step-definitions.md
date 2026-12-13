# Ticket 421-step-definitions: Graph links scenarios to step definitions and code

issue: #421
branch: claude/421-step-definitions

## Goal
Second part of #421 (requirement 2): the graph links each scenario to the step definitions that match its steps, and each step definition to the code it calls. `feature-map` then shows the code of a feature. Steps without a match, or with more than one, are reported and never guessed.

## Requirements
1. Step definitions become nodes of a new type (for example `step`), with file, span, keyword and the pattern as written. Sources: TypeScript/JavaScript files that import `Given`, `When`, `Then` (or `defineStep`) from `@cucumber/cucumber`, and Python files that import `given`, `when`, `then`, `step` from `pytest_bdd` or `behave`. The import decides, not the bare name; import aliases work. They come from the existing extractor pass over the file (tree-sitter); no second parser.
2. Patterns that are understood: plain text; Cucumber expressions with `{string}`, `{int}`, `{float}`, `{word}`, `{}`, optional text `(s)` and alternation `a/b`; `parsers.parse` and `parsers.cfparse` with the same simple fields; regular expressions (`/.../`, `parsers.re`, `re.compile`). Anything else (a computed pattern, a custom parameter type, a flag or syntax that Python's `re` reads differently) is kept on the node as not evaluated, with the reason.
3. A pattern from the repository must not be able to hang the build. Evaluate a regular expression only if it has no nested or overlapping unbounded repetition by an explicit, simple and strict check, and limit the length of pattern and step text. All others are "not evaluated". A test runs known slow patterns and checks the time.
4. Matching follows Cucumber: the keyword does not matter in Cucumber and behave's `step`, and it does for pytest-bdd and behave's `given/when/then` (`And` and `But` take the keyword before them). Background steps belong to every scenario of the feature or rule. A scenario outline is matched per example row with its values filled in, with a limit on rows. A `.feature` file is matched only with the languages of step definitions that exist in the repo.
5. Edges: one edge per scenario and step definition (choose a type name that fits the existing ones), with the step lines in its props, `resolved: syntactic`, and a confidence below an exact match if the pattern has placeholders. A step that matches several definitions gives no edge; it is stored as ambiguous with the candidates. A step that matches none is stored as unmatched. A step is "unknown", not unmatched, if a definition that was not evaluated could match it.
6. A step definition links to the code it calls in the same way and with the same limits as a test function: `TESTED_BY` from the code to the step definition, through the import binding logic of `tested_by.py`. Calls belong to the innermost definition that holds them, also when the callback is an arrow or an anonymous function.
7. Queries: `feature-map` returns per scenario the step definitions, the unmatched, ambiguous and unknown steps, and the linked code, inside the existing byte bound and cut on whole rows. The statement that code is not linked yet is replaced by a true one (what is linked, and the static trace caveat). `tests SYMBOL` shows the step definitions and their scenarios.
8. Other results stay the same: `impact`, `orphans`, `references`, `imports`, the graph view and the advise counts give the same output with and without step definitions, except where this ticket says otherwise. Look at how `TESTED_BY` was kept out of them.
9. Incremental builds give the same store as a full build after changes to a feature file, a step file, the called code, and after deletion of each. Both backends.
10. The follow-ups from #561: the last re-export of a name in one `__init__.py` wins; a test fails if `inbound_references` stops leaving out `TESTED_BY`; the README says that code reached only through a helper gets no edge.
11. README and the registered docs describe the node, the edge, the queries and what is not linked.

## Acceptance
- [ ] A step definition matched by two scenarios links to both; an unmatched and an ambiguous step are listed in `feature-map` (tests for cucumber-js and pytest-bdd fixtures).
- [ ] A function called by a step definition is in the `feature-map` result of the scenario's feature (test).
- [ ] Tests for each pattern form, keyword rule, background, rule, outline, data table and doc string (their lines are not steps), alias import, and a function named `given` that is not from a BDD package.
- [ ] Slow patterns do not slow the build (test with a time limit that is far above normal).
- [ ] Incremental against full builds over a seeded series of edits, both backends (test).
- [ ] On this repository the PR reports the numbers: scenarios, step definitions, matched, unmatched, ambiguous and unknown steps, and build time before and after.

## Files
- src/agentic_pipeline/repo_graph/ (a new module for matching; extract.py, store.py, service.py, featuremap.py, tested_by.py), README, docs, tests/test_graph_steps.py (new, small temp repos that work with `--noconftest`)

## Out of scope
MCP tools, `case_ids`, Reqnroll and other languages, running Cucumber, custom parameter types. The PR says "Part of #421".

## Decisions
- Run the decision-citation gate and cite whatever it names; read the accepted decisions on the graph first.
