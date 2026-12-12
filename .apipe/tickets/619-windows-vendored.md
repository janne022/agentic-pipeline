# Ticket 619-windows-vendored: Test the vendored gate runner on a non-ASCII diff on Windows

issue: #619
branch: claude/619-windows-vendored

## Goal
The vendored gate runner (`.apipe/pipeline/run_gate.py`) is tested directly against a diff holding non-ASCII text, natively on Windows as well as on Linux (#619 item 2).

## Requirements
1. A test that builds a scratch git repository (tmp_path) with a base commit and a branch commit whose diff adds a file containing `Í` (bytes C3 8D) next to an ASCII secret-shaped line built at run time (never a literal secret in the repository; see how tests/test_file_bytes_558.py builds its marker) and next to an invalid UTF-8 byte (`\xff`), then runs the vendored runner as a subprocess (`sys.executable .apipe/pipeline/run_gate.py secrets` and `g0-laziness`, with `APIPE_DIFF_SOURCE` set to the scratch range and the scratch repo as cwd; copy the vendored tree into the scratch repo if the runner needs it there) and asserts: no crash/traceback, exit code is the finding code, and the ASCII finding is reported.
2. It runs on every platform (no skip on Windows); it must pass natively on Windows (`uv run pytest -q <file>`) and in WSL.
3. No change to the gates or the vendored files; if the test exposes a crash on Windows, stop and report it (do not fix the gate in this PR).

## Acceptance
- [ ] The new test passes natively on Windows and in WSL (both runs in the report).
- [ ] The secrets and g0-laziness gates pass on the PR's own diff (the test file must not trip them; use the documented marker only if a constructed string still trips the gate, and say why).

## Files
- tests/ (new test file only)

## Out of scope
Gate code, vendored files, other #619 items (done in #631).

## Decisions
- Run the decision-citation gate and cite whatever it names (each with a one-line reason).
