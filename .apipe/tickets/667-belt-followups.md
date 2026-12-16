# Ticket 667-belt-followups: Belt stops on refused final QA, names empty invariant layers, slims snapshots

issue: #667
branch: claude/667-belt-followups

## Goal
Three belt follow-ups from the #665 review (#667): a refused final QA request stops the belt at once with the controller's reason; an invariant layer that selects no test is refused naming the layer and invariant; journal snapshots and receipts stop carrying the whole coverage and invariants lists.

## Requirements
1. Final QA refusal: where the belt calls `request_final_qa` (src/agentic_pipeline/belt.py), a `ControllerError` refusal stops the run (exit 1, the stop path) with the controller's code and message, instead of retrying under a new idempotency key until the step cap's "no progress". Retryable infra-wait categories (if the controller marks the error retryable/INFRA_WAIT) keep waiting as today; state which codes stop.
2. Empty invariant layer: an invariant layer check (`pytest -m <layer>`, `invariant_layer_argv` in testing_contracts.py) that exits 5 (no tests collected) is reported as a failure whose output names the layer and the invariant id(s) that demand it ("invariant INV-x demands layer <layer> but no test is marked <layer>"), classified so the belt stops rather than retries a worker for it (spec/oracle side, not product). Find where verification results are built (`_controller_base.py` run_independent_milestone_verification / the verification runner) and add it there with the least code.
3. Journal snapshots: `_serialize_feature` (controller) puts the full `coverage` and `invariants` lists in every journal snapshot/receipt. Keep them in `get_feature` (the belt reads its layers from there) but leave them out of journal snapshots and receipts (store a count or hash instead). Update the tests that compare `get_feature` with the receipt state to compare without those keys.

## Acceptance
- [ ] Test through the real `Belt` with fakes: a refused final QA request stops after one attempt, and the stop shows the controller's code.
- [ ] Test: an invariant whose layer has no marked test fails verification with the layer and invariant named, and the belt does not dispatch another worker for it.
- [ ] Test: a journal snapshot written after approval does not contain the coverage rows or invariants, and `get_feature` (and the belt's strategy) still has them.
- [ ] Controller and belt test files pass in WSL via wsl_pytest (`-k "belt or controller or journal"`).

## Files
- src/agentic_pipeline/belt.py
- src/agentic_pipeline/_controller_base.py / _controller_features.py / controller.py (only what the requirements need)
- src/agentic_pipeline/testing_contracts.py (only if the invariant failure text is built there)
- tests

## Out of scope
Orphan worker / reboot handling (#686, in parallel: do not edit belt_claude.py or claude_adapter.py). Multi-milestone re-verification (#669).

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
