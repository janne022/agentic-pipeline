# Ticket 356-contract-v1: Freeze the portable lifecycle contract as v1

issue: #356
branch: claude/356-contract-v1

## Goal
Freeze `docs/portable-lifecycle-contract.md` as v1. Owner decision (2026-11-16): freeze once conformance passes on OpenCode, which it does in `tests/conformance`.

## Requirements
1. Title and status line say `v1`, the freeze date (2026-12-02) and the commit it describes (`git rev-parse origin/main` at your start). Drop "provisional" and "draft" about the contract itself: lines 1-5, 68, 81 and 477-479. Line 399 ("dependent feature is a draft") is about a feature state; keep it.
2. Do not overstate evidence. The status paragraph keeps what is unproven: no live Codex or Claude delegation was verified end to end, reviewer provenance is not authenticated, conformance runs on fakes. "v1" freezes the interface, not a support claim. Check that the Codex/Claude sentences are still true and correct what has changed since (both adapters now exist: `codex_adapter.py`, `claude_adapter.py`).
3. New short section `## Changing the contract`: a change bumps the version, updates the date and commit, and lists the affected tests under `tests/conformance` and `tests/test_lifecycle_contract_doc.py` in the PR body.
4. `tests/test_lifecycle_contract_doc.py:57` asserts "provisional" in line 1; replace it with assertions for `v1` in the title, a 40-hex commit and a date in the status, and the new section.
5. `README.md:534` says the contract is provisional and that Codex has probes, not an adapter; correct both. Check that line is not inside the generated feature list.

## Acceptance
- [ ] `pytest tests/test_lifecycle_contract_doc.py tests/conformance tests/test_docclaims.py tests/test_assets.py tests/test_features_doc.py` passes.
- [ ] `grep -n -i "provisional\|draft" docs/portable-lifecycle-contract.md` prints only the line about a dependent feature's state.

## Files
- docs/portable-lifecycle-contract.md, README.md, tests/test_lifecycle_contract_doc.py

## Out of scope
Any behaviour or table change in the contract.

## Decisions
- `deterministic-ci-waits`: the contract keeps it in force. Run the decision-citation gate and cite whatever else it names.
