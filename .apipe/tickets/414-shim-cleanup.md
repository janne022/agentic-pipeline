# Ticket 414-shim-cleanup: Guard shim: narrow the import fallback; remove dead missing_parts

issue: #414
branch: claude/414-shim-cleanup

## Goal
Do items 2 and 3 of #414 (guard shim and cleanup). Item 1, whether to protect the guard rules files with G-E, is the owner's decision and is out of scope.

## Requirements
1. Find the guard shim: the `plugins/pipeline-guard/__init__.py` (or equivalent) that imports the packaged guard (`agentic_pipeline.guard_plugin`) and falls back to adding `src` to `sys.path`. Narrow the fallback so it fires only on `ModuleNotFoundError` whose `.name` is the package (`agentic_pipeline` or its submodule), so an ImportError raised inside `guard_plugin` propagates. Append `src` to `sys.path` instead of inserting at position 0.
2. `guard_hook.missing_parts()`: if it always returns `[]`, remove it and simplify callers (keep behaviour).
3. Fix the `tree.body =[` formatting in `tests/test_pipeline_guard.py` (if still present).
4. Tests: a shim test where `guard_plugin` raises ImportError internally (simulate with a stub module on a tmp sys.path or monkeypatched import) shows the error propagates and the `src` fallback is not taken; the existing guard tests still pass.

## Acceptance
- [ ] The shim test exists and passes.
- [ ] `wsl_pytest tests -k "guard and (shim or plugin or hook)"` and `tests/test_pipeline_guard.py` pass.
- [ ] If any item no longer applies on main (already done or code gone), say so in the PR body with the evidence.

## Files
- plugins/pipeline-guard/__init__.py (or wherever the shim lives)
- src/agentic_pipeline/guard_hook.py
- tests/test_pipeline_guard.py and a shim test

## Out of scope
Item 1 (G-E protection of the guard rules files): owner decision.

## Decisions
- Run the decision-citation gate and cite what it names.
