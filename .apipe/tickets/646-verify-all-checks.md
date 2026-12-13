# Ticket 646-verify-all-checks: Belt verifier: run every strategy check

issue: #646
branch: claude/646-verify-all-checks

## Goal
The belt verifies every strategy check of a milestone, not only the first (#646).

Context: `ClaudeVerifier.plan` (src/agentic_pipeline/belt_claude.py) returns only `strategy["checks"][0]`. `resolve_strategy` (testing_contracts.py:406-412) makes one check per layer, sorted by name, so a milestone with several layers is verified on one layer only. The belt calls `verifier.plan` once per VERIFYING and passes the kwargs to `Controller.run_independent_milestone_verification` (belt.py:438-464), and a single passing call may move the milestone to VERIFIED.

## Requirements
1. Every strategy check runs, and the milestone is VERIFIED only when all of them pass. Either the port returns a list of plans that the belt runs in order, or the controller refuses VERIFIED until each strategy layer has passing evidence. Choose one and say why.
2. If any check fails, the failure is filed with that layer's failing ids.

## Acceptance
- [ ] A test with a two-layer milestone where layer 2 fails: the milestone does not reach VERIFIED, and a failed attempt is recorded.
- [ ] A test where all layers pass: VERIFIED.
- [ ] `test_verifier_plan_uses_the_first_check…` is replaced.

## Out of scope
#647, #648 and #651 (separate PRs); the live run (#470); Windows verification support.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
