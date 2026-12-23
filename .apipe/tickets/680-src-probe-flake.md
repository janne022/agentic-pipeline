# Ticket 680-src-probe-flake: Tests do not write into the source tree

issue: none
branch: none

## Goal
No test writes into the real source tree while other tests read or build it (refs #680).

## Requirements
1. On 23 December 2026 the CI of main at e56f18ce failed: `tests/test_wheel_install.py` built the wheel while another test had `src/agentic_pipeline/_tmp_type_probe.py` in the source tree; the file was gone when the build read it (FileNotFoundError, five errors).
2. The test that writes the probe checks the same thing without a file in the real tree: for example on a copy in `tmp_path`, or with an option of the tool that reads a file from another place. It still proves that the type check catches an error in a module of the package, with the project's own configuration.
3. Look for every other test that writes, renames or deletes below `src/`, `tests/`, `scripts/`, `.claude/`, `.apipe/` or `docs/` of the real repository. Fix each in the same way where it is small; list the rest with the risk.
4. A test fails when a test run leaves or makes a file in the real tree, as far as that can be checked cheaply (for example a scan of the test sources, or an audit in conftest that is off by default). If no cheap and reliable check exists, say so instead of adding a weak one.

## Acceptance
- [ ] The type probe never exists in the real `src/`.
- [ ] A type error in the probe still fails the check (negative test).
- [ ] `wsl_pytest tests/test_types.py tests/test_wheel_install.py tests/test_lint.py -n auto` passes three times.
- [ ] The PR lists the other writers that were found.

## Files
- tests/test_types.py and the tests found in requirement 3

## Out of scope
- The belt tests of #680.

## Decisions
none
