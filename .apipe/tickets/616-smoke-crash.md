# Ticket 616-smoke-crash: Release smoke: tell a gate crash from a finding

issue: #616
branch: claude/616-smoke-crash

## Goal
The release smoke tells a gate crash from a gate finding (#616).

## Requirements
1. `scripts/smoke_gate_wheel.sh`: the planted-finding run passes only when the gate reports a finding: its documented finding exit code (find it in `gate_entry.py` / `run_gate.py`; state it) and the finding text (e.g. the gate's finding line naming the planted file). Any other nonzero exit (crash, traceback, usage error) fails the script with a message that says the gate crashed and shows its output.
2. The clean run still requires exit 0.
3. No change to the gate code, the gates or the manifest.

## Acceptance
- [ ] A test (tests/test_smoke_gate_wheel.py or a new one) runs the script with a stub gate command that crashes (e.g. exits 1 with a traceback, or whatever code is not the finding code) on the planted run and asserts the script fails; fails before the change.
- [ ] The existing real-wheel test still passes (WSL).

## Files
- scripts/smoke_gate_wheel.sh, tests/test_smoke_gate_wheel.py

## Out of scope
release.yml, the gates.

## Decisions
- Run the decision-citation gate and cite whatever it names.
