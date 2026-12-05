# Ticket 605-guard-stdlib: Guard modules on the standard library alone

issue: #605
branch: claude/605-guard-stdlib

## Goal
The guard modules run on the standard library alone: the function-scope imports of `manifest`, `yaml`, `assets` and `activity_ledger` in `guard_adapter.py` and `guard_hook.py` are gone or isolated, and their `guard-stdlib-only` exceptions (#605) are removed (#605).

Threat model (state it in the PR): the guard is the security boundary of Claude Code sessions. A guard that cannot import its dependency (broken venv, missing yaml) must fail closed, not open. Moving code must not change any refusal. Accepted gaps stay as they are on `main`.

## Requirements
1. For each excepted import (see `[tool.apipe.architecture]` in pyproject.toml, issue `#605`): find what the guard uses it for and why. Then choose per use and state it in the PR:
   (a) replace with a stdlib equivalent when the use is narrow (e.g. reading one known key: a tolerant text read like the existing `_pins_release`, or JSON);
   (b) run the non-stdlib work in a subprocess through the installed `apipe` entry point (like the push gates already run), keeping fail-closed behaviour; or
   (c) keep the exception with a precise `why` when (a)/(b) would weaken the guard or duplicate a parser (e.g. a full YAML manifest load). Do not write a YAML parser.
2. Every refusal on `main` stays a refusal: the guard test suite (`tests/test_guard_*.py`, `tests/test_pipeline_guard.py`, `tests/test_hook_fail_closed.py`, `tests/test_claude_code_setup.py`, `tests/test_gate_source*.py`) passes unchanged; no test is loosened.
3. A failure of the replaced path (missing file, unreadable, malformed) behaves as on `main` (fail closed where `main` fails closed); a test per changed path.
4. `guard_plugin.py` is not touched (PR #590 is open on it).
5. Remove the exceptions that are fixed; tests/test_architecture.py passes on the real tree; lint/type ratchet does not grow (guard modules are mypy-strict).

## Acceptance
- [ ] The fixed #605 exceptions are gone; any kept one has a `why` naming the reason (c).
- [ ] The guard test files listed above pass in WSL (counts in the report) and natively on Windows for tests/test_guard_*.py.
- [ ] A test per changed path for its failure case.
- [ ] `python -c "import agentic_pipeline.guard_hook, agentic_pipeline.guard_adapter, sys; print(sorted(m for m in sys.modules if m.startswith('agentic_pipeline') or m=='yaml'))"` before/after in the PR body.

## Files
- src/agentic_pipeline/guard_adapter.py, guard_hook.py, pyproject.toml, tests

## Out of scope
guard_plugin.py, #606 (agent_roles), new guard rules.

## Decisions
- Run the decision-citation gate and cite whatever it names (each with a one-line reason).
