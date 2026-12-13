# Ticket 659-slug-cases: Verification: bind slug contract cases to tests per declared layer

issue: #659
branch: claude/659-slug-cases

## Goal
A contract written as documented, with slug case ids, can pass belt verification (#659). After #658, verification maps only `dotted.module::test` ids to pytest nodes and refuses slugs such as `note-is-saved-and-read-back` (the form used in tests/v2/fixtures/spec_lint_clean.json and docs/writing-requirements.md, with `coverage[].layer` per case). Only the unit check runs the milestone cases.

## Requirements
1. Bind each slug case to tests with a marker: `@pytest.mark.case("note-is-saved-and-read-back")` on the test or tests that prove it. A small pytest plugin shipped in the package, `agentic_pipeline.pytest_cases` (loaded with `-p`), selects tests by `--case <slug>` (repeatable). It fails the run, with a distinct exit code and a message naming the case, if any requested case matches no collected test. It registers the marker, so `--strict-markers` repos work.
2. Verification runs each case in the check of the layer its `coverage` entry declares. A case with no coverage layer, or a layer with no check in the strategy, refuses with a reason naming it. `dotted.module::test` ids keep working as in #658.
3. Run pytest as `sys.executable -m pytest`, not `uv run pytest`, so it does not depend on uv under `scrub_verifier_env`. If that is wrong for target repos, explain why in the PR and keep uv.
4. Document the marker convention in docs/writing-requirements.md and docs/trial-runbook.md, saying how to tag a test for a case. `spec lint` gives advice, not a block, when a milestone case has no tagged test in the repo (best effort: grep for the marker).

## Acceptance
- [ ] Test: a slug-case milestone with tagged tests verifies through the real Controller, and the submitted ids equal the milestone ids.
- [ ] Test: a slug case with no tagged test fails verification with a message naming it; it never passes.
- [ ] Test: an integration-layer case runs in the integration check.
- [ ] Test: the plugin's exit code and message when a requested case matches nothing.
- [ ] The docs describe the convention; test_trial_runbook passes.

## Out of scope
Non-Python test runners (record as a follow-up); the live run itself.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
