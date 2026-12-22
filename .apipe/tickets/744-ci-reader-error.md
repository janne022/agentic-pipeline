# Ticket 744-ci-reader-error: A broken CI reader stops the run instead of looking like pending CI (#744)

issue: none
branch: none

## Goal
Issue #744: a CI reader that cannot work (old `gh` without `--slurp`) must not look like pending CI. `apipe run` refuses to start with an unsuitable `gh`, and a persistent CI read error stops the run with its diagnostic instead of waiting for hours.

## Requirements
1. Check first that none of this is already on origin/main. If a part is, say so and do only the rest.
2. gh check: in `_run_supervised` (src/agentic_pipeline/belt.py), before `release_stranded_worker_holds` and before any worker can start, check that `gh` exists and that `gh api --help` lists `--slurp` (used in mergeauth.py and mergereview.py). Otherwise raise `BeltConfigError("gh_unsuitable", ...)` (exit 2) naming the found version, the missing option and what to do. Test the capability, not a version number. Put the check in a small injectable function so tests need no real `gh`. A repo that replaces the CI port must not be blocked by it if the code can tell; if it cannot, say so in the report.
3. src/agentic_pipeline/ci_verdict.py: keep the public receipt states (passed, failed, pending, auth_error, transient_error; decision `deterministic-ci-waits`). Do not add a state. Add a receipt field, default false, that is true when the state is `pending` only because `_classify` did not recognise an error. Real pending CI, a changed head/base, a closed PR and an empty policy stay false. Check every reader of receipts (ci_snapshot.py, ci_wait.py, portable_ci.py, controller) and keep their behaviour unchanged. If a reader checks exact keys, handle that and test it.
4. src/agentic_pipeline/_controller_ci.py `observe_ci`: pass the redacted diagnostic and the new field through in the `no_admissible_receipt` result. Never record or admit such a receipt.
5. `Belt._ci`: after 3 consecutive observations that are unrecognised errors or `auth_error`, stop with `owner_decision`, with the diagnostic in the message and structured details. Any other observation resets the count. `transient_error` and real pending keep waiting as today. When the wait runs out, the waiting message includes the last diagnostic if there is one.
6. The diagnostic shown must be the already redacted text. Never print raw stderr or a token.
7. docs/trial-runbook.md: state that `gh api --slurp` is required, that Ubuntu 26.04's packaged gh 2.46.0 lacks it, and that the official release has it.
8. Tests first, through the real belt and controller path the existing CI wait tests use. Confirm the new tests fail on unchanged code.

## Acceptance
- [ ] Test: a fake `gh` without `--slurp` makes `apipe run` exit 2 with `gh_unsuitable`; no worker is started and no hold is released.
- [ ] Test: a missing `gh` does the same.
- [ ] Test: the real `ci_verdict.verdict` with an "unknown flag: --slurp" error gives state pending with the new field true; ordinary pending gives false.
- [ ] Test: three such observations in a row stop the belt with the diagnostic, far below `max_ci_polls`; no QA is requested.
- [ ] Test: two errors followed by passed CI go on to QA; transient errors and real pending wait as before.
- [ ] Test: a token-shaped string in the error does not reach the belt's output.
- [ ] `wsl_pytest tests -k "belt or ci_verdict or ci_wait or ci_snapshot or portable_ci or controller_ci" -m "not slow"` passes (state counts), and tests/test_architecture.py passes.

## Files
- src/agentic_pipeline/belt.py
- src/agentic_pipeline/ci_verdict.py
- src/agentic_pipeline/_controller_ci.py
- docs/trial-runbook.md
- tests

## Out of scope
- `parse_review` in src/agentic_pipeline/belt_claude.py (PR #743 changes it).
- Rewriting `gh api --paginate --slurp` to work on old versions.
- #742.

## Decisions
- `deterministic-ci-waits`: the receipt states stay as decided; unreadable evidence still never passes.
- `user-extensions`: the loader and the ports keep working as declared.
