# Ticket 773-windows-install: Install tests pass on Windows, with one test for the whole path

issue: none
branch: none

## Goal
`apipe install claude` works on Windows and is tested there (#773, all items except the plain-file crash).

## Requirements
1. Five release-hook tests in `tests/test_install_claude.py` fail on Windows. Find out for each whether the installer or the test is wrong. Fix the tests here. If the installer is wrong, describe the defect in the PR and fix it only where the change is small and outside the skill handling (PR #761 is open on `install_claude.py`).
2. `tests/test_wheel_install.py`: run the release-install test on Windows, or say in the test why it cannot run.
3. A test for the whole path in a temporary repository: `init`, commit the manifest, `install`, doctor exits 0. It passes on Windows and on Linux, and does not touch the user's home.
4. Run the whole install, init, doctor and guard test files on Windows and list every other failure in the PR, with its cause. Fix the clear test-only ones.

## Acceptance
- [ ] `uv run pytest tests/test_install_claude.py tests/test_wheel_install.py -q` passes on Windows.
- [ ] The whole-path test passes on Windows and in WSL.
- [ ] `wsl_pytest tests -k "install or doctor or init or wheel or guard" -m "not slow"` passes.
- [ ] The PR has the list of Windows failures with causes.

## Files
- tests; src/agentic_pipeline/install_claude.py only as said above

## Out of scope
- `.claude` as a plain file or dangling link (needs #761 first), a Windows CI runner.

## Decisions
Check `decisions_list` for the changed paths.
