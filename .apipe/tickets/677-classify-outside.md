# Ticket 677-classify-outside: Belt: stop at once on a failure outside the milestone or an unchanged retry

issue: #677
branch: claude/677-classify-outside

## Goal
The belt does not spend worker retries on a failure that no worker change can fix. A failing check outside the milestone's cases, or the same failure on the same head, stops the run at once with a reason that names the check (#677).

Live run 2 (feature issue-651-run2): attempt 1 pushed head 63187fe4 and opened PR #675. Independent verification then failed in the `security` layer on `DB_CASE`, a case that is in none of M1's cases or invariants (root cause #676). `failure_handoff.classify` (`failure_handoff.py:86-96`) returned `product`, because nothing set `oracle_invalid` or `infrastructure_error`. `product` is the only class that consumes the budget (`_BUDGET_CLASSES`, and `failure_policy.py:111-155`). Attempts 2 and 3 were dispatched on the same head with the same failing id, and both workers changed nothing. The stop said `budget_exhausted ... (product)`, "raise the retry budget or change the approach", which is the wrong advice.

## Requirements
1. Where the belt builds `FailureEvidence` after a failed verification, compare the failing ids with the milestone's case ids and the ids of the invariants that cover it. If every failing id lies outside that set, mark the evidence `oracle_invalid`, so it is classified `oracle`. An oracle failure stops the run at once (exit 1, the stop path), with a reason that names the failing check ids, the layer and the environment, and says the check is not part of the milestone. A real product failure in that case (any failing id inside the set) keeps today's behaviour.
2. If an attempt fails with the same head SHA and the same set of failing ids as the previous attempt of that milestone, do not dispatch another worker. Stop with a named reason ("no change since attempt N: same head, same failing checks").
3. The `budget_exhausted` stop also names the failing layer and the check ids.
4. Check how `failure_policy` records these decisions, and keep the journal and `failure_attempts` rows consistent: no budget consumed for `oracle`.

## Acceptance
- [ ] Test through the real belt and failure policy, not a hand-built evidence object: the run-2 shape (a failing id outside the milestone's cases) stops after attempt 1 with the oracle reason naming the check and layer, and dispatches only one worker.
- [ ] Test: a contract case that fails on attempt 1 and is fixed on attempt 2 still retries and succeeds within the budget.
- [ ] Test: a contract case failing twice on the same head with the same ids stops with the "no change" reason, not after the full budget.
- [ ] Test: the `budget_exhausted` message names the layer and the check ids.
- [ ] Existing belt tests (tests/v2/test_belt_*.py, tests/test_belt_*.py) pass.

## Out of scope
Which layers and cases verification runs (#676, done in parallel: do not edit `testing_contracts.py`, `_controller_base.py` or `_controller_features.py`); the contract hash (#674).

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
