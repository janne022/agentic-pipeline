# Ticket 859-child-pytest-temp: A child pytest run never deletes the temporary files of another run

issue: none
branch: none

## Goal
A pytest run that the pipeline or a test starts never deletes the temporary files of another run, and never spends its time limit on doing so (#859). A verification can fail a good commit that way today.

## Requirements
1. Background: without `--basetemp`, pytest takes a numbered directory under `<temp root>/pytest-of-<user>` and at its exit removes old ones there. `PYTEST_DEBUG_TEMPROOT` moves the temp root (it must exist). Confirm this in the installed pytest's `_pytest/tmpdir.py`, and that children inherit it.
2. The controller's verification: every command it runs for a milestone gets its own fresh temp root through the environment, outside the target's work tree, removed afterwards also when the command fails or is killed at its limit. Removing it must not fail or delay a verification without bound. The recorded `command_argv` and the contract's commands do not change.
   - First find out what the verifier's environment does today (`scrub_verifier_env`, the supervised path, `TMPDIR`), and whether a private temp directory already exists there. If one does, use it.
   - A value of `PYTEST_DEBUG_TEMPROOT` set by the target's own check environment wins.
3. The `unit` and `unit-graph` gates of the ladder (`runner.py` / `.apipe/pipeline.yaml` commands): say in the PR whether they run into the same thing. Change them only if no `gates:` line has to change; that block is the owner's. Otherwise write down the proposed line in the PR.
4. The tests: one place in `tests/conftest.py` gives every child pytest run started by this suite a temp root of this session, through the environment. Child runs that build their environment from scratch get it explicitly.
5. A test fails when a child pytest run falls back to the shared directory: it starts one with the suite's environment and one through the verifier, each writing its `tmp_path` out, and checks that both lie below a private root and that an old numbered directory planted in a fake shared root is still there afterwards.

## Acceptance
- [ ] The test of requirement 5 fails on the old code, for the suite and for the verifier.
- [ ] After a verification that passes, fails, or is killed at its limit, its temp root is gone; a root that cannot be removed does not change the result and is named in a warning.
- [ ] A value set by the target's check environment is kept.
- [ ] `tests/v2/test_controller.py`, `test_p3_controller.py`, `test_layer_executor.py`, `test_verify_contract_cases.py`, `test_verify_slug_cases.py`, `test_analytics_feature.py`, `tests/test_affected_tests.py` start no child run in the shared directory (say how this was checked).
- [ ] The PR says how large `/tmp/pytest-of-*` is on this runner machine and whether its runners share it (read only, delete nothing there).

## Files
`src/agentic_pipeline/_controller_verification.py` and the module that builds the verifier's environment, `tests/conftest.py`, new `tests/v2/test_child_pytest_temp.py`, the document that describes verification.

## Out of scope
Changing the time limits. Cleaning the runner's `/tmp`. The `scripts/verify-p*.py` probes. #849 is open and adds a fixture and an import to `tests/conftest.py`: keep your change there small and in a place of its own; do not touch `_controller_release.py` or `belt.py`.

## Decisions
Check `decisions_list` for the touched paths.
