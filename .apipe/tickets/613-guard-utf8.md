# Ticket 613-guard-utf8: Guard adapter and hook decode git output as UTF-8

issue: #613
branch: claude/613-guard-utf8

## Goal
The guard modules other than `guard_plugin.py` decode `git`/`gh` output as UTF-8 on every system, and their exceptions in the encoding test go (#613, part 1; `guard_plugin.py` waits for PR #590).

## Requirements
1. Every text-mode `git`/`gh` subprocess call in `guard_adapter.py` and `guard_hook.py` passes `encoding="utf-8"` and an explicit `errors=`. Choose the handler per call and state it: where the output is compared against or used to decide a refusal (refs, branch names, paths), a decoding error must not make the guard fail open: prefer `errors="surrogateescape"` (keeps bytes distinct) or `"strict"` with the existing fail-closed error handling; never let a `UnicodeDecodeError` escape uncaught into an allow.
   Threat model (state in the PR): the guard is a security boundary; on Windows, locale decoding of a non-ASCII ref or path today can garble or raise; after the change the guard decides on the same bytes on both systems, and any decode failure blocks.
2. `tests/test_subprocess_encoding.py`: remove the named exceptions for `guard_adapter.py` and `guard_hook.py`; keep the one for `guard_plugin.py` with its reason pointing at #613 (still open for it).
3. Tests: a push whose branch/ref name or a path contains `Í` (bytes C3 8D) is evaluated the same as on Linux (refused/allowed as main does on Linux) on Windows-native and WSL; a ref with an invalid UTF-8 byte does not crash into an allow (blocks or decides as on Linux; state which).
4. `guard_plugin.py` is not touched. Lint/type ratchet does not grow (guard modules are mypy-strict).
5. `runner.py` `_run_program`: confirm it decodes bytes itself (#558); write the finding in the PR body; no change unless a text-mode call remains.

## Acceptance
- [ ] The two exceptions are gone; the encoding test passes.
- [ ] The `Í` and invalid-byte tests pass natively on Windows (`uv run pytest -q <files>`) and in WSL.
- [ ] tests/test_guard_*.py, tests/test_gate_source*.py, tests/test_hook_fail_closed.py, tests/test_claude_code_setup.py, tests/test_lint.py, tests/test_types.py pass in WSL.

## Files
- src/agentic_pipeline/guard_adapter.py, guard_hook.py (calls only), tests/test_subprocess_encoding.py, new tests

## Out of scope
guard_plugin.py (after #590), guard rules.

## Decisions
- Run the decision-citation gate and cite whatever it names (each with a one-line reason).
