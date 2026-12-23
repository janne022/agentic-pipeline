# Ticket 753-lease-clock: Measure lease lifetimes with the boot clock

issue: none
branch: none

## Goal
A jump of the wall clock does not expire a healthy lease (#753).

## Requirements
1. One small clock helper gives (boot id, boot-time seconds) from `CLOCK_BOOTTIME` on Linux, or nothing where that clock does not exist. Reuse the boot id reader of the hold release (#735).
2. A lease and a verification reservation store the boot id and the boot-time deadline next to `expires_at`. Within the same boot only the boot-time deadline counts. With another boot id, a missing or malformed value, or on another platform, today's wall-clock rule applies.
3. Never more permissive: a lease ends on time when the wall clock was set back; a stored deadline further away than the lease's own lifetime is treated as malformed.
4. Every place that compares `expires_at` uses the same function: `expire_leases` (with its SQL filters), `_require_active_lease`, the reservations in `_controller_verification.py` and the widget (`local_board.py`). An injected `now_epoch` keeps its meaning in tests and in the CLI.
5. A database from an older version opens and keeps working, a feature in progress included. If a column is added, use the existing migration mechanism, and say in the PR whether an older station can still open the database.
6. List every other time limit in the belt, the adapters and the supervisor that uses the wall clock, and change or justify each. Records of when something happened stay wall-clock.

## Acceptance
- [ ] A lease taken now survives the wall clock jumping 2 hours forward and back.
- [ ] A lease expires when its real lifetime has passed, even if the wall clock was set back.
- [ ] Another boot id, a missing value, a malformed value and an old row fall back to the wall clock.
- [ ] The same four cases for verification reservations.
- [ ] A database created by main's code, with an active lease, opens and works.
- [ ] `wsl_pytest tests -k "controller or lease or belt or widget or board or stranded or migration" -m "not slow"` passes.

## Files
- src/agentic_pipeline/_controller_base.py, _controller_dispatch.py, _controller_verification.py, local_board.py, a helper module
- tests, docs/portable-lifecycle-contract.md

## Out of scope
- The start of `_run_supervised` in belt.py (PR for #776 is open on it).

## Decisions
Check `decisions_list` for the changed paths.
