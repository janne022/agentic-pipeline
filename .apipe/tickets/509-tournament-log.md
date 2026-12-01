# Ticket 509-tournament-log: apipe tournament log and report tournaments

issue: #509
branch: claude/509-tournament-log

## Goal
Third piece of #509. Record each prototype tournament, and report whether tournaments change decisions: `apipe tournament log` appends one record, and `apipe report tournaments` summarises the override rates.

## Requirements
- New module `src/agentic_pipeline/tournaments.py`:
  - `LOG = Path(".apipe/tournaments.jsonl")`.
  - `log_tournament(repo, *, ticket, issue, options, prior, judge, owner, note=None) -> dict`.
    - `ticket`: a ticket id matching tickets.py's id regex.
    - `options`: 2 or 3 distinct non-empty names.
    - `prior` and `owner` must each be one of `options`.
    - `judge` is one of `options` or `"NONE"`.
    - `issue` is an int or None; `note` is a one-line string under 200 chars or None.
    - Invalid input raises `ValueError` with a clear message and writes nothing.
    - It appends one JSON line `{"ts": <UTC ISO8601 seconds>, "ticket", "issue", "options", "prior", "judge", "owner", "note"}` (UTF-8, `\n`), creating the parent directory if needed.
    - Records nothing else: no arguments, prompts or paths.
  - `summarise(repo, since: date | None = None) -> dict`. It reads the log and skips malformed lines (counting them in `malformed`), and returns:
    - `runs`;
    - `judge_differs_from_prior` (count and rate);
    - `owner_took_judge` (count and rate, where judge != NONE);
    - `owner_overrode_prior` (count and rate);
    - `malformed`;
    - `last` (the latest ts).
    Rates are None when the denominator is 0. A missing file gives runs 0.
- CLI in src/agentic_pipeline/cli.py:
  - New top-level `apipe tournament log --ticket ID [--issue N] --options A,B[,C] --prior A --judge B|NONE --owner A [--note TEXT] [--repo .]`. It prints the written record as JSON and exits 2 on ValueError, with the message on stderr.
  - Add `tournaments` to the existing `apipe report` subparsers, next to `delegation` and `guard` (~line 440): `apipe report tournaments [--since YYYY-MM-DD] [--repo .] [--json]`. It prints a short human table, or the summarise dict as JSON with `--json`.
  - Follow the existing CLI code style and dispatch pattern.
- `.apipe/tournaments.jsonl` is meant to be committed (it is evidence), so do NOT add it to .gitignore. Check that no existing ignore rule covers it.
- docs: add a short paragraph to docs/tickets.md (or the doc the `apipe report` subcommands are documented in; Grep docs/ for `report delegation`) describing both commands and the "remove the step if it never changes a decision" intent of #509.

## Acceptance
- tests/test_tournaments.py:
  - a valid log appends exactly one line with the documented keys;
  - each invalid input (unknown prior, a 1-option list, duplicate options, judge not in options and not NONE, a bad ticket id, a note over 200 chars) raises and leaves the file unchanged;
  - `summarise` on a fixture log with 4 runs plus 1 malformed line gives the exact expected counts and rates; `--since` filters;
  - CLI: `apipe tournament log` exits 0 on valid input and 2 on invalid input; `apipe report tournaments --json` prints the dict.
- wsl_pytest tests/test_tournaments.py and any CLI test file that enumerates subcommands (Grep tests/ for `report_operation` or `"delegation"`) pass. Report counts.
- run_gates (secrets, g0-laziness, db-guard) passes.

## Files
- src/agentic_pipeline/tournaments.py (new)
- src/agentic_pipeline/cli.py
- tests/test_tournaments.py (new)
- docs (one paragraph)

## Out of scope
- Outcome signals (review rounds, reverts): a later piece of #509. tickets.py and the planner prompt: separate PRs.

## Decisions
- deterministic-ci-waits (path scope only)
- user-extensions (path scope only)
