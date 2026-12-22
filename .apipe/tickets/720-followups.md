# Ticket 720-followups: Feature registry text and a validator test for init's new proposals

issue: #335
branch: claude/720-followups

## Goal
Close the two follow-ups from the review of PR #720: the feature registry still says `init` never proposes `contract_orphans` / `doc_claims`, and no test runs a proposed manifest through the real validator.

## Requirements
1. src/agentic_pipeline/features.py (around lines 113 and 116): update the `gate:contract-orphans` and `gate:doc-claims` entries so their reason/known_gap text matches what `init` now does (proposed when a contract file / a decisions register exists). Remove `known_gap='#335'` for them only if nothing else about their reach is still missing; otherwise narrow the text. If a test pins this text, update it.
2. tests/test_init.py: add one test that builds the proposed manifest on a fixture with a decisions register and an openapi file, writes it to a tmp repo, and runs the real manifest validator (`load_validate` or whatever `apipe` uses to validate `.apipe/pipeline.yaml`); it must pass with both gates present.
3. If `features.py` has a vendored copy under .apipe/pipeline/, regenerate it (tests/test_init.py -k Vendor must pass; revert CRLF-only churn).

## Acceptance
- [ ] The validator test passes.
- [ ] `wsl_pytest tests -k "init or features or Vendor"` passes (state counts).

## Files
- src/agentic_pipeline/features.py
- tests/test_init.py

## Out of scope
Other #335 items.

## Decisions
- Run the decision-citation gate and cite what it names.
