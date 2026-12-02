# Ticket chore-414: Guard shim: narrow the ImportError fallback; remove missing_parts

issue: #414
branch: claude/chore-414-shim-tidy

## Goal
Items 2 and 3 of #414: tidy the guard plugin shim and remove the dead `missing_parts`. Item 1 (whether G-E protects the guard's own source files) is an owner decision and is out of scope. The issue stays open for it.

## Requirements
1. Shim `plugins/pipeline-guard/__init__.py` (~lines 20-30): the fallback that adds `src` to `sys.path` when the import fails must catch only `ModuleNotFoundError` whose `.name` is the package being imported (`agentic_pipeline`, or a dotted name starting with it). Any other ImportError, including one raised inside `guard_plugin` while it imports, must propagate. Use `sys.path.append(src)` instead of `insert(0, src)`. Keep the `if src not in sys.path` check.
2. `guard_hook.missing_parts()` (src/agentic_pipeline/guard_hook.py ~line 95) always returns `[]`. Remove it and simplify its callers:
   - guard_hook.py ~line 240 (`absent = missing_parts(root)` and whatever branch uses `absent`): drop the dead branch;
   - install_claude.py ~line 621 (`gone = guard_hook.missing_parts(root)`): drop the dead branch;
   - tests/test_guard_adapter.py lines 204-205: remove those asserts (or the test if that is all it checks).
   - Update the module docstring line that mentions `missing_parts`.
   - Grep the whole repo (src, tests, docs, scripts, plugins) for `missing_parts` and handle every hit. Leave `__pycache__` alone.
3. Fix the formatting `tree.body =[node ...` in tests/test_pipeline_guard.py ~line 46 to `tree.body = [node ...`.
- No behaviour change apart from the narrower ImportError fallback.

## Acceptance
- New shim tests (in the test file that covers the plugin shim; Grep tests/ for `pipeline-guard` or `plugins/pipeline-guard`):
  - a fake package module that raises `ImportError("boom")` from inside its import propagates out of the shim, and the `src` fallback is not used;
  - when the package is not importable (`ModuleNotFoundError` for `agentic_pipeline`), the fallback appends `src` to the end of `sys.path` and the import succeeds.
  Use monkeypatching of `sys.modules` / `builtins.__import__` or a temp package, whichever fits the file's style. Restore `sys.path` afterwards.
- `grep -rn missing_parts src tests docs scripts plugins --include=*.py --include=*.md` shows no hits (paste the output).
- wsl_pytest with explicit files: tests/test_guard_adapter.py tests/test_pipeline_guard.py tests/test_install_claude.py tests/test_claude_code_setup.py tests/test_guard_packaging.py, plus the shim test file. Report counts. run_gates (secrets, g0-laziness, db-guard) passes.

## Files
- plugins/pipeline-guard/__init__.py
- src/agentic_pipeline/guard_hook.py
- src/agentic_pipeline/install_claude.py
- tests/

## Out of scope
- #414 item 1 (protecting guard source files): owner decision.

## Decisions
- deterministic-ci-waits (path scope only)
- user-extensions (path scope only)
