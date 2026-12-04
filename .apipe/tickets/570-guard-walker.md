# Ticket 570-guard-walker: Guard: simplify the push directory walker and close three shapes

issue: #570
branch: claude/570-guard-walker

## Goal
The walker that finds the directory a push runs from (`_Walk` in `src/agentic_pipeline/guard_adapter.py`, from #569) is easier to follow, gives no wrong directory for the three shapes of #570, and is fast near the size limit.

## Requirements
1. These shapes give the right directory or a refusal (`UnresolvedPushTarget`), never a wrong directory:
   a. a `cd` in an `if` condition that succeeds before the condition fails, with the push in the else branch;
   b. a relative `cd` after a `cd` to a directory that does not exist yet (`cd A && mkdir -p x && cd x && cd ..`, then the push);
   c. `cd -` without a previous directory, followed by another `cd` in the same `&&` chain.
2. The walker has fewer states and no doubled block. Every row of the tables in `tests/test_guard_push_directory.py` keeps its result. If a simpler rule refuses more, the list of ordinary commands in that file decides: none of them may become a refusal.
3. A command near the 256 KiB limit is walked in less than 1 s on an idle machine, also with many lists and many variables.
4. Commits: first the three fixes with their rows, then the refactoring without a behaviour change, then the speed. Each commit passes the tests.
5. The PR body states the threat model and the accepted gaps. The walker helps an honest agent: it makes the diff gates run on the right repository before a push. It is not a sandbox, and CI runs the same gates on every PR. The PR keeps the list of accepted gaps of #569 and adds none silently.

## Acceptance
- [ ] One failing-first table row for each of the three shapes.
- [ ] The comparison with real bash runs over at least 5 fixed seeds, includes `||`, `if` conditions with a `cd`, missing directories and `cd -`, and finds no wrong directory. The report gives the number of commands and of refusals, before and after.
- [ ] `tests/test_guard_push_directory.py` and all other guard tests pass in WSL; no existing row is changed or removed.
- [ ] A test with a command near the limit, with a generous time limit; the report gives the measured time before and after.

## Files
- src/agentic_pipeline/guard_adapter.py, tests/test_guard_push_directory.py; docs/install-claude.md only if a statement in it changes

## Out of scope
Any other guard rule, `plugins/pipeline-guard`, files that configure the guard (`.claude/**`, `.mcp.json`).

## Decisions
- Run the decision-citation gate and cite whatever it names.
