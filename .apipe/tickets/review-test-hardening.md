# Ticket review-test-hardening: Test hardening from the #705 and #706 reviews

issue: #384
branch: claude/review-test-hardening

## Goal
Two advisory review follow-ups on tests merged this session (#705 and #706), both test-only hardening.

## Requirements
1. tests/test_controller_split_invariants.py (#705): add a negative self-test that a local variable named `controller` that is not imported from `agentic_pipeline` (e.g. `controller = Controller(tmp)` then `controller.x = 1`) is NOT flagged by the patched-globals scanner.
2. tests/test_guard_packaging.py (#706): the new shim test (and the existing `_load_shim_without_src` helper if it shares the issue) can leave a stub `agentic_pipeline` package in `sys.modules` when the real one was not imported before. Make cleanup restore `sys.modules` exactly (e.g. snapshot the relevant keys and use `monkeypatch.setitem`/`delitem` with `raising=False`, or a fixture that removes any key it added). Add an assertion at the end of the test (or a small extra test) that after the shim test the real `agentic_pipeline` module object is the one in `sys.modules`.

## Acceptance
- [ ] `wsl_pytest tests/test_controller_split_invariants.py tests/test_guard_packaging.py` passes.
- [ ] Running `tests/test_guard_packaging.py` first and then `tests/test_controller_split_invariants.py` in one session (`-p no:randomly`, one worker) passes.

## Files
- tests/test_controller_split_invariants.py
- tests/test_guard_packaging.py

## Out of scope
Scanner or shim behaviour changes.

## Decisions
- Run the decision-citation gate and cite what it names.
