# Ticket 670-belt-usage: Belt records worker usage so quota ceilings apply

issue: #670
branch: claude/670-belt-usage

## Goal
The belt records each worker's and reviewer's reported usage with the controller, so the quota ceilings (wall time, tokens, calls, cost) actually apply to `apipe run` (#670).

`Belt._work` (src/agentic_pipeline/belt.py) calls `check_quota_ceilings` before dispatch, but nothing records telemetry for belt workers, so the ceilings never trigger. The Claude stream's final `result` event carries `duration_ms`, `num_turns`, `total_cost_usd` and `usage` (input/output/cache tokens) and `modelUsage`.

## Requirements
1. After each worker run and each reviewer run reaches a final observation, the belt records the usage the harness reported with the controller's existing telemetry/usage API (find what `check_quota_ceilings` reads: `telemetry_events` table / a `record_*` method; use it, add a thin method only if none fits). Fields: wall time (seconds), tokens (input+output, cache separately if the schema allows), calls/turns, cost USD. A value the harness did not report is recorded as not measured (None / absent), never as zero.
2. The Claude adapter exposes those values on the observation from the final `result` event (`claude_adapter.py` observe; the stream parsing already exists). Other harnesses (fake/native) report what they have or nothing.
3. The ceilings then apply to the next dispatch; the existing `budget_exhausted` stop names the ceiling and the measured value (check the current message and extend it if it lacks the value).
4. Recording must be idempotent per run id (a belt restart re-observing the same terminal run records it once).

## Acceptance
- [ ] Test with the real Controller (temporary DB) and the belt with fakes: a worker whose reported wall time exceeds a configured wall-time ceiling makes the next dispatch stop with `budget_exhausted`, naming the ceiling and the measured value.
- [ ] Test: a stream with no usage fields records not-measured values (no zeros), and does not trip any ceiling.
- [ ] Test: the adapter parses duration, turns, cost and tokens from a real-shaped `result` line (use this one: `{"type":"result","subtype":"success","is_error":false,"duration_ms":21129,"num_turns":12,"total_cost_usd":0.1534135,"usage":{"input_tokens":12,"output_tokens":3295,"cache_read_input_tokens":109155,"cache_creation_input_tokens":27381},"result":"done","session_id":"5107537a-23cf-4b52-b723-56a6861285b6"}`).
- [ ] Test: re-observing the same terminal run does not record twice.
- [ ] Belt/controller/adapter tests pass in WSL via wsl_pytest (`-k "belt or claude or quota or telemetry"`).

## Files
- src/agentic_pipeline/belt.py
- src/agentic_pipeline/claude_adapter.py (observation fields only)
- controller module that owns telemetry/quota (only if a method is missing)
- tests

## Out of scope
Multi-milestone re-verification (#669, in parallel: keep belt.py edits small and local to recording usage after observe). Cost reporting UI.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
