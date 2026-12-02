# Ticket 384-split-invariants: Controller split invariants: AST scans and a wrapper-tuple check

issue: #384
branch: claude/384-split-invariants

## Goal
Close the "Split invariants" items of #384: three controller checks can be bypassed by code written in a slightly different form.

## Requirements
1. Patched-globals scanner (`_derive_patched_globals` in `tests/test_controller_split_invariants.py`): also detect an unaliased `from agentic_pipeline import controller` (the bound name is `controller`), `mock.patch("agentic_pipeline.controller.X")` / `patch("...")`, and `patch.object(<alias>, "X")`. Prefer an AST scan of each test file over more regexes, and keep every form found today. If this finds names missing from `PATCHED_GLOBALS`, add them there and make sure `test_patch_seam_is_read_from_the_hub_module` passes for them; if one fails because a patch really has no effect, report it as a finding instead of hiding it.
2. `test_every_append_journal_call_uses_a_known_event_type_form`: replace the 600-character regex window with an AST scan of every `self._append_journal(...)` call in the controller files. Each must pass `event_type` as a keyword whose value is an upper-case string literal or the name `event_type`. `**kwargs` and positional forms are refused.
3. New test: every class in `Controller.__mro__` (except `object`) that defines a public function appears in the refusal-journal wrapper tuple in `controller.py` (the `for _cls in (...)` loop). Read the tuple with `ast`. The test's message says what to add.

## Acceptance
- [ ] `pytest tests/test_controller_split_invariants.py tests/test_controller_import_surface.py` passes.
- [ ] Each new detector has a self-test on an inline source string: every form in requirement 1 is found; a call with `event_type` more than 600 characters in passes; a positional call, an f-string and `**kwargs` are refused; a mixin missing from the tuple is reported by name.

## Files
- tests/test_controller_split_invariants.py, tests/test_controller_import_surface.py

## Out of scope
`src/agentic_pipeline/**`: tests only. Other #384 items.

## Decisions
- none expected; run the decision-citation gate and cite whatever it names.
