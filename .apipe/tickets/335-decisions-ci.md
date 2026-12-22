# Ticket 335-decisions-ci: Generated CI checks the decision records (#335)

issue: none
branch: none

## Goal
Issue #335 item 6: generated CI checks the decision records, so an invalid record or a stale `.apipe/decisions.json` fails a pull request.

## Requirements
1. Read the item, src/agentic_pipeline/citemplate.py and what `apipe decisions check` and `decisions index` do today (exit codes, stale index, no records).
2. The generated workflow runs the check when the repository has decision records, in an existing suitable job if one fits, else in a small one. A repository without records gets no step and no failure.
3. It must work in a target repository the way the other steps do (vendored gates or the installed package). If the command is not available there, solve it like the existing steps or stop and report. No new network download beyond what the workflow already does.
4. Do not touch the `gates:` block of .apipe/pipeline.yaml, required checks or workflow permissions.
5. Regenerate this repository's workflow with `PYTHONUTF8=1 uv run apipe ci-template --repo .`; never edit it by hand. If the check fails on main's own records, fix the index with the tool, not by hand.
6. Tests first.

## Acceptance
- [ ] Test: with records the template has the step; without records it does not.
- [ ] Test: the command the step runs fails on a stale index and on an invalid record, and passes on this repository.
- [ ] The checked-in workflow equals the generator's output (existing test).
- [ ] `wsl_pytest tests -k "citemplate or ci_template or decisions" -m "not slow"` passes (state counts), and tests/test_architecture.py passes.

## Files
- src/agentic_pipeline/citemplate.py
- .github/workflows/pipeline.yml (generated only)
- docs
- tests

## Out of scope
- #483 (doc-stale as a gate) and #469 (acceptance ticks, another worker).

## Decisions
- Run the decision-citation gate and cite what it names.
