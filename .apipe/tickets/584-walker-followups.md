# Ticket 584-walker-followups: Guard: walker follow-ups from #577

issue: #584
branch: claude/584-walker-followups

## Goal
The ordinary-commands test of the push walker measures the walker and not its generator, and the walker refuses fewer ordinary commands (#584).

## Requirements
1. `_generate_ordinary` in `tests/test_guard_push_directory.py` ends a heredoc with a newline after its terminator line, so bash runs what follows. The docstring states the measured refusal rate per seed and its causes; the bound is the highest measured rate plus a small margin.
2. A located row for each entry that #577 added to `_NO_DIRECTORIES` in `src/agentic_pipeline/guard_adapter.py` (pytest, ruff, mypy, flake8, black, diff, sed, tee, rm, touch, sleep, stat, which, type, jq), each followed by a `cd` to a missing directory and a push, so that removing an entry fails a test. Note: `sed -i`, `tee` and `touch` make files, not directories; check every entry against what the tool can create.
3. These shapes are located as bash does, or the PR says why not: a commit message with a backquote in double quotes and another with a backquote in single quotes in one command with a `cd`; `$((1<<n))` next to a `cd` and a push (today read as a heredoc without a terminator).
4. Decide whether `npm test`, `npm run <x>`, `uv run pytest`, `uv run ruff` and `make test` can make directories. Add only what cannot to the list; state the decision in `docs/install-claude.md`.
5. No command gives a wrong directory; no row of `main` changes.

## Acceptance
- [ ] Failing first: rows for requirement 3 and requirement 2.
- [ ] The ordinary test with the fixed generator, its measured rates in the docstring, the lower bound.
- [ ] A comparison with real bash on both grammars, main against the head: 0 wrong on the head, and the refusals of ordinary commands that main locates rightly listed by cause.

## Files
- src/agentic_pipeline/guard_adapter.py, tests/test_guard_push_directory.py, docs/install-claude.md

## Out of scope
`guard_plugin.py` (#582 changes it), other guard rules.

## Decisions
- Run the decision-citation gate and cite whatever it names.
