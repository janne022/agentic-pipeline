# Ticket 384-repair-claims: The controller checks what a repair changed

issue: #384
branch: claude/384-repair-claims

## Goal
`record_repair` checks what a repair really changed (#384, item 158.1.2). Today `repair_diff` and `affected_paths` are claims: any nonempty text passes, so a repair can name one file and change others, and the journal records the claim.

## Requirements
1. In the feature's canonical worktree, the controller reads the change between `old_head_sha` and `new_head_sha` itself, with the same safe way of calling git as the other controller checks (no shell, `--no-ext-diff`, `--no-textconv`, `--no-renames`, NUL-separated names).
2. Refuse, each with its own error code in the style of the neighbours (category `ACCEPTANCE_GAP`, not retryable):
   a. one of the commits does not exist in the repository, or git fails for another reason;
   b. `new_head_sha` is not a descendant of `old_head_sha`;
   c. the change is empty;
   d. `affected_paths` is not exactly the set of changed paths. The error names the undeclared and the unchanged paths, bounded in number. Paths are compared as repo-relative POSIX paths; duplicates, `./`, backslashes and absolute paths in the claim are refused, not normalised silently.
3. `repair_diff` stays a required text. Decide how it is bound to the real change and state it: either it must equal the real diff in a form that a worker can produce with one documented command, or it is a description and the controller records the sha256 of the real diff itself. Prefer the second if existing callers, the runbook and the Cucumber steps pass descriptions.
4. The journal event and the result hold the real paths and the sha256 of the real diff. Existing fields keep their names. The read side (`docs/review-findings.md`, reports) keeps working with older events.
5. The check runs before any state change, after the existing eligibility checks, so that the errors of today keep their precedence. An idempotent replay returns the cached result as today, also if the worktree has moved on.
6. Protected files: if a repair changes a protected test file, the existing weakening check must still see it later. Find out where that is checked after a repair; if nothing checks it, report it and do not add it here.
7. Callers: the CLI, `native_adapter.py`, the Cucumber steps, the runbooks and all tests use real commits. Do not add a switch that turns the check off, and no fallback for a missing repository.

## Acceptance
- [ ] Failing first: a repair that declares one of two changed files is refused, and the feature row, journal, evidence and milestones are unchanged (test).
- [ ] A test for each refusal of requirement 2, for a rename, a deletion, a non-ASCII path, a path with a space and a binary file.
- [ ] A replay with the same key after the worktree has moved on returns the cached result (test).
- [ ] `tests/v2/test_p3_controller.py`, `tests/test_stale_ci_head.py`, `tests/test_structured_qa_findings.py`, `tests/test_worktree_quarantine.py`, `tests/test_feature_dependencies.py`, `tests/test_controller_split_invariants.py` and the other controller tests pass in WSL.
- [ ] The e2e job passes in CI (the Cucumber steps use `record_repair`).

## Files
- src/agentic_pipeline/_controller_release.py, _controller_base.py (only for a shared git helper), controller.py help text, native_adapter.py, features/support/steps.ts, docs/pipeline-v2/operator-runbook.md, docs/trial-runbook.md, docs/review-findings.md, tests

## Out of scope
The repair budget (158.1.1), `record_review_verdict(defects=...)`, changes to `.feature` files (protected). The PR says "Part of #384" and names the item.

## Decisions
- Run the decision-citation gate and cite whatever it names; read the accepted decisions on the controller first.
