# Ticket 745-review-excerpt: A long review keeps its verdict (#745)

issue: none
branch: none

## Goal
Issue #745: the belt's reviewer output is cut to its first 2000 characters, so the VERDICT/HEAD lines at the end are lost and a long approval can never be accepted.

## Requirements
1. Read issue #745, then `_bounded`, `MAX_EXCERPT_CHARS`, `_result_text`, `observe` and `build_receipt` in src/agentic_pipeline/claude_adapter.py, and `ClaudeQA.review` in src/agentic_pipeline/belt_claude.py. Find every user of `output_excerpt`.
2. The belt's reviewer path gets the complete final result text, up to a stated, tested limit (suggested 64 KiB). Keep `output_excerpt` bounded for its other users, or explain in the PR why one field is enough. Persisted run records stay bounded.
3. Fail closed: a report over the limit is not approved and its defect says it was too long. Never parse a cut report as if it were complete, not even its tail.
4. Keep the redaction and receipt integrity checks. If receipts are hashed or validated by exact keys, extend them consistently, including reading records written by the old version.
5. The recorded `review_content` and defect excerpt must hold the reviewer's findings, so that a repair worker can use them. State the new limits.
6. Check whether the other adapters (codex, opencode) cut in the same way on a reviewer path. Report it; do not change them.
7. Tests first, through the real ClaudeAdapter with a fake transport and the real ClaudeQA. Confirm they fail on unchanged code.

## Acceptance
- [ ] Test: a 3500-character report ending in a matching APPROVE is approved.
- [ ] Test: a 3500-character report ending in REQUEST_CHANGES gives the `requested changes` defect with its findings in the recorded content.
- [ ] Test: a report over the limit is refused with a defect that names the limit.
- [ ] Test: an old run record without the new data does not crash and does not approve.
- [ ] `wsl_pytest tests -k "belt or claude_adapter" -m "not slow"` passes (state counts), and tests/test_architecture.py passes.

## Files
- src/agentic_pipeline/claude_adapter.py
- src/agentic_pipeline/belt_claude.py
- tests

## Out of scope
- `parse_review` and the fence helpers (PR #743 changes them).
- src/agentic_pipeline/belt.py.

## Decisions
- Run the decision-citation gate and cite what it names.
