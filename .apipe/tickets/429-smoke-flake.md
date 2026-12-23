# Ticket 429-smoke-flake: Wheel smoke test does not mistake a finding for a crash

issue: none
branch: none

## Goal
`scripts/smoke_gate_wheel.sh` never reports a real finding as a crash (refs #429, #616).

## Requirements
1. On 23 December 2026 `tests/test_smoke_gate_wheel.py::test_built_wheel_passes_clean_and_fails_planted` failed in the CI of #793, although the output held `FAIL: secrets` and the `leak.txt` finding. The script runs with `set -euo pipefail` and pipes `printf` into `grep -q`. `grep -q` exits at the first match; when `printf` still writes, it dies of SIGPIPE, and `pipefail` turns the match into a failure.
2. Replace both pipes with a match that has no pipe (a bash `[[ $x == *...* ]]` or a here-string). The check stays as strict as it is: exit 1, the `FAIL: secrets` line and the file name.
3. Look for the same pattern (a pipe into `grep -q` or `head` whose status is used, under `pipefail`) in scripts/, tools/ and the workflow steps. Fix a real one here if it is small and not in a generated file; list the others in the PR.

## Acceptance
- [ ] A test shows the race with a large output (red on main, green with the fix), without building a wheel.
- [ ] A crash (exit 2, or exit 1 without the report) is still reported as a crash.
- [ ] `wsl_pytest tests/test_smoke_gate_wheel.py tests/test_lint.py` passes.

## Files
- scripts/smoke_gate_wheel.sh, tests/test_smoke_gate_wheel.py

## Out of scope
- The gate itself, generated workflows.

## Decisions
Check `decisions_list` for the changed paths.
