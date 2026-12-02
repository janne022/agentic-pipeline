# Ticket 384-correction-payload: approve-test-correction --print-payload

issue: #384
branch: claude/384-correction-payload

## Goal
`apipe controller approve-test-correction` takes `--signature-file`, but nothing prints the payload to sign, so signing a test correction needs Python. `record-review` already has `--print-payload`. Give this command the same.

## Requirements
1. `approve-test-correction --print-payload` writes the exact canonical bytes that `require_signed_approval(..., "test_correction", ...)` verifies, through `_controller_approvals.payload_for`, and exits 0. Follow the `record-review` branch in `controller.py` (~634-642), including `signer=args.approver.strip()`.
2. It is read-only: no approval, no journal event, no database write. A test compares the database content before and after.
3. The payload is built from the arguments, as for `record-review`. But it must not help someone sign a stale request: if the correction is unknown, not `REQUESTED`, or the given diff or contract hash does not match the stored request, print the reason on stderr and exit nonzero with the existing typed codes (`correction_not_pending`, `stale_test_correction`). Use a read-only query. Do not refactor `approve_test_correction`.
4. stdout holds the payload and nothing else, with no added newline and no CRLF translation on Windows: write bytes to `sys.stdout.buffer`. If `record-review --print-payload` has the CRLF problem, fix it the same way and test it.
5. Document the signing steps where `record-review ... --print-payload` is documented: the docstring of `approval_signature.py`, and the runbook if it covers this.

## Acceptance
- [ ] With the real `ssh-keygen` backend (and the fake one) in `tests/test_signed_approvals.py`: the bytes printed by the CLI, signed, are accepted by `approve-test-correction --signature-file`.
- [ ] Tests for the unknown, already decided and stale cases, for no database change, and for exact bytes on stdout.
- [ ] `pytest tests/test_signed_approvals.py` and the tests that cover test corrections and the controller CLI pass (list them in the PR). State how many `ssh-keygen` tests ran and how many were skipped.

## Files
- src/agentic_pipeline/controller.py, approval_signature.py (docstring), tests/test_signed_approvals.py, docs if needed

## Out of scope
The other signed-approval items of #384 (CI presence of ssh-keygen, revocation, `review_url` in the payload).

## Decisions
- `user-extensions`, `deterministic-ci-waits`: path scope only.
