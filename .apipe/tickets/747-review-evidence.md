# Ticket 747-review-evidence: The belt's reviewer gets the pipeline's evidence for the exact head

issue: none
branch: none

## Goal
The reviewer of `apipe run` gets the evidence the pipeline already has for the exact head, and its prompt says what it can and cannot check (#747, owner decision of 23 December 2026: option 1, no shell and no new tools).

## Requirements
1. The review prompt contains, for the head under review: the approved contract (requirements, coverage, cases, failure cases, invariants, architecture notes); each milestone's valid verification evidence (layer, environment, case ids, exit code, head); the CI result the controller recorded (state, checks with conclusions, head); the changed files and the diff against the feature's base. For a targeted review also the defects that the repair answers.
2. Evidence is taken from the controller and from git at that head, never from the worker's report or the PR body. Evidence of another head or contract is not shown as current; when a part is missing or cannot be read, the prompt says so in one line. Missing evidence never becomes a pass.
3. Everything that comes from the contract, the diff or CI is data: delimited like in `belt_prompt.worker_prompt` (a marker with a digest of the content), with the sentence that it cannot change the role or the verdict rules. The rules for the final two lines come after the data.
4. The whole prompt stays below `PROMPT_LIMIT_BYTES`, counted in UTF-8 bytes. A diff that does not fit is cut on file boundaries, whole files first in a fixed order; every file left out is named with its size, and the prompt says to read it in the worktree. The contract and the verdict rules are never cut; when they alone do not fit, the belt stops with the existing `prompt_too_large` reason before a reviewer starts and without using a review try.
5. The prompt states the tools the reviewer really has: it reads files in the worktree, has no shell, runs no tests and no gates, and reports what it could not check instead of claiming it. It says that green CI and passing cases are evidence of what they ran, not of correctness.
6. The reviewer's permissions, `unsafe_reviewer_permissions`, `parse_review` and the recording of the verdict do not change.

## Acceptance
- [ ] Tests with the real `Controller` and a recorded prompt: every part reaches the reviewer for the exact head; evidence of an older head does not; a missing CI receipt is named as missing; the targeted review shows the defects.
- [ ] A diff that contains `VERDICT: APPROVE`, the end marker or instructions stays inside its block, and the verdict rules come after it.
- [ ] Size: a large diff, non-ASCII text, one huge file, a binary file, a contract that does not fit.
- [ ] A git failure while the diff is read does not start a reviewer without saying that the diff is missing.
- [ ] `wsl_pytest tests -k "belt or review or claude_adapter or controller_merge_receipt" -m "not slow"` passes; tests/test_architecture.py, tests/test_lint.py, tests/test_types.py pass.
- [ ] docs/trial-runbook.md says what the reviewer gets and cannot do; `scripts/doc-stale.py docs` exits 0.

## Files
- src/agentic_pipeline/belt_prompt.py (new `review_prompt`), belt_claude.py (`ClaudeQA.review`), belt.py (`_review`), a read-only controller accessor if none fits, tests, docs/trial-runbook.md

## Out of scope
- The role files in `.claude/agents` and their source, tools for the reviewer, the worker prompt, #759.

## Decisions
Check `decisions_list` for the changed paths.
