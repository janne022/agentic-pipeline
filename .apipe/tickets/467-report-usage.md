# Ticket 467-report-usage: apipe report usage: calls per pipeline tool and role

issue: #467
branch: claude/467-report-usage

## Goal
The pipeline cannot say whether its own tools are used. Record which `apipe` subcommand or pipeline MCP tool was called, names only, and add `apipe report usage`.

## Requirements
1. `activity_ledger.build_entry` adds `apipe`: a sorted list of subcommand names for Bash and PowerShell calls that run `apipe`, for example `["labels apply", "ticket brief"]`. Cover `apipe ...`, `uv run [options] apipe ...` and `python -m agentic_pipeline.cli ...` if that form works in this repo. Reuse `_segments`, `command_from` and the existing helpers; do not write a second parser.
2. Privacy: a recorded name is always one from a known set, so an argument can never be stored. `apipe <secret>` records `?`. Values after a known leaf are never read. The hook runs on every tool call and must stay fast: it may not build the CLI parsers or import `cli`. Use a static tuple of names next to the ledger code, and a test that compares it with `feature_surfaces.cli_ids()`, so a new subcommand fails the test until it is added.
3. MCP tools: the ledger already stores `tool`, such as `mcp__apipe__graph_definition`. Check that this works for both servers (`apipe`, `apipe-dev`); add no new field.
4. `apipe report usage [--since YYYY-MM-DD] [--repo PATH] [--json]` reads every ledger file under `.apipe/runs`:
   - calls per pipeline tool (subcommands and `mcp__apipe*` tools) and role (`main`, `backend-worker`, `qa-judge`, ...), sorted, with totals;
   - every `apipe` subcommand and MCP tool with zero calls in the window, from `feature_surfaces` (`cli_ids`, `mcp_ids`, `mcp_dev_ids`), not a hand list.
5. `guard_refusal` lines are not calls. One call is counted once: check which hook events write a line with a tool name, and count only the one that means the call ran. `--since` compares UTC dates and includes that day; a malformed date exits 2. Broken lines and lines without the new field are skipped.
6. The output states its limits: the number of sessions and the first and last timestamp covered, and that calls recorded before this change have no subcommand names. With no ledger data it says so and does not print a zero-call list, which would read as "nobody uses anything". If no line in the window is a tool call (only guard refusals), it says that the activity hook seems not to be registered.
7. Document the field and the command in `docs/activity-ledger.md`. Register the command in `features.py` and run `uv run apipe features readme --write`.

## Acceptance
- [ ] A fixture ledger gives an exact known table, including the zero-call list, as text and as JSON.
- [ ] A test feeds commands with secrets in arguments, quotes, env assignments, heredocs and unknown subcommands, and checks that no argument text is in the recorded line.
- [ ] A test ties the static names to `feature_surfaces.cli_ids()`, and one shows the hook path does not import `agentic_pipeline.cli`.
- [ ] Tests for requirements 5 and 6.
- [ ] The existing ledger, telemetry, nudge, features and CLI tests pass (name them in the PR).

## Files
- src/agentic_pipeline/activity_ledger.py, cli.py, features.py, README.md (generated block), docs/activity-ledger.md, tests/test_activity_ledger.py or a new tests/test_report_usage.py

## Out of scope
Registering the ledger hook in this repo's `.claude/settings.json` (#464, owner only): until then the report has no data here. The PR says this and that no data was collected.

## Decisions
- Run the decision-citation gate and cite whatever it names.
