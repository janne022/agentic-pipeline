# Ticket 582-unparseable-push: Guard: pushes in unsplittable text and backquote shapes

issue: #582
branch: claude/582-unparseable-push

## Goal
The guard's push rules see a push in text that they cannot split, and in a few backquote shapes that still hide it, without refusing heredocs, here-strings and Markdown (#582).

## Requirements
1. A push in text that cannot be split into commands (an unbalanced quote, a trailing backslash) is judged on the readable part, and refused only if a push could be hidden in the rest. Before quotes are counted, the bodies of heredocs (quoted and unquoted, `<<-`) and of PowerShell here-strings (`@' ... '@`, `@" ... "@`) are read as data, so their apostrophes and quotes do not count. Example that must be blocked (as on `main` for the other spellings): a push without a refspec with an output redirect, followed on a later line by text with an unbalanced quote.
2. In `_push_readings`, a `#` directly after an operator (`;`, `&&`, `||`, `|`, `&`, `(`) starts a comment, as in bash and PowerShell; the second reading also handles a non-comment line ending in a backquote after such a comment, so that a push on a later line that ends in a backquote is seen.
3. A push split by a PowerShell continuation directly after a comment line ending in a backquote is judged as the joined push (PowerShell runs it), not refused as ambiguous.
4. The message of a refusal names the likely cause and says to push in a separate command.
5. Look at `tests/test_guard_config_protection.py::test_normalisation_variants_are_refused[file://{ws}/.mcp.json]`, which fails on native Windows on `main`: fix it if the cause is in the guard or the test and the fix is small; otherwise report the cause.
6. No new refusal for ordinary commands: the rows of #580 for `gh pr create --body "$(cat <<'EOF' ...)"` with Markdown and apostrophes, PowerShell here-strings with apostrophes, commit heredocs, and the ordinary rows of the guard tests stay allowed.

## Acceptance
- [ ] Failing first: rows for requirements 1, 2 and 3, each built from the `PUSH` table of `tests/test_guard_push_refs.py`.
- [ ] A differential of the whole guard decision against `main`: at least 20,000 generated commands without these shapes give no difference; the strings of the guard tests give no new refusal; every other difference blocks a real forbidden command or is a requirement-3 push now allowed.
- [ ] All guard tests pass in WSL and the new ones on native Windows.

## Files
- src/agentic_pipeline/guard_plugin.py, tests (a new file or tests/test_guard_here_string.py)

## Out of scope
`guard_adapter.py` (#584 changes it), a general shell parser.

## Decisions
- Run the decision-citation gate and cite whatever it names.
