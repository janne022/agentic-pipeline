# Ticket 335-init-proposals: init proposes doc_claims and contract_orphans; settle frontend.axe

issue: #335
branch: claude/335-init-proposals

## Goal
Two #335 items: `apipe init` proposes the `doc_claims` and `contract_orphans` checks where they apply, and the manifest's `frontend.axe` setting, parsed today but unused, is either wired to what it should control or refused/documented as reserved.

## Requirements
1. Find how `apipe init` builds its proposed manifest (src/agentic_pipeline/init*.py or similar) and where `doc_claims` and `contract_orphans` are defined as checks/gates (grep). Propose each one when its precondition holds in the target (e.g. a `docs/` tree with claim markers for doc_claims; contract files for contract_orphans — read the existing check code for what it needs). Proposals follow the existing proposal format; nothing is enabled silently.
2. `frontend.axe` (manifest.py parses it): find what it was meant to do (git log -S "axe", docs). If an accessibility check exists that should read it, wire it with a test. If not, keep parsing it but emit a clear "reserved, not used yet" note where the manifest is validated, and document it. Do not remove the key (would break existing manifests).
3. Tests first: init on a fixture with docs claims proposes doc_claims; on one without, it doesn't; same for contract_orphans; frontend.axe behaviour per the choice in 2.

## Acceptance
- [ ] Init proposal tests pass via wsl_pytest.
- [ ] The frontend.axe choice is tested and stated in the PR body.
- [ ] `wsl_pytest tests -k "init or manifest"` passes (state counts).

## Files
- the init module
- src/agentic_pipeline/manifest.py (axe note or wiring)
- tests, docs

## Out of scope
Other #335 items; changing this repo's own manifest gates block.

## Decisions
- Run the decision-citation gate and cite what it names.
