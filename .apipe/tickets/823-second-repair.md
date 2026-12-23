# Ticket 823-second-repair: Up to two repairs per contract

issue: none
branch: none

## Goal
The pipeline may make up to two repairs per contract, so a targeted review that finds defects after the first repair starts a second one (#823, option A, approved by the owner on 23 December 2026 in a comment on the issue).

## Requirements
1. One named constant for the bound (2 repairs per feature and contract), used by the controller and the belt. A third repair is refused with the present code and stop.
2. A second repair starts only when the first was recorded with `REPAIR_RECORDED` and its targeted review found defects on the repaired head. The defects given to the worker are those of that latest review.
3. Every repair goes the whole way: repair lease, pushed new commit, `record_repair`, verification, CI, targeted review on the exact head. No step is skipped or reused from an earlier head.
4. Signed mode: a stored signature never approves again. Today the single repair is part of what makes a stored targeted signature useless. With two repairs, check at least: a targeted approval of head T, a new commit, a further full review with defects, a second repair that ends on T again; and a failed targeted signature recorded twice. Refuse a further targeted verdict for a head that already has a verdict of this feature, with a reason and a way out, as `_require_unreviewed_head` does for full reviews.
5. The two further full reviews of #763 do not add repairs: the bound counts all repairs of the contract.
6. A feature stopped today continues: feature QA_DEFECTS, qa_state DEFECTS_FOUND, one `REPAIR_RECORDED`, then `TARGETED_VERIFICATION_FAILED` on the current head, counters substantive_qa_reviews 1, source_repair_rounds 1, targeted_qa_verifications 0; the belt's state file has `targeted_defects` and a finished `repair` record of the earlier head. Check that the defects can be read from the journal or, for such an older record, from the state file; never start a repair without them.
7. Counters, budget texts, the board and widget, `check_quota_ceilings` and the retry budget stay consistent. No other bound changes.
8. ADR-06 gets a dated amendment below its original text and the first amendment: owner-approved, up to two repairs per contract, evidence one live feature (#651, run 4), no measured escaped-defect history. The ticket is not the approval; cite the owner's comment on #823.

## Acceptance
- [ ] First failing, with the real `Controller`: defects, repair 1, targeted defects, repair 2, targeted approval, mergeable; and a third repair refused after targeted defects again.
- [ ] `apipe run` end to end (tests/v2/test_belt_repair.py, and one with child processes): two repairs without help; a stop after the second; a restart in each phase of the second repair.
- [ ] A feature in the state of requirement 6, written by main's code, continues with `apipe run`.
- [ ] The signature cases of requirement 4 with real `ssh-keygen` where the existing tests use it.
- [ ] Every text that says "one repair" is found and corrected or, in records of the past, left with a reason (docs, belt messages, role texts, skills).
- [ ] The whole `unit` selection passes; `scripts/doc-stale.py docs` exits 0.

## Files
- src/agentic_pipeline/_controller_dispatch.py (the repair eligibility at 80-97), _controller_release.py (`record_repair` about 699, targeted verification about 885-937), belt.py (`_repair` about 960), _controller_features.py (94), local_board.py if needed, tests, docs/pipeline-v2/decisions.md, docs/portable-lifecycle-contract.md, docs/trial-runbook.md

## Out of scope
- The number of full reviews, CI fixes and retries; the reviewer's prompt (#816); PR #743.

## Decisions
ADR-06 with its amendments. Check `decisions_list` for the changed paths.
