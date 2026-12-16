# Ticket 684-no-progress-stop: Belt stops on repeated no-change failures and usage limits

issue: #684
branch: claude/684-no-progress-stop

## Goal
The belt never loops on a worker that makes no progress: a repeated no-change failure that consumes no budget stops the run, and a harness usage limit stops it at once (#684).

Live run 3: every worker ended without a change. `Belt._file_failure` (`src/agentic_pipeline/belt.py:423-445`) recorded each via `record_failed_attempt`; the controller classified them `infrastructure`, decision `retry`, `consumed_budget 0`. The belt's state kept 25 identical `failure_sigs` entries (same head `38eede0f`, ids `[]`) and dispatched again every ~33 s until the 26th worker's stream ended with `api_error_status: 429`, `api_error: "usage_limit_reached"`, result "You've hit your 5-hour limit · resets 8:30pm (Europe/Stockholm)". The #677 no-change stop (`_retry_gate`, `failure_sigs`) applies to product failures only.

## Requirements
1. In the retry gate: when an attempt that consumed no budget (infrastructure, or any class with `consumed_budget` false except the oracle stop that already stops) has the same head SHA and the same failing-id set as the previous recorded attempt of that milestone, stop instead of retrying. At most one free identical retry: the second identical no-budget failure stops. Use an existing stop reason that fits (`budget_exhausted` if nothing better exists in the stop-reason set; check `belt.py` and the docs for the allowed reasons, and add `no_progress` only if the reason set is open to it and tests/docs are updated). Message: "worker made no change since attempt N (same head <sha8>, same failing checks)", plus the last worker output excerpt (first 300 chars). `needed:` text says to read the worker output, not to raise the budget.
2. Usage limit: where the Claude adapter turns the stream's final `result` event into an observation (`claude_adapter.py` / `belt_claude.py`, find it), detect `api_error_status == 429` or `api_error` in {`usage_limit_reached`, `rate_limit_error`} and surface it (for example `observation["harness_limit"] = <result text>`). The belt stops at once on it: no failure attempt that would re-dispatch, no second `implementer.start`, reason names the limit and includes the result text (reset time). Pick the stop reason the same way as in 1.
3. Keep the journal and `failure_attempts` rows consistent with what is recorded today for the first attempt.

## Acceptance
- [ ] Test through the real `Belt` with the existing fake harness/controller fixtures (see tests/test_belt_run.py, tests/v2/test_belt_classify_outside.py): a worker that completes with no change (infrastructure classification) twice at the same head stops after the second attempt with the "no change since attempt" message; exactly two `implementer.start` calls.
- [ ] Test: a no-change infrastructure failure followed by a different head (or different ids) still retries.
- [ ] Test: a worker observation built from a stream whose final result is the run-3 429 `usage_limit_reached` event stops the run at once naming the limit; one `implementer.start` only. Use the real stream-parsing function on a recorded result line, not a hand-built observation.
- [ ] Existing belt tests (tests/test_belt_*.py, tests/v2/test_belt_*.py) pass in WSL via wsl_pytest.

## Files
- src/agentic_pipeline/belt.py
- src/agentic_pipeline/claude_adapter.py or belt_claude.py (only the observation of the final result)
- tests for the belt

## Out of scope
The guard fence (#683, done in parallel: do not edit `guard_hook.py`, nor `ClaudeAdapter.command`). Cost/token ceilings (#670). Worktree holds after a restart.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
