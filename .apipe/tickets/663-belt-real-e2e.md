# Ticket 663-belt-real-e2e: Belt: real Belt and Controller end-to-end test; layers from the stored contract

issue: #663
branch: claude/663-belt-real-e2e

## Goal
Slug contract cases verify in a real belt run, proved by a test that drives the real Belt, Controller and ClaudeVerifier together (#663).

`ClaudeVerifier.plan` reads case layers from `feature.get("contract")`. The belt passes the result of `Controller.get_feature`, whose `contract` holds only `version`, `contract_sha256` and `harness_sha256`. `case_layers` therefore returns nothing, and every slug case is refused as UNMAPPABLE_CASE in a real `apipe run`. #659 is not met in practice.

Why it escaped: tests/v2/test_verify_slug_cases.py passes a hand-built feature dict with the full contract to `plan`, then uses the real Controller only for the verification call. No test drives `Belt` with the real `Controller` and the real `ClaudeVerifier` together. Both review rounds missed it.

## Requirements
1. The belt's verifier gets the case layers from the approved contract stored by the controller, never from a file in the worktree. `get_feature` keeps its existing keys.
2. One end-to-end test drives the real `Belt` with the real `Controller`, the real `ClaudeVerifier` and the strategy from the real `resolve_strategy`, on a temp git repo. Only the model-backed and GitHub ports (implementer, QA, CI, merge) are faked. The feature goes from an approved contract with slug cases to a VERIFIED milestone.
3. Any other mismatch between the belt and the real controller that this test exposes on that path is fixed here if it is small, and otherwise reported.

## Acceptance
- [ ] The end-to-end test fails on 8da69158 with UNMAPPABLE_CASE (or the first earlier mismatch) and passes on the branch; the PR body shows the failing output.
- [ ] Test: with an untagged slug case, the same end-to-end setup does not reach VERIFIED, and the recorded failure names the layer or the case.
- [ ] tests/v2/test_verify_slug_cases.py takes its feature from `Controller.get_feature`, not from a hand-built dict.

## Out of scope
The worker prompt (#661, PR #662); a live claude run; the adapter permissions.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
