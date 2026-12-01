# Ticket 424-report-tools: Ledger: count shell-search and polling calls; apipe report tools

issue: #424
branch: claude/424-report-tool-misuse

## Goal
Record, per Bash/PowerShell tool call in the activity ledger, whether it is a shell search/read or a polling call, and add `apipe report tools` that prints those counts per session. This gives the baseline for issue #424 before the guard nudge rule lands.

## Requirements
1. `activity_ledger.build_entry` adds a `misuse` field to entries whose tool is `Bash` or `PowerShell`: a sorted list of categories found in the command's executed segments (use the existing quote-aware `_segments` / `_command_word`; text in heredocs, comments, command substitutions and quoted arguments is not a command). Categories:
   - `shell-search`: command word `grep`, `rg`, `find`, `cat`, `head`, `tail`, `ls -R`-style is NOT included; `sed` only when its arguments include `-n`; PowerShell `Select-String`, `Get-Content`.
   - `poll`: command word `sleep` / `Start-Sleep`, or a `while`/`until` loop whose body runs `sleep`.
   Calls with no category carry no `misuse` field (keep ledger lines small). An unparseable command records nothing extra and never raises (the ledger must never break a session).
2. Only the category names are stored: no command text or arguments (the ledger stores safe fields only).
3. New subcommand `apipe report tools [--session ID] [--all]` with the same session/file selection and error exits as `apipe report delegation` (`report_main`): prints one row per session file: `session  bash-calls  shell-search  poll`, sorted by file mtime; `no tool-misuse data recorded` when no Bash entries exist. Exit 0 on success, 2 on invalid/missing session, same messages as `report_main`.
4. Document the command in `docs/` where `apipe report delegation` / `apipe report guard` are documented (Grep for them).

## Acceptance
- [ ] Unit tests in `tests/test_activity_ledger.py`: `grep -rn foo src` -> `["shell-search"]`; `sleep 30; cat out` -> `["poll", "shell-search"]`; `while true; do sleep 5; done` -> `["poll"]`; `git commit -m "sleep grep"` -> no `misuse`; `sed -n 1,5p f` -> shell-search, `sed -i s/a/b/ f` -> none; heredoc body containing `grep` -> none; unbalanced quote -> no field, no exception.
- [ ] Test: a fixture `.apipe/runs/` with two session files prints the expected per-session counts via `apipe report tools --all`, and `--session` with an unknown id exits 2.
- [ ] `uv run pytest -q tests/test_activity_ledger.py` passes, plus any CLI test file touched.
- [ ] Gates pass: secrets, g0-laziness, db-guard.

## Files
- src/agentic_pipeline/activity_ledger.py (build_entry, new classifier, new report function, argparse in the `report` subparser around line 440)
- src/agentic_pipeline/cli.py only if `report` routing lives there
- tests/test_activity_ledger.py
- docs page that documents `apipe report`

## Out of scope
- Any guard/hook change (a separate PR adds the guard nudge rule).
- Back-filling categories into old ledger files.
- Changing `apipe report delegation` / `apipe report guard` output.

## Decisions
- `user-extensions` (scope src/agentic_pipeline/**): no spine element is weakened.
- `deterministic-ci-waits` (scope src/agentic_pipeline/**): untouched behaviour; cited for scope.
