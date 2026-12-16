# Ticket 674-contract-hash: approve-contract computes the contract hash

issue: #674
branch: claude/674-contract-hash

## Goal
`approve-contract` computes the contract hash from the contract text instead of trusting the file's `contract_sha256` field, so a stored hash always identifies the approved text (#674).

Today `_controller_features.py:359-391` stores and journals `contract["contract_sha256"]` as stated in the file; `testing_contracts.py:47` (`HASH`) only checks its format. Live run 2 approved with the template's all-zero placeholder.

## Requirements
1. Add `contract_hash(contract: dict) -> str` in `testing_contracts.py`: sha256 hex of `json.dumps(<contract without the contract_sha256 key>, sort_keys=True, separators=(",", ":"))` encoded UTF-8 (default `ensure_ascii=True`). This exact form is what the run-3 prep used by hand (`3f84f37c…` for issue-651-run3), so keep it byte-for-byte.
2. `approve-contract` (controller approval path in `_controller_features.py`) computes that hash and stores, journals and returns it. If the file states a value that is absent, empty or the all-zero placeholder, it is replaced by the computed hash. If the file states a different well-formed non-zero value, refuse with a named `ControllerError` code `contract_hash_mismatch` naming both values.
3. `apipe spec lint` (`spec_lint.py`) reports a finding `contract-hash-mismatch` when the stated hash is non-zero and differs from the computed one, with the computed value in the message. Zero/absent: no finding.
4. Features approved before this change keep their stored hash; nothing rewrites rows. State this in the docstring and in `docs/trial-runbook.md`, which also says where the hash comes from (and drops any hand-hashing instruction).
5. `record-spec-verification` keeps comparing against the stored hash, so a verdict recorded with the zero placeholder against a feature approved after this change is refused as `stale_spec_verification`.

## Acceptance
- [ ] Test through the real `Controller` (temporary DB): approving a contract with the zero placeholder stores the computed hash, and the approval output and `CONTRACT_APPROVED` journal event carry it.
- [ ] Test: a file stating a wrong non-zero hash is refused with `contract_hash_mismatch`.
- [ ] Test: two contracts that differ only in one requirement text and both state zeros get different stored hashes, and a spec verdict recorded with one hash is refused for the other feature (`stale_spec_verification`).
- [ ] Test: `contract_hash` of a known small dict equals a hard-coded expected hex (pins the canonical form).
- [ ] Test: spec lint reports `contract-hash-mismatch` for a wrong stated hash and nothing for zeros.
- [ ] Controller, spec_lint and testing_contracts test files pass in WSL via wsl_pytest.

## Files
- src/agentic_pipeline/testing_contracts.py (new helper only)
- src/agentic_pipeline/_controller_features.py
- src/agentic_pipeline/spec_lint.py
- docs/trial-runbook.md
- tests

## Out of scope
Layer and case mapping (#682). The belt.

## Decisions
- Run the decision-citation gate and cite what it names, each with a one-line reason.
