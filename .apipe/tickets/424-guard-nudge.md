# Ticket 424-guard-nudge: Guard: refuse polling, nudge shell search toward Grep/Read

issue: #424
branch: claude/424-guard-nudge

## Goal
Add a nudge rule to the pipeline guard (issue #424 requirement 4): refuse polling, and allow-with-warning shell search/read commands, pointing agents at the Grep/Read tools and the code graph. Bash is not removed from any role.

## Requirements
1. **Poll rule (block).** In `src/agentic_pipeline/guard_plugin.py`, a new check in the `terminal` branch of `_on_pre_tool_call` (after the existing checks) refuses a command whose executed segments run `sleep` or `Start-Sleep`, including inside a `while`/`until`/`for` loop body. Use the existing executed-segment machinery (`_executed_segments` / `_command_segments` / heredoc stripping) so that `sleep` inside heredoc data, quoted arguments, commit/PR messages (`git commit -m "... sleep ..."`, `gh pr create --body ...`) and comments does NOT trigger. New rule id constant (follow the `_RULE_*` pattern; register it wherever rule ids are enumerated, see tests/test_guard_rule_ids.py). Message exactly starts: `don't poll; you are notified when a background command finishes.`
2. **Search nudge (warn, allow).** A new public function in guard_plugin, e.g. `nudge(tool_name, args) -> str | None`, returns a warning string (never a block) when an executed segment's command word is `grep`, `rg`, `find`, `cat`, `head`, or `sed` with `-n` (PowerShell: `Select-String`, `Get-Content`). Text: `use the Grep/Read tools instead of shell grep/find/cat/head/sed -n; to find a symbol's callers use graph_references (apipe MCP).` It is not part of `_on_pre_tool_call`'s block decision, so the Hermes harness behaviour is unchanged except for the new poll block.
3. **Claude Code hook.** `guard_adapter`/`guard_hook`: when no rule blocks and `nudge` returns text, print to stdout exactly one JSON object `{"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": "<text>"}}` and exit 0. Never set `permissionDecision` (that would bypass permission prompts). Blocks keep the current exit-2 path. A nudge failure (exception) must not block and must not crash: allow silently. `PIPELINE_GUARD_DISABLE=1` disables both.
4. Refusals by the poll rule are recorded by the existing refusal telemetry (`_record_refusal`) like other rules; check `refusal_rule_id` in activity_ledger.py maps the new message to the new rule id.
5. Docs: add the rule to the rule list in `docs/install-claude.md` (or wherever the guard rules are documented; Grep `no shell command over 256 KiB`). Do NOT edit CLAUDE.md, `.claude/**`, or `.mcp.json` (guard-protected / owned elsewhere).

## Acceptance
- [ ] Guard-suite tests: `sleep 30; cat out` is refused with the poll message; `while true; do sleep 5; done` refused; `Start-Sleep 5` (PowerShell tool) refused; `git commit -m "sleep later"` allowed; heredoc body containing `sleep 10` allowed.
- [ ] Tests: `grep -rn foo src` is allowed and the hook stdout is the JSON with `additionalContext` containing `use the Grep/Read tools`; `git status` produces no stdout; `sed -i s/a/b/ f` produces no nudge; output JSON has no `permissionDecision` key.
- [ ] Rule id test updated (tests/test_guard_rule_ids.py) and passes.
- [ ] `wsl_pytest` on `tests/test_pipeline_guard.py tests/test_guard_adapter.py tests/test_guard_rule_ids.py tests/test_guard_telemetry.py tests/test_guard_telemetry_extra.py` plus new test file passes.
- [ ] Gates pass: secrets, g0-laziness, db-guard.

## Files
- src/agentic_pipeline/guard_plugin.py
- src/agentic_pipeline/guard_adapter.py, src/agentic_pipeline/guard_hook.py
- src/agentic_pipeline/activity_ledger.py only for `refusal_rule_id` mapping
- tests/test_guard_nudge.py (new) and the rule-id test
- docs/install-claude.md (rule list)

## Out of scope
- Ledger counting of these calls (separate PR adds `apipe report tools`).
- Changing agent files, CLAUDE.md, settings.
- Rewriting the guard's parsing; reuse existing helpers. If a needed helper is missing, add a small one and say so.

Threat model: this is a nudge, not a security boundary: an agent can evade it (e.g. `bash -c`, scripts). False positives on the block (refusing a legitimate command because `sleep` appears as data) are the risk to test against.

## Decisions
- `user-extensions` (scope src/agentic_pipeline/**): the guard is spine; this adds a rule and weakens none.
- `deterministic-ci-waits` (scope src/agentic_pipeline/**): untouched; cited for scope.
