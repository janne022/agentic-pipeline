# Ticket 469-acceptance-ticks: A ready PR with open acceptance items fails pr-checklist (#469)

issue: none
branch: none

## Goal
Issue #469, second rule: a ready PR with unticked acceptance items fails `pr-checklist`, so a PR cannot merge while its own acceptance list is open.

## Requirements
1. Read issue #469 and the current `pr-checklist` gate (src/agentic_pipeline and its vendored copy under .apipe/pipeline), its tests, the PR template and what docs say about acceptance boxes.
2. A ready (non-draft) PR whose `## Acceptance` section has an unticked `- [ ]` item (also `*`, `+`, numbered and indented items) fails, and the message lists the unticked items, shortened. A draft PR gets a note, not a failure.
3. Boxes in other sections, in fenced code and in HTML comments do not count. An acceptance section without checkboxes behaves as today. Everything the gate checks today stays.
4. An item that cannot be ticked in this PR must be moved out of Acceptance. Offer no bypass marker.
5. If the gate cannot see the draft state in some context, say what it does there. It must not pass silently in the `pull_request` context.
6. Editing a PR body must re-run the check: look at the workflow's `pull_request` types. If `edited` or `ready_for_review` is missing, change it through the ci-template generator and regenerate; never edit the workflow by hand. Do not touch the `gates:` block of .apipe/pipeline.yaml.
7. Regenerate the vendored gate copies the way tests/test_init.py expects. Update the PR template and the docs that describe the gate.
8. Tests first.

## Acceptance
- [ ] Test: a ready PR with an unticked item fails and names it; the same PR as a draft passes with a note; all ticked passes.
- [ ] Test: requirement 3's exceptions.
- [ ] Test: the generated workflow re-runs the gate on `edited` and `ready_for_review`.
- [ ] `wsl_pytest tests -k "checklist or init or citemplate or ci_template" -m "not slow"` passes (state counts), and tests/test_architecture.py passes.

## Files
- src/agentic_pipeline
- .apipe/pipeline
- .github/workflows/pipeline.yml (generated only)
- docs, the PR template
- tests

## Out of scope
- The label rule of #469 (needs a workflow with write permission).
- AGENTS.md and the role files.

## Decisions
- Run the decision-citation gate and cite what it names.
