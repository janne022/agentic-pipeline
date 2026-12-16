# Ticket 672-pipe-race: Guard: refuse a missing directory that a concurrent command may make

issue: #672
branch: claude/672-pipe-race

## Goal
The guard refuses a push when a directory that a `cd` or `-C` names is missing now and a command running at the same time may make it (#672).

## Requirements
1. In src/agentic_pipeline/guard_adapter.py, `_Walk.step` refuses a missing directory only when `files.may_make` was set by a command earlier in the text. A maker in a later stage of the same pipe runs concurrently and can win the race.
2. When `step` finds no directory, the walk remembers that token in `_Files` (shared by substitutions). When a later command may make a directory (`_may_make_directories`) and can run concurrently with the missed `cd` or `-C`, the walk raises `UnresolvedPushTarget` with a message that says "may have made" and tells the agent to run the maker first and push in a separate command.
3. "Can run concurrently" is read generously: a `|`, `|&` or a background `&` between the missed directory and the maker. A maker after only `;`, `&&`, `||` or a newline runs later and stays allowed.
4. A command without a push is handled as today.

## Acceptance
- [ ] Table rows in `_refusals` (PUSH is the test file's push constant): `if cd n1; then PUSH & cd sub; else cd n1; fi | mkdir -p {n1,n2}`, `cd n1 && PUSH | mkdir n1`, `(cd n1; PUSH) | mkdir n1`, a push with `-C n1` piped into `mkdir n1`, and the same with `|&`.
- [ ] Rows for the background case: `cd n1 && PUSH & mkdir n1`, and a maker that comes earlier with `&` (already refused).
- [ ] Rows that stay located: a missing `cd` followed by a maker after `;` only, `PUSH 2>&1 | tail -5`, and a `cd` to an existing directory with a maker in a later pipe stage.
- [ ] The new concurrent rows fail on main.
- [ ] The fuzz tests pass unchanged: same seeds, grammar and bounds, no retry and no skip.

## Out of scope
Directories removed or replaced concurrently; loops where a later round sees a directory made in an earlier one; refactors of the walker. Report such gaps, do not fix them.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
