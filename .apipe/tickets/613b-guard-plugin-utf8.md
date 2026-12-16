# Ticket 613b-guard-plugin-utf8: Guard plugin decodes git/gh output as UTF-8

issue: #613
branch: claude/613b-guard-plugin-utf8

## Goal
`guard_plugin.py` decodes its text-mode `git`/`gh` subprocess output as UTF-8, so the guard behaves the same on Windows as on Linux, and it is no longer a named exception in `tests/test_subprocess_encoding.py` (#613; `guard_adapter.py` was done in #638).

## Requirements
1. Every text-mode `subprocess.run`/`check_output`/`Popen` call in `src/agentic_pipeline/guard_plugin.py` passes `encoding="utf-8"` with the error handler the guard needs: `errors="replace"` where the output is only read for display or matching (state per call why), never silently dropping bytes that a security decision depends on; where a decision depends on the output (e.g. branch names, refs), a decode error must fail closed (refuse), not allow.
2. Remove `guard_plugin.py` from `EXCEPTIONS` in `tests/test_subprocess_encoding.py` and update `test_only_the_guard_modules_are_named_exceptions` (the set becomes empty or the test asserts no exceptions remain).
3. Confirm `runner.py` `_run_program` needs nothing (it decodes bytes itself); say so in the PR body.

## Acceptance
- [ ] `tests/test_subprocess_encoding.py` passes with no exception for guard_plugin.py.
- [ ] Test: a git call returning non-UTF-8 bytes in a ref/branch name used for a push decision fails closed (refusal), through the real guard function with a fake subprocess.
- [ ] `-k "guard or push or encoding"` passes in WSL via wsl_pytest.

## Files
- src/agentic_pipeline/guard_plugin.py
- tests/test_subprocess_encoding.py
- a guard test file

## Out of scope
Push expansion rules (#690/#691, open PRs touching other parts of guard_plugin.py: change only subprocess call keyword arguments and decode handling).

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
