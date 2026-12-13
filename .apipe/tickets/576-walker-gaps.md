# Ticket 576-walker-gaps: Guard: document the push refusals and close the remaining shapes

issue: #576
branch: claude/576-walker-gaps

## Goal
The guard's documentation says what the push check refuses today, and the last known shapes that give a wrong directory are refused, located rightly, or listed as accepted gaps (#576).

## Requirements
1. `docs/install-claude.md` (the part on the directory of a push, near lines 60-95) describes today's behaviour: the new refusals of #573 (a `cd` in an `if` condition with the push in the else branch; a relative `cd` after a missing or just created directory; a `cd` after a failed `cd` in an `&&` chain), what happens with a literal target that is no directory, and the accepted gaps.
2. For each of these shapes, `push_directory` gives the right directory or raises `UnresolvedPushTarget`, or the shape is listed as an accepted gap with a reason:
   a. a push inside `$( )` or backquotes, also after a `cd` inside it;
   b. a function that is defined and called later, with a `cd` or the push in its body;
   c. `local`, `declare`, `read`, `printf -v` and `let` that set a variable which is used in a `cd` or `-C` later;
   d. an absolute directory that `mkdir` makes in the same command and that the push then uses.
   Prefer the smallest rule. Only the variables and directories that matter for the push may lead to a refusal.
3. A path component over 255 characters (and any other `OSError` or `ValueError` from a file system check in the walker) gives a normal refusal with a message.
4. The comparison with real bash in the test file runs 400 commands per seed and requires `checked > 4 * refused` again, with the fixed shapes in its grammar; if that cannot hold, the test says why, with numbers.
5. Ordinary commands decide: no row of the existing tables changes, and none of the ordinary commands becomes a refusal. Add ordinary commands that use functions, `read`, `local` and `$( )` without touching the directory of the push.
6. No existing shape gets slower near the size limit.

## Acceptance
- [ ] Failing first: a table row for every shape of requirement 2 that is fixed, and for requirement 3.
- [ ] Comparison with real bash, at least 10,000 commands over several seeds with the shapes of requirement 2: numbers of wrong directories and refusals before and after. No command that was right before is wrong after.
- [ ] All guard tests pass in WSL, and `tests/test_guard_push_directory.py` on native Windows.
- [ ] `docs/install-claude.md` lists the refusals and the accepted gaps.

## Files
- src/agentic_pipeline/guard_adapter.py, tests/test_guard_push_directory.py, docs/install-claude.md

## Out of scope
Other guard rules, `plugins/pipeline-guard`, files that configure the guard, a general shell interpreter.

## Decisions
- Run the decision-citation gate and cite whatever it names.
